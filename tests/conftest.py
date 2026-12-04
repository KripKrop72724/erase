"""Shared fixtures for the erase test suite.

Every test that takes the ``impl`` fixture runs twice: once against the C
extension ``erase._erase`` ("c") and once against the pure-Python
implementation ``erase._pure`` ("pure").  Both are tested whatever
``import erase`` selected, so ERASE_PURE does not change what runs here.

The "c" runs are skipped when the extension cannot be imported (PyPy, the
py3-none-any wheel, a source install without a compiler) -- unless
ERASE_REQUIRE_C=1 is set, which turns a missing extension into an error.  CI
sets it for every binary wheel.

ERASE_STRESS=1 makes the randomized tests run many more trials.

The tests only use the installed (or PYTHONPATH-provided) ``erase`` package,
so they also run as ``pytest <checkout>/tests`` against an installed wheel.
"""

import os

import pytest

REQUIRE_C = os.environ.get("ERASE_REQUIRE_C") == "1"


def c_erase():
    """erase() of the C extension; skips (or fails, with ERASE_REQUIRE_C=1) if absent."""
    try:
        from erase import _erase
    except ImportError as exc:
        if REQUIRE_C:
            pytest.fail(
                f"ERASE_REQUIRE_C=1 but erase._erase cannot be imported: {exc!r}",
                pytrace=False,
            )
        pytest.skip(f"C extension erase._erase is not available ({exc})")
    return _erase.erase


def pure_erase():
    """erase() of the pure-Python implementation."""
    from erase import _pure

    return _pure.erase


@pytest.fixture(params=["c", "pure"])
def impl(request):
    """The erase(seq, value, /) function of one implementation."""
    return c_erase() if request.param == "c" else pure_erase()


@pytest.fixture
def both():
    """(c_erase, pure_erase), for tests that check the two agree exactly."""
    return c_erase(), pure_erase()
