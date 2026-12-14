"""Pure functions on bytes. This is the part Cython compiles (from the same ``.py`` files).

``INFORMIX_THIN_IMPL=python|cython`` forces one of the two versions; asking for one that
cannot be provided is an import error, so tests cannot silently run the same one twice.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
from pathlib import Path

#: Modules that setup.py compiles.
_COMPILED = ("codeset", "wire", "packed", "rows", "bind")
#: All modules, in an order in which each one only needs earlier ones.
_MODULES = ("codeset", "wire", "bson", "packed", "rows", "bind")

_forced = os.environ.get("INFORMIX_THIN_IMPL", "").strip().lower()
if _forced not in ("", "python", "cython"):
    raise ImportError(f"INFORMIX_THIN_IMPL must be 'python' or 'cython', not {_forced!r}")


def _load_source(name: str) -> None:
    """Import the ``.py`` file even when a compiled module sits next to it."""
    full_name = f"{__name__}.{name}"
    spec = importlib.util.spec_from_file_location(full_name, Path(__file__).with_name(f"{name}.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = module
    spec.loader.exec_module(module)
    globals()[name] = module


for _name in _MODULES:
    if _forced == "python":
        _load_source(_name)
    else:
        importlib.import_module(f"{__name__}.{_name}")

_not_compiled = [
    name for name in _COMPILED if (sys.modules[f"{__name__}.{name}"].__file__ or "").endswith(".py")
]
implementation = "python" if _not_compiled else "cython"
if _forced == "cython" and _not_compiled:
    raise ImportError(
        "INFORMIX_THIN_IMPL=cython, but these modules are not compiled: " + ", ".join(_not_compiled)
    )
