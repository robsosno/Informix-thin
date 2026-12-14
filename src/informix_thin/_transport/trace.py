"""A hex dump of the traffic, with the password masked."""

from __future__ import annotations

import itertools
import threading
import time
from typing import IO

_connections = itertools.count(1)
_lock = threading.Lock()


def _mask(data: bytes, secrets: tuple[bytes, ...], partial: bool) -> bytes:
    for secret in secrets:
        if not secret:
            continue
        data = data.replace(secret, b"*" * len(secret))
        if partial:  # the secret may be split between two received chunks
            for k in range(min(len(secret), len(data)), 0, -1):
                if data.endswith(secret[:k]):
                    data = data[:-k] + b"*" * k
                    break
            for k in range(min(len(secret), len(data)), 0, -1):
                if data.startswith(secret[-k:]):
                    data = b"*" * k + data[k:]
                    break
    return data


class Trace:
    def __init__(self, path: str) -> None:
        self.connection = next(_connections)
        self.operation = 0
        self.label = ""
        self.login = True
        self.secrets: tuple[bytes, ...] = ()
        self._file: IO[str] = open(path, "a", encoding="utf-8")  # noqa: SIM115

    def start(self, label: str) -> None:
        self.operation += 1
        self.label = label

    def dump(self, direction: str, data: bytes) -> None:
        if self.login:
            data = _mask(bytes(data), self.secrets, partial=direction == "<")
        elif direction == ">":
            data = _mask(bytes(data), self.secrets, partial=False)
        lines = [
            f"{time.strftime('%H:%M:%S')}.{int(time.time() * 1000) % 1000:03d} "
            f"conn={self.connection} op={self.operation} {self.label} {direction} {len(data)} bytes\n"
        ]
        for start in range(0, len(data), 16):
            chunk = data[start : start + 16]
            text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
            lines.append(f"  {start:06x}  {chunk.hex(' '):<47}  {text}\n")
        with _lock:
            self._file.writelines(lines)
            self._file.flush()

    def close(self) -> None:
        self._file.close()
