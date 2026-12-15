"""Login, time limits, cancel, lost connections and the pool against a fake TCP server."""

from __future__ import annotations

import _thread
import socket
import ssl
import subprocess
import threading
import time

import pytest

import informix_thin as ifx
from fakeserver import EOT, EXIT, FakeServer, accept_frame


def connect(server: FakeServer, **options) -> ifx.Connection:
    options.setdefault("login_timeout", 5)
    return ifx.connect("127.0.0.1", server.port, server="fake", user="u", password="secret", **options)


def test_login_and_orderly_close():
    with FakeServer() as server:
        conn = connect(server)
        assert conn.server_version == "15.0.1.0"
        conn.close()
        conn.close()
        assert server.requests == [EXIT]


def test_login_with_pam():
    with FakeServer(pam=[(4, "welcome"), (2, "login:"), (1, "Password:")]) as server:
        connect(server, authentication="pam").close()
        assert [a[4:-2].rstrip(b"\x00") for a in server.answers] == [b"u", b"secret"]


def test_pam_handler():
    asked = []

    def handler(prompt, style):
        asked.append((prompt, style))
        return "314159"

    with FakeServer(pam=[(1, "Code:")]) as server:
        connect(server, pam_handler=handler).close()
    assert asked == [("Code:", 1)]


def test_refused_login():
    listener = socket.create_server(("127.0.0.1", 0))

    def reject():
        sock, _ = listener.accept()
        sock.recv(65536)
        sock.sendall(accept_frame(slot_type=3, error=-951))
        sock.close()

    threading.Thread(target=reject, daemon=True).start()
    with pytest.raises(ifx.OperationalError) as info:
        ifx.connect("127.0.0.1", listener.getsockname()[1], server="s", user="u", password="p")
    assert info.value.sqlcode == -951
    listener.close()


def test_login_timeout_covers_the_whole_login():
    listener = socket.create_server(("127.0.0.1", 0))  # accepts, never answers
    started = time.monotonic()
    with pytest.raises(ifx.OperationalError):
        ifx.connect(
            "127.0.0.1", listener.getsockname()[1], server="s", user="u", password="p", login_timeout=1
        )
    assert time.monotonic() - started < 10
    listener.close()


def test_nobody_listening():
    probe = socket.create_server(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    with pytest.raises(ifx.OperationalError) as info:
        ifx.connect("127.0.0.1", port, server="s", user="u", password="p", login_timeout=5)
    assert info.value.sqlcode == -908


def test_server_that_hangs_up():
    def hang_up(sock, request):
        sock.shutdown(socket.SHUT_RDWR)

    with FakeServer(hang_up) as server:
        conn = connect(server)
        with pytest.raises(ifx.OperationalError) as info:
            conn.cursor().execute("delete from t")
        assert info.value.sqlcode == -908 and info.value.connection_unusable
        assert conn.closed
        conn.close()


def test_time_limit_when_the_server_is_silent():
    with FakeServer(lambda sock, request: None) as server:
        conn = connect(server, timeout=0.5)
        started = time.monotonic()
        import informix_thin._transport.sync as sync

        grace, sync.CANCEL_GRACE = sync.CANCEL_GRACE, 0.5
        try:
            with pytest.raises(ifx.QueryTimeoutError):
                conn.cursor().execute("delete from t")
        finally:
            sync.CANCEL_GRACE = grace
        assert time.monotonic() - started < 5
        assert conn.closed


def _urgent_byte(sock) -> bytes:
    deadline = time.monotonic() + 5
    while True:
        try:
            # SSLSocket.recv() takes no flags.
            return socket.socket.recv(sock, 1, socket.MSG_OOB)
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.02)


def _interrupting_server(received: list, **options) -> FakeServer:
    """Answers a statement only once the cancel byte has arrived, with SQL error -213."""

    def handler(sock, request):
        if request == EXIT:
            return EXIT
        received.append(_urgent_byte(sock))
        # SQ_ERR -213: sqlcode, isam, 4-byte offset, empty message.
        return b"\x00\x0d\xff\x2b\x00\x00\x00\x00\x00\x00\x00\x00" + EOT

    return FakeServer(handler, **options)


def test_time_limit_sends_the_cancel_byte():
    received: list = []
    with _interrupting_server(received) as server:
        conn = connect(server, timeout=0.5, autocommit=True)
        with pytest.raises(ifx.QueryTimeoutError) as info:
            conn.cursor().execute("delete from t")
        assert info.value.sqlcode == -213
        assert received == [b"B"]
        # The reply was complete, but the connection must not go back to a pool.
        assert not conn.closed and not conn.usable
        conn.close()


