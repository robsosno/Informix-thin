"""Optional Cython compilation of the hot path.

The modules in ``informix_thin/_codec`` are ordinary Python files. When a C compiler is
available they are compiled from the very same ``.py`` sources; otherwise the package is
installed as pure Python and works the same, only slower.

``INFORMIX_THIN_PURE=1`` skips compilation (used to build the ``py3-none-any`` wheel).
``INFORMIX_THIN_REQUIRE_CYTHON=1`` turns a failed compilation into an error.
"""

import os

from setuptools import Extension, setup

COMPILED = ["codeset", "wire", "packed", "rows", "bind"]


def extensions() -> list:
    if os.environ.get("INFORMIX_THIN_PURE") == "1":
        return []
    require = os.environ.get("INFORMIX_THIN_REQUIRE_CYTHON") == "1"
    try:
        from Cython.Build import cythonize
    except ImportError:
        if require:
            raise
        return []
    modules = [
        Extension(
            f"informix_thin._codec.{name}",
            [f"src/informix_thin/_codec/{name}.py"],
            optional=not require,
        )
        for name in COMPILED
    ]
    built = cythonize(
        modules,
        build_dir="build/cython",
        compiler_directives={
            "language_level": "3",
            "annotation_typing": False,
            "freethreading_compatible": True,
        },
    )
    # cythonize() drops the flag, so set it again.
    for extension in built:
        extension.optional = not require
    return built


setup(ext_modules=extensions())
