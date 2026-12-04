"""Build script for the optional C extension ``erase._erase``.

All project metadata lives in pyproject.toml. This file exists only because
the extension decision is dynamic, which static configuration cannot express:

* PyPy, GraalPy and other non-CPython interpreters never build it; they use
  the pure-Python implementation.
* ERASE_PURE_BUILD=1 builds no extension at all, which gives the
  py3-none-any wheel.
* Otherwise the extension is optional: if there is no working C compiler,
  setuptools prints a warning and the install falls back to pure Python.
  ERASE_REQUIRE_C=1 (set in CI and in the cibuildwheel config) turns a
  failed compile into a build error instead.

No extra compiler flags are passed, so the same build works with GCC, Clang
and MSVC.
"""

import os
import sys

from setuptools import Extension, setup


def _ext_modules():
    if os.environ.get("ERASE_PURE_BUILD") == "1":
        return []
    if sys.implementation.name != "cpython":
        return []
    return [
        Extension(
            "erase._erase",
            sources=["csrc/_erase.c"],
            optional=os.environ.get("ERASE_REQUIRE_C") != "1",
        )
    ]


setup(ext_modules=_ext_modules())
