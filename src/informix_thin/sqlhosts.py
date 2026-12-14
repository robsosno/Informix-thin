"""Looking a server name up in the sqlhosts file (or, on Windows, the registry)."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from .errors import OperationalError


@dataclass(frozen=True)
class Endpoint:
    host: str
    port: int
    ssl: bool = False
    pam: bool = False
    group: bool = False


@dataclass(frozen=True)
class _Entry:
    name: str
    nettype: str
    host: str
    service: str
    group: str | None
    pam: bool


def _parse_options(text: str) -> tuple[str | None, bool]:
    group, pam = None, False
    for option in text.split(","):
        key, _, value = option.partition("=")
        key, value = key.strip().lower(), value.strip()
        if key == "g":
            group = value
        elif key == "s" and value == "4":
            pam = True
    return group, pam


def _read(path: Path) -> list[str] | None:
    try:
        return path.read_text(encoding="latin-1").splitlines()
    except OSError:
        return None


def _entries(lines: list[str]) -> dict[str, _Entry]:
    found = {}
    for raw in lines:
        fields = raw.split("#", 1)[0].split()
        if len(fields) < 4:
            continue
        group, pam = _parse_options(fields[4] if len(fields) > 4 else "")
        found[fields[0].lower()] = _Entry(fields[0], fields[1], fields[2], fields[3], group, pam)
    return found


def _registry_entry(server: str) -> _Entry | None:
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Informix\SQLHOSTS\{server}") as key:
            values = {}
            for name in ("HOST", "SERVICE", "PROTOCOL", "OPTIONS"):
                try:
                    values[name] = str(winreg.QueryValueEx(key, name)[0])
                except OSError:
                    values[name] = ""
    except OSError:
        return None
    if not (values["HOST"] and values["SERVICE"] and values["PROTOCOL"]):
        return None
    group, pam = _parse_options(values["OPTIONS"])
    return _Entry(server, values["PROTOCOL"], values["HOST"], values["SERVICE"], group, pam)


def _service_port(service: str) -> int:
    if service.isdigit():
        return int(service)
    paths = [Path("/etc/services")]
    root = os.environ.get("SystemRoot") or os.environ.get("windir")
    if root:
        paths.insert(0, Path(root, "System32", "drivers", "etc", "services"))
    for path in paths:
        for line in _read(path) or []:
            fields = line.split("#", 1)[0].split()
            if len(fields) >= 2 and fields[0].lower() == service.lower():
                port = fields[1].split("/")[0]
                if port.isdigit():
                    return int(port)
    raise OperationalError(f"cannot resolve the service name '{service}' to a port", -931)


def resolve(server: str, path: str | os.PathLike | None = None) -> Endpoint:
    """Find ``server`` in ``path``, ``$INFORMIXSQLHOSTS``, ``$INFORMIXDIR/etc/sqlhosts``
    or the Windows registry."""
    candidates = []
    if path:
        candidates.append(Path(path))
    else:
        if os.environ.get("INFORMIXSQLHOSTS"):
            candidates.append(Path(os.environ["INFORMIXSQLHOSTS"]))
        if os.environ.get("INFORMIXDIR"):
            candidates.append(Path(os.environ["INFORMIXDIR"], "etc", "sqlhosts"))
    entries: dict[str, _Entry] = {}
    opened = False
    for candidate in candidates:
        lines = _read(candidate)
        if lines is not None:
            opened = True
            entries = _entries(lines)
            break
    entry = entries.get(server.lower()) or (None if path else _registry_entry(server))
    if entry is None:
        searched = ", ".join(map(str, candidates)) or "nothing (set INFORMIXSQLHOSTS or pass host=)"
        code = -25555 if opened else -25553
        raise OperationalError(f"server '{server}' was not found in sqlhosts; searched: {searched}", code)

    in_group = False
    if entry.nettype.lower() == "group":
        members = [e for e in entries.values() if (e.group or "").lower() == entry.name.lower()]
        if not members:
            raise OperationalError(f"sqlhosts group '{entry.name}' has no members", -25563)
        entry, in_group = members[0], True
    net = entry.nettype.lower()
    if net.startswith(("onipc", "dr")):
        raise OperationalError(f"sqlhosts protocol '{entry.nettype}' is not a network protocol", -25563)
    return Endpoint(
        entry.host,
        _service_port(entry.service),
        ssl=net in ("onsocssl", "ontlissl"),
        pam=entry.pam,
        group=in_group,
    )