def test_cancel_from_another_thread():
    received: list = []
    with _interrupting_server(received) as server:
        conn = connect(server, autocommit=True)
        threading.Timer(0.3, conn.cancel).start()
        with pytest.raises(ifx.OperationalError) as info:
            conn.cursor().execute("delete from t")
        assert info.value.sqlcode == -213 and received == [b"B"]
        conn.close()


def test_ctrl_c_interrupts_the_wait():
    """A blocked read must notice Ctrl+C (on Windows it would not without the short slices)."""
    received: list = []
    with _interrupting_server(received) as server:
        conn = connect(server, autocommit=True)
        timer = threading.Timer(0.3, _thread.interrupt_main)
        started = time.monotonic()
        with pytest.raises(KeyboardInterrupt):
            timer.start()
            conn.cursor().execute("delete from t")
        assert time.monotonic() - started < 3
        assert conn.closed
        time.sleep(0.3)
        assert received == [b"B"]  # the server was told to stop working


def test_cancel_between_statements_sends_nothing():
    with FakeServer() as server:
        conn = connect(server)
        conn.cancel()
        assert conn.usable
        conn.close()


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    folder = tmp_path_factory.mktemp("tls")
    key, cert = folder / "key.pem", folder / "cert.pem"
    command = [
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        "2",
        "-keyout",
        str(key),
        "-out",
        str(cert),
        "-subj",
        "/CN=localhost",
        "-addext",
        "subjectAltName=IP:127.0.0.1",
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pytest.skip("openssl is not available")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    return context, str(cert)


def test_tls(certificate):
    context, cert = certificate
    with FakeServer(ssl_context=context) as server:
        conn = connect(server, ssl=True, ssl_ca_file=cert)
        assert conn._transport.is_alive()
        conn.close()
        connect(server, ssl=True, trust_server_certificate=True).close()
        with pytest.raises(ifx.OperationalError):
            connect(server, ssl=True)  # the certificate is not trusted


def test_is_alive():
    with FakeServer() as server:
        conn = connect(server)
        assert conn._transport.is_alive()
        server.clients[-1].sendall(b"\x00\x0c")  # a server never speaks first
        time.sleep(0.2)
        assert not conn._transport.is_alive()
        conn.close()


def test_pool_replaces_a_connection_the_server_dropped():
    with (
        FakeServer() as server,
        ifx.ConnectionPool(
            max_size=1, host="127.0.0.1", port=server.port, server="s", user="u", password="p"
        ) as pool,
    ):
        with pool.connection() as first:
            pass
        # close() alone would not do: on Linux the connection stays open for as long as the
        # server's thread waits in recv().
        server.clients[-1].shutdown(socket.SHUT_RDWR)
        time.sleep(0.2)
        with pool.connection() as second:
            assert second is not first
        assert pool.size == 1


def test_pool_limit_and_waiting():
    with FakeServer() as server:
        pool = ifx.ConnectionPool(
            max_size=1, timeout=0.2, host="127.0.0.1", port=server.port, server="s", user="u", password="p"
        )
        held = pool.acquire()
        with pytest.raises(ifx.PoolTimeoutError):
            pool.acquire()
        got: list = []
        waiter = threading.Thread(target=lambda: got.append(pool.acquire(timeout=5)))
        waiter.start()
        time.sleep(0.2)
        pool.release(held)
        waiter.join(5)
        assert got == [held] and pool.size == 1
        # Closing the pool wakes those who wait, and takes back what is in use.
        failed: list = []

        def wait():
            try:
                pool.acquire(timeout=5)
            except ifx.InterfaceError as exc:
                failed.append(exc)

        waiter = threading.Thread(target=wait)
        waiter.start()
        time.sleep(0.2)
        pool.close()
        waiter.join(5)
        assert failed
        pool.release(held)
        assert pool.size == 0 and held.closed


def test_pool_survives_failed_logins():
    probe = socket.create_server(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    pool = ifx.ConnectionPool(
        max_size=1, host="127.0.0.1", port=port, server="s", user="u", password="p", login_timeout=2
    )
    for _ in range(3):
        with pytest.raises(ifx.OperationalError):
            pool.acquire()
    assert pool.size == 0


@pytest.mark.parametrize("arguments", [{"user": ""}, {"server": ""}, {"password": None}])
def test_missing_arguments(arguments):
    values = {"server": "s", "user": "u", "password": "p", **arguments}
    with pytest.raises(ifx.ProgrammingError):
        ifx.connect("127.0.0.1", 1, **values)
