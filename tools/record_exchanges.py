"""Record the traffic of tests/scenarios.py after login, for the offline replay tests.

Needs a test server (see tests/livesettings.py). The login, which holds the password, is
not recorded.

    uv run python tools/record_exchanges.py            # all scenarios
    uv run python tools/record_exchanges.py select     # only these; the others are kept
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

import informix_thin  # noqa: E402
from livesettings import connect_arguments  # noqa: E402
from scenarios import SCENARIOS  # noqa: E402


class Recorder:
    """Stands between the transport and its socket."""

    def __init__(self, sock) -> None:
        self.sock = sock
        self.exchanges: list[list[str]] = []

    def sendall(self, data) -> None:
        self.exchanges.append([bytes(data).hex(), ""])
        self.sock.sendall(data)

    def recv(self, size: int) -> bytes:
        data = self.sock.recv(size)
        self.exchanges[-1][1] += data.hex()
        return data

    def __getattr__(self, name: str):
        return getattr(self.sock, name)


def main() -> None:
    target = ROOT / "tests" / "fixtures" / "exchanges.json"
    wanted = sys.argv[1:] or list(SCENARIOS)
    arguments = connect_arguments()
    if arguments is None:
        sys.exit("no test server configured")
    with informix_thin.connect(**arguments, autocommit=True) as admin:
        cursor = admin.cursor()
        try:
            cursor.execute("drop database ifxthin_rec")
        except informix_thin.Error:
            pass
        cursor.execute("create database ifxthin_rec with log")
    try:
        recorded = json.loads(target.read_text(encoding="utf-8")) if sys.argv[1:] else {}
        for name in wanted:
            scenario = SCENARIOS[name]
            conn = informix_thin.connect(**arguments, database="ifxthin_rec", discover_locale=False)
            recorder = Recorder(conn._transport.sock)
            conn._transport.sock = recorder
            result = scenario(conn)
            count = len(recorder.exchanges)
            recorded[name] = {
                "server_version": conn.server_version,
                "capabilities": sorted(conn._session.caps.bits),
                "encoding": conn.encoding,
                "exchanges": recorder.exchanges[:count],
                "result": repr(result),
            }
            conn.close()
    finally:
        with informix_thin.connect(**arguments, autocommit=True) as admin:
            admin.cursor().execute("drop database ifxthin_rec")
    target.write_text(json.dumps(recorded, indent=1), encoding="utf-8")
    for name, entry in recorded.items():
        print(name, len(entry["exchanges"]), "exchanges")


if __name__ == "__main__":
    main()
