"""Errors: bad arguments (S5 rejection, S7) and exceptions from comparisons (S3)."""

import os
import re
import subprocess
import sys
import textwrap
from decimal import Decimal, InvalidOperation

import pytest

IS_CPYTHON = sys.implementation.name == "cpython"


def same(a, b):
    return len(a) == len(b) and all(x is y for x, y in zip(a, b))


def not_a_mutable_sequence(obj):
    message = f"erase() argument 1 must be a mutable sequence, not {type(obj).__name__}"
    return pytest.raises(TypeError, match="^" + re.escape(message) + "$")


class Boom(Exception):
    pass


class BaseBoom(BaseException):
    pass


class Bomb:
    """Raises from __eq__, whichever side of == it is on."""

    def __init__(self, exc=Boom):
        self.exc = exc

    def __eq__(self, other):
        raise self.exc("boom")

    __hash__ = object.__hash__


# ----------------------------------------------------------- arguments (S7)


def test_wrong_number_of_arguments(impl):
    with pytest.raises(TypeError):
        impl()
    with pytest.raises(TypeError):
        impl([])
    with pytest.raises(TypeError):
        impl([], 1, 2)
    with pytest.raises(TypeError):
        impl([1], 1, 2, 3)


def test_keyword_arguments_are_rejected(impl):
    a = [1, 2, 1]
    with pytest.raises(TypeError):
        impl(seq=a, value=1)
    with pytest.raises(TypeError):
        impl(a, value=1)
    with pytest.raises(TypeError):
        impl(a, 1, value=1)
    with pytest.raises(TypeError):
        impl(a, 1, extra=0)
    with pytest.raises(TypeError):
        impl(**{"seq": a, "value": 1})
    assert a == [1, 2, 1]
    assert impl(a, 1, **{}) == 2
    assert impl(*[a, 2]) == 1
    assert a == []


@pytest.mark.parametrize(
    "obj",
    [(1, 2), "ab", b"ab", range(3), {1: 2}, {1, 2}, frozenset({1}), None, 1, 1.5, object()],
    ids=lambda o: type(o).__name__,
)
def test_not_a_mutable_sequence_message(impl, obj):
    with not_a_mutable_sequence(obj):
        impl(obj, 1)


def test_rejection_does_not_compare(impl):
    # The value's __eq__ would raise if anything were compared.
    for obj in [(1, 2), "ab", {1: 2}, {1}, None]:
        with not_a_mutable_sequence(obj):
            impl(obj, Bomb())


# --------------------------------------------------- exceptions (S3)


@pytest.mark.parametrize("pos", [0, 1, 4, 8, 9])
def test_exception_from_an_item_propagates(impl, pos):
    value = "".join(["v", "v"])
    items = ["vv", "a", "".join(["v", "v"]), "b", value, "c", 1, "vv", None, "d"]
    items[pos] = Bomb()
    a = list(items)
    with pytest.raises(Boom):
        impl(a, value)
    assert same(a, items)


def test_exception_from_the_value_propagates(impl):
    value = Bomb()
    items = [value, value, 1, value]  # identical items match without comparing
    a = list(items)
    with pytest.raises(Boom):
        impl(a, value)
    assert same(a, items)
    a = [value, value]
    assert impl(a, value) == 2 and a == []


def test_exception_after_some_comparisons(impl):
    calls = []

    class LateBomb:
        def __init__(self, k):
            self.k = k

        def __eq__(self, other):
            calls.append(self.k)
            if self.k == 3:
                raise Boom(self.k)
            return self.k % 2 == 0

        __hash__ = object.__hash__

    items = [LateBomb(k) for k in range(6)]
    a = list(items)
    with pytest.raises(Boom):
        impl(a, "value")
    assert same(a, items)
    assert calls == [0, 1, 2, 3]


def test_exception_from_truth_test(impl):
    class BadBool:
        def __bool__(self):
            raise Boom("bool")

    class WrongBool:
        def __bool__(self):
            return 1  # TypeError: __bool__ should return bool

    class NegativeLen:
        def __len__(self):
            return -1  # ValueError

    class R:
        def __init__(self, result):
            self.result = result

        def __eq__(self, other):
            return self.result

        __hash__ = object.__hash__

    for result, exc in [(BadBool(), Boom), (WrongBool(), TypeError), (NegativeLen(), ValueError)]:
        items = ["value", R(False), R(result), "value"]
        a = list(items)
        with pytest.raises(exc):
            impl(a, "value")
        assert same(a, items)


