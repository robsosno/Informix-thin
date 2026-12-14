"""Recorded server replies played back to the driver: what it sends must match the
recording, and however the replies are cut up the result must be the same or an error."""

from __future__ import annotations

import pytest

import informix_thin as ifx
from fakeserver import RECORDED, replay_connection
from scenarios import SCENARIOS


def _drop(conn) -> None:
    """End without a goodbye: the recording stops where the scenario does."""
    conn._transport.close()
    conn.close()


def _run(name: str, **options):
    conn, sock = replay_connection(name, **options)
    try:
        return repr(SCENARIOS[name](conn)), conn, sock
    except BaseException:
        _drop(conn)
        raise


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_replay(name):
    result, conn, sock = _run(name)
    assert result == RECORDED[name]["result"]
    assert sock.index == len(sock.exchanges)
    _drop(conn)


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_replay_one_byte_at_a_time(name):
    result, conn, _ = _run(name, chunk=1)
    assert result == RECORDED[name]["result"]
    _drop(conn)


def _cut_points(name: str) -> list[int]:
    total = sum(len(reply) // 2 for _, reply in RECORDED[name]["exchanges"])
    if total < 700:
        return list(range(total))
    # Every position near both ends and a spread of the others.
    return sorted({*range(300), *range(total - 300, total), *range(0, total, 37)})


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_replay_cut_off_anywhere(name):
    """A server that stops in the middle: a clear error, a closed connection, no hang."""
    for cut in _cut_points(name):
        conn, _ = replay_connection(name, cut=cut)
        with pytest.raises((ifx.OperationalError, ifx.LoadError)) as info:
            SCENARIOS[name](conn)
        assert info.value.sqlcode == -908 and info.value.connection_unusable, cut
        assert getattr(info.value, "row", 0) == 0, cut  # a lost connection is not about a record
        assert conn.closed, cut


def test_unknown_message_closes_the_connection():
    conn, sock = replay_connection("select")
    first_request, _ = sock.exchanges[0]
    sock.exchanges[0] = (first_request, b"\x44\x30\x00\x00")
    with pytest.raises(ifx.ProtocolError, match="unknown message") as info:
        SCENARIOS["select"](conn)
    assert info.value.connection_unusable and conn.closed
    with pytest.raises(ifx.InterfaceError):
        conn.cursor()


def test_interrupt_during_a_reply_closes_the_connection():
    conn, sock = replay_connection("select")

    def interrupted(size):
        raise KeyboardInterrupt

    sock.recv = interrupted
    cancels = []
    conn._transport.send_cancel = lambda: cancels.append(True)
    with pytest.raises(KeyboardInterrupt):
        SCENARIOS["select"](conn)
    assert conn.closed and cancels
