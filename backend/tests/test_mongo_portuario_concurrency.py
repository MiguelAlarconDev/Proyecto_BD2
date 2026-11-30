"""Pruebas de concurrencia del componente MongoDB portuario (con mocks, sin red).

Son deterministas: no dependen de ``sleep``. Para saber cuándo un hilo está
bloqueado esperando el lock se sustituye por ``SpyLock``, que avisa (``Event``)
al registrar cada intento de adquisición. Los ``timeout`` de los ``wait`` solo
evitan que una regresión deje la suite colgada; no sincronizan nada.
"""

from __future__ import annotations

import threading
from unittest.mock import MagicMock

from backend.app.database.mongo_portuario import MongoPortuarioClient

URI = "mongodb+srv://usuario_prueba:clave_ficticia@cluster-ficticio.example.net/"
SAFETY_TIMEOUT = 5  # segundos; solo como red de seguridad ante bloqueos


class SpyLock:
    """Envuelve un lock real y notifica cuántos intentos de adquisición hubo."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._attempts = 0
        self._guard = threading.Lock()
        self._events: dict[int, threading.Event] = {}

    def attempted(self, n: int) -> threading.Event:
        """Evento que se activa cuando se alcanzan ``n`` intentos de adquisición."""
        with self._guard:
            event = self._events.setdefault(n, threading.Event())
            if self._attempts >= n:
                event.set()
            return event

    def __enter__(self) -> SpyLock:
        with self._guard:
            self._attempts += 1
            for n, event in self._events.items():
                if self._attempts >= n:
                    event.set()
        self._lock.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self._lock.release()

    def locked(self) -> bool:
        return self._lock.locked()


class GatedFactory:
    """Fábrica de MongoClient que se detiene dentro de la creación hasta ``release``."""

    def __init__(self) -> None:
        self.inside = threading.Event()
        self.release = threading.Event()
        self.created: list[MagicMock] = []
        self._guard = threading.Lock()

    def __call__(self, *args, **kwargs) -> MagicMock:
        self.inside.set()
        assert self.release.wait(SAFETY_TIMEOUT), "la fábrica nunca fue liberada"
        client = MagicMock(name=f"MongoClient#{len(self.created) + 1}")
        with self._guard:
            self.created.append(client)
        return client


def make(factory) -> tuple[MongoPortuarioClient, SpyLock]:
    component = MongoPortuarioClient(URI, "db", "coll", client_factory=factory, sleep=lambda _: None)
    spy = SpyLock()
    component._lock = spy  # instrumentación de prueba
    return component, spy


def run_thread(target) -> tuple[threading.Thread, dict]:
    result: dict = {}

    def wrapper() -> None:
        try:
            result["value"] = target()
        except BaseException as exc:  # pragma: no cover - se verifica en la prueba
            result["error"] = exc

    thread = threading.Thread(target=wrapper, daemon=True)
    thread.start()
    return thread, result


def test_creacion_concurrente_crea_un_solo_cliente() -> None:
    """Hilo B llega mientras A está creando el cliente: B espera y reutiliza el de A."""
    factory = GatedFactory()
    component, spy = make(factory)

    thread_a, res_a = run_thread(component._get_client)
    assert factory.inside.wait(SAFETY_TIMEOUT)          # A está dentro de la creación
    assert spy.locked()                                  # ...y la creación ocurre bajo lock

    thread_b, res_b = run_thread(component._get_client)
    assert spy.attempted(2).wait(SAFETY_TIMEOUT)         # B intentó tomar el lock (bloqueado)

    factory.release.set()
    thread_a.join(SAFETY_TIMEOUT)
    thread_b.join(SAFETY_TIMEOUT)

    assert "error" not in res_a and "error" not in res_b
    assert len(factory.created) == 1
    assert res_a["value"] is res_b["value"] is factory.created[0]


class FakeMongoClient:
    """Cliente falso inmutable y seguro entre hilos (MagicMock no lo es al crear
    atributos hijos de forma diferida, lo que daría falsos positivos)."""

    def __init__(self) -> None:
        self.closed = False

    def __getitem__(self, name: str) -> FakeMongoClient:
        return self  # client[db][coll] -> mismo objeto inmutable

    def close(self) -> None:
        self.closed = True


def test_muchos_hilos_simultaneos_comparten_un_cliente() -> None:
    n_threads = 16
    barrier = threading.Barrier(n_threads)
    created: list[FakeMongoClient] = []
    created_guard = threading.Lock()

    def factory(*args, **kwargs) -> FakeMongoClient:
        client = FakeMongoClient()
        with created_guard:
            created.append(client)
        return client

    component, _ = make(factory)

    def worker():
        barrier.wait(SAFETY_TIMEOUT)  # todos arrancan a la vez
        component.get_collection()
        return component._get_client()

    threads = [run_thread(worker) for _ in range(n_threads)]
    for thread, _ in threads:
        thread.join(SAFETY_TIMEOUT)
        assert not thread.is_alive()

    assert all("error" not in res for _, res in threads)
    assert len(created) == 1
    assert all(res["value"] is created[0] for _, res in threads)


def test_close_concurrente_cierra_una_sola_vez() -> None:
    n_threads = 8
    factory = MagicMock()
    component, _ = make(factory)
    component.ping()
    mongo = factory.return_value

    barrier = threading.Barrier(n_threads)

    def worker():
        barrier.wait(SAFETY_TIMEOUT)
        component.close()

    threads = [run_thread(worker) for _ in range(n_threads)]
    for thread, _ in threads:
        thread.join(SAFETY_TIMEOUT)

    assert all("error" not in res for _, res in threads)
    mongo.close.assert_called_once()
    assert not component.is_open


def test_close_durante_la_creacion_no_deja_clientes_huerfanos() -> None:
    """close() llega mientras otro hilo crea el cliente: espera y cierra el creado."""
    factory = GatedFactory()
    component, spy = make(factory)

    creator, res_creator = run_thread(component._get_client)
    assert factory.inside.wait(SAFETY_TIMEOUT)

    closer, res_closer = run_thread(component.close)
    assert spy.attempted(2).wait(SAFETY_TIMEOUT)  # close() está esperando el lock

    factory.release.set()
    creator.join(SAFETY_TIMEOUT)
    closer.join(SAFETY_TIMEOUT)

    assert "error" not in res_creator and "error" not in res_closer
    assert len(factory.created) == 1
    factory.created[0].close.assert_called_once()  # el cliente creado no quedó huérfano
    assert not component.is_open


def test_tras_close_concurrente_el_siguiente_uso_crea_cliente_nuevo() -> None:
    factory = MagicMock(side_effect=lambda *a, **k: MagicMock())
    component, _ = make(factory)
    first = component._get_client()
    component.close()
    second = component._get_client()
    assert first is not second
    first.close.assert_called_once()
    assert factory.call_count == 2


def test_lectura_rapida_no_toma_el_lock_si_el_cliente_existe() -> None:
    factory = MagicMock()
    component, spy = make(factory)
    component._get_client()
    attempts_after_creation = spy._attempts
    for _ in range(10):
        component._get_client()
    assert spy._attempts == attempts_after_creation
