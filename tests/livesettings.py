"""Where the live tests find a server.

Either ``INFORMIX_THIN_TEST_HOST``, ``_PORT``, ``_SERVER``, ``_USER``, ``_PASSWORD`` and
``_AUTHENTICATION``, or ``INFORMIX_THIN_TEST_ENV_FILE`` naming a file with a
``INFORMIX_DEMO_CONNECTION=Host=...;Service=...;Server=...`` line (the Informix.Data demos
use one). The same names may also be put in a ``.env`` file at the project root, which is
not in git.
"""

from __future__ import annotations

import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


def _read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
            value = value[1:-1]
        values[key.removeprefix("export ").strip()] = value
    return values


def connect_arguments() -> dict | None:
    """Keyword arguments for ``informix_thin.connect`` (without a database), or ``None``."""
    local = _read_env(_ROOT / ".env")

    def get(name: str) -> str | None:
        return os.environ.get(name) or local.get(name)

    if get("INFORMIX_THIN_TEST_SERVER"):
        arguments = {
            "host": get("INFORMIX_THIN_TEST_HOST"),
            "port": int(get("INFORMIX_THIN_TEST_PORT") or 9088),
            "server": get("INFORMIX_THIN_TEST_SERVER"),
            "user": get("INFORMIX_THIN_TEST_USER"),
            "password": get("INFORMIX_THIN_TEST_PASSWORD"),
        }
        if get("INFORMIX_THIN_TEST_AUTHENTICATION"):
            arguments["authentication"] = get("INFORMIX_THIN_TEST_AUTHENTICATION")
        return arguments

    env_file = get("INFORMIX_THIN_TEST_ENV_FILE")
    if not env_file:
        return None
    text = _read_env(Path(env_file)).get("INFORMIX_DEMO_CONNECTION")
    if not text:
        return None
    parts = {}
    for item in text.split(";"):
        key, _, value = item.partition("=")
        parts[key.strip().lower().replace(" ", "")] = value.strip()
    arguments = {
        "host": parts.get("host"),
        "port": int(parts.get("service") or 9088),
        "server": parts.get("server"),
        "user": parts.get("userid") or parts.get("uid"),
        "password": parts.get("password") or parts.get("pwd"),
    }
    if parts.get("authentication", "").lower() == "pam":
        arguments["authentication"] = "pam"
    return arguments
