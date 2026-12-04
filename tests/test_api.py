"""The public API: names, version, implementation selection (S8), signatures, docs."""

import importlib
import inspect
import json
import os
import pathlib
import re
import subprocess
import sys

import pytest

import erase
from erase import _pure

HERE = pathlib.Path(__file__).resolve().parent
PYPROJECT = HERE.parent / "pyproject.toml"
# Not resolved: a symlinked package must be found the same way by subprocesses.
PACKAGE_DIR = pathlib.Path(os.path.abspath(erase.__file__)).parent


def c_module():
    try:
        return importlib.import_module("erase._erase")
    except ImportError:
        return None


def run_python(code, **env_changes):
    """Run code in a fresh interpreter that imports the same erase package."""
    env = dict(os.environ)
    for key, val in env_changes.items():
        if val is None:
            env.pop(key, None)
        else:
            env[key] = val
    parent = str(PACKAGE_DIR.parent)
    env["PYTHONPATH"] = os.pathsep.join([parent] + [p for p in [os.environ.get("PYTHONPATH")] if p])
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_public_names():
    assert erase.__all__ == ["erase", "HAS_C_EXTENSION", "__version__"]
    for name in erase.__all__:
        assert hasattr(erase, name)
    assert callable(erase.erase)
    assert type(erase.HAS_C_EXTENSION) is bool


def test_has_c_extension_tells_which_implementation_is_used():
    mod = c_module()
    if erase.HAS_C_EXTENSION:
        assert mod is not None and erase.erase is mod.erase
    else:
        assert erase.erase is _pure.erase
        if mod is not None:
            assert os.environ.get("ERASE_PURE") == "1"


def test_version():
    assert erase.__version__ == "0.1.0"
    assert re.fullmatch(r"\d+\.\d+\.\d+", erase.__version__)


def test_version_matches_pyproject():
    if not PYPROJECT.is_file():
        pytest.skip("pyproject.toml is not next to the tests")
    text = PYPROJECT.read_text(encoding="utf-8")
    project = re.search(r"^\[project\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
    assert project, "no [project] table in pyproject.toml"
    name = re.search(r'^name\s*=\s*"([^"]+)"', project.group(1), re.M)
    version = re.search(r'^version\s*=\s*"([^"]+)"', project.group(1), re.M)
    assert name and name.group(1) == "erase"
    assert version, "no static version in pyproject.toml"
    assert erase.__version__ == version.group(1)


def test_version_matches_installed_metadata():
    from importlib import metadata

    try:
        dist = metadata.distribution("erase")
    except metadata.PackageNotFoundError:
        pytest.skip("erase is not installed (running from a source tree)")
    located = pathlib.Path(dist.locate_file("erase/__init__.py")).resolve()
    if located != pathlib.Path(erase.__file__).resolve():
        pytest.skip("the installed distribution is not the imported package")
    assert dist.version == erase.__version__


def test_erase_pure_environment_variable_selects_pure_python():
    code = (
        "import json, erase\n"
        "from erase import _pure\n"
        "print(json.dumps([erase.HAS_C_EXTENSION, erase.erase is _pure.erase]))"
    )
    assert run_python(code, ERASE_PURE="1") == [False, True]
    has_c = c_module() is not None
    assert run_python(code, ERASE_PURE=None) == [has_c, not has_c]
    assert run_python(code, ERASE_PURE="0") == [has_c, not has_c]


def test_erase_require_c():
    if os.environ.get("ERASE_REQUIRE_C") != "1":
        pytest.skip("ERASE_REQUIRE_C is not set")
    mod = c_module()
    assert mod is not None, "ERASE_REQUIRE_C=1 but erase._erase cannot be imported"
    if os.environ.get("ERASE_PURE") != "1":
        assert erase.HAS_C_EXTENSION is True
        assert erase.erase is mod.erase


def test_signature(impl):
    sig = inspect.signature(impl)
    params = list(sig.parameters.values())
    assert [p.name for p in params] == ["seq", "value"]
    assert all(p.kind is inspect.Parameter.POSITIONAL_ONLY for p in params)
    assert all(p.default is inspect.Parameter.empty for p in params)


def test_docstrings(impl):
    assert impl.__doc__ and "value" in impl.__doc__
    assert impl.__name__ == "erase"
    assert erase.__doc__
    assert _pure.__doc__
    assert _pure._erase_generic.__doc__
    mod = c_module()
    if mod is not None:
        assert mod.__doc__


def test_typing_files_are_installed():
    assert (PACKAGE_DIR / "py.typed").is_file()
    stub = PACKAGE_DIR / "_erase.pyi"
    assert stub.is_file()
    text = stub.read_text(encoding="utf-8")
    assert re.search(r"def erase\(seq: MutableSequence\[Any\], value: object, /\) -> int", text)


def test_import_is_light():
    code = (
        "import json, sys\n"
        "before = set(sys.modules)\n"
        "import erase\n"
        "print(json.dumps(sorted(set(sys.modules) - before)))"
    )
    heavy = {"typing", "collections", "array", "inspect", "re", "decimal", "fractions", "threading"}
    for pure in ("1", None):
        loaded = set(run_python(code, ERASE_PURE=pure))
        assert not loaded & heavy, sorted(loaded & heavy)
        assert "erase" in loaded


def test_works_in_both_modes():
    code = (
        "import json, erase\n"
        "a = ['x', 'y', 'z', 'x', 'x']\n"
        "from collections import deque\n"
        "d = deque([1, 2, 1])\n"
        "print(json.dumps([erase.erase(a, 'x'), a, erase.erase(d, 1), list(d)]))"
    )
    expected = [3, ["y", "z"], 2, [2]]
    assert run_python(code, ERASE_PURE="1") == expected
    assert run_python(code, ERASE_PURE=None) == expected