def test_base_exception_propagates(impl):
    items = [1, Bomb(BaseBoom), 1]
    a = list(items)
    with pytest.raises(BaseBoom):
        impl(a, 1)
    assert same(a, items)


def test_exception_from_c_level_comparison(impl):
    # Comparing with a signaling NaN raises InvalidOperation from C code.
    snan = Decimal("sNaN")
    items = [Decimal(1), 1, Decimal(2), "x"]
    a = list(items)
    with pytest.raises(InvalidOperation):
        impl(a, snan)
    assert same(a, items)
    items = [1, snan, 1]
    a = list(items)
    with pytest.raises(InvalidOperation):
        impl(a, 1)
    assert same(a, items)


def test_recursion_error_propagates(impl):
    class Recursive:
        def __eq__(self, other):
            return self == other  # endless recursion -> RecursionError

        __hash__ = object.__hash__

    items = [1, Recursive(), 2]
    a = list(items)
    with pytest.raises(RecursionError):
        impl(a, 1)
    assert same(a, items)


# -------------------------------------------- BytesWarning (-b / -bb)

_BYTES_WARNING_SCRIPT = textwrap.dedent(
    """
    import json, sys, warnings
    from erase import _pure
    impls = {"pure": _pure.erase}
    try:
        from erase import _erase
    except ImportError:
        pass
    else:
        impls["c"] = _erase.erase
    results = {}
    for name, fn in sorted(impls.items()):
        out = []
        for value in (b"a", "a", 1, b"zz", None):
            items = ["a", 1, b"a", None, "b", b"b", 2.5]
            a = list(items)
            with warnings.catch_warnings(record=True) as caught:
                if sys.flags.bytes_warning == 1:
                    warnings.simplefilter("always")
                try:
                    outcome = fn(a, value)
                except BytesWarning as exc:
                    outcome = "BytesWarning: " + str(exc)
            unchanged = len(a) == len(items) and all(x is y for x, y in zip(a, items))
            out.append([repr(value), outcome, [str(w.message) for w in caught], unchanged])
        results[name] = out
    print(json.dumps(results))
    """
)


def _run_with_flags(flag):
    import erase

    package_parent = os.path.dirname(os.path.dirname(os.path.abspath(erase.__file__)))
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([package_parent] + [p for p in [env.get("PYTHONPATH")] if p])
    proc = subprocess.run(
        [sys.executable, flag, "-c", _BYTES_WARNING_SCRIPT],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    import json

    return json.loads(proc.stdout)


@pytest.mark.skipif(not IS_CPYTHON, reason="BytesWarning behaviour is CPython's")
def test_bytes_warning_as_error_same_in_both_implementations():
    results = _run_with_flags("-bb")
    pure = results["pure"]
    for value_repr, outcome, _, unchanged in pure:
        if value_repr in ("b'a'", "1", "b'zz'"):
            # str/int items compared with bytes, or bytes items with an int
            assert str(outcome).startswith("BytesWarning"), (value_repr, outcome)
            assert unchanged
    if "c" in results:
        assert results["c"] == pure
    elif os.environ.get("ERASE_REQUIRE_C") == "1":
        pytest.fail("the C extension is required but was not importable in the subprocess")


@pytest.mark.skipif(not IS_CPYTHON, reason="BytesWarning behaviour is CPython's")
def test_bytes_warning_same_in_both_implementations():
    results = _run_with_flags("-b")
    pure = results["pure"]
    by_value = {value_repr: (outcome, messages) for value_repr, outcome, messages, _ in pure}
    assert by_value["b'a'"][0] == 1 and by_value["b'a'"][1]
    assert by_value["None"] == (1, [])  # None is compared without warnings
    if "c" in results:
        assert results["c"] == pure
    elif os.environ.get("ERASE_REQUIRE_C") == "1":
        pytest.fail("the C extension is required but was not importable in the subprocess")
