"""Randomized differential test of S1-S3 against a straightforward reference.

Each trial builds a list from a pool of objects of many types (ints, bools,
floats incl. NaN and -0.0, complex, Fraction, Decimal, str of every kind,
bytes, None, containers, and classes with unusual __eq__ methods), picks a
value, and runs both the reference and the implementation on separately
built but identical copies of the scenario.  Return value, final contents
(object for object), exception type and the log of every Python-level
comparison must match.  On CPython, list.count() serves as a second oracle.

About 3000 trials per implementation by default; ERASE_STRESS=1 runs 200000.
"""

import os
import random
import sys
from decimal import Decimal
from fractions import Fraction

import pytest

STRESS = os.environ.get("ERASE_STRESS") == "1"
TRIALS = 200_000 if STRESS else 3000
IS_CPYTHON = sys.implementation.name == "cpython"


def reference(lst, value):
    """S1-S3 by the book: each item compared once, in order, item on the left."""
    kept = []
    for x in lst:
        if not (x is value or x == value):
            kept.append(x)
    removed = len(lst) - len(kept)
    lst[:] = kept
    return removed


class Boom(Exception):
    pass


class Scenario:
    """A fresh pool of objects; Python-level comparisons are logged by label."""

    def __init__(self):
        self.log = []
        self.labels = {}

    def label(self, obj):
        return self.labels.get(id(obj), "?")

    def build_pool(self):
        sc = self

        class Logged:
            __slots__ = ("tag",)

            def __init__(self, tag):
                self.tag = tag

            __hash__ = object.__hash__

            def note(self, other, result):
                sc.log.append((self.tag, sc.label(other), repr(result)))

        class Eq(Logged):
            """Equal to Eq objects with the same tag."""

            def __eq__(self, other):
                result = isinstance(other, Eq) and other.tag == self.tag
                self.note(other, result)
                return result

        class SubEq(Eq):
            """Subclass overriding __eq__: tried first when it is the right operand."""

            def __eq__(self, other):
                result = isinstance(other, Eq)
                self.note(other, result)
                return result

        class Always(Logged):
            def __eq__(self, other):
                self.note(other, True)
                return True

        class Never(Logged):
            def __eq__(self, other):
                self.note(other, False)
                return False

        class NotImpl(Logged):
            def __eq__(self, other):
                self.note(other, NotImplemented)
                return NotImplemented

        class Truthy(Logged):
            """Returns a non-bool result, which must be truth-tested once."""

            def __eq__(self, other):
                self.note(other, self.tag)
                return Result(self.tag)

        class Result:
            def __init__(self, value):
                self.value = value

            def __bool__(self):
                sc.log.append(("bool", repr(self.value)))
                if self.value == "raise":
                    raise Boom("bool")
                return bool(self.value)

        class Toggle(Logged):
            """Stateful: equal on every other call."""

            def __eq__(self, other):
                self.tag = not self.tag
                self.note(other, self.tag)
                return self.tag

        class Raiser(Logged):
            def __eq__(self, other):
                self.note(other, "raise")
                raise Boom(self.tag)

        class Str(str):
            pass

        class Int(int):
            def __eq__(self, other):
                sc.log.append(("Int", sc.label(other)))
                return int(self) == other

            __hash__ = int.__hash__

        nan_a, nan_b = float("nan"), float("nan")
        pool = [
            # numbers
            0, 1, -1, 2, True, False, 1.0, 2.0, 0.0, -0.0, 1e300, nan_a, nan_b, float("inf"),
            1 + 0j, 0j, 2j, Fraction(1), Fraction(1, 2), Decimal(1), Decimal("0.5"), Decimal("NaN"),
            Decimal("sNaN"),
            2**62, 2**63, -(2**63), int("9" * 30), int("9" * 30), 10**30, Int(1), Int(2),
            # text and bytes
            "a", "ab", "".join(["a", "b"]), "é", "".join(["é", "e"]), "€x", "😀", "".join(["😀", "x"]),
            "", "x" * 40, "".join(["x"] * 40), Str("ab"), b"a", b"ab", bytes([97, 98]), bytearray(b"ab"),
            # None and containers
            None, (), (1,), (1.0,), (1, "a"), [], [1], [1.0], [[1]], {}, {1: 1}, {1: 1.0},
            frozenset({1}), {1},
            # custom comparisons
            Eq(1), Eq(1), Eq(2), SubEq(1), Always(0), Never(0), NotImpl(0), NotImpl(1),
            Truthy("yes"), Truthy(""), Truthy(0), Truthy(2.5), Truthy([]), Truthy("raise"),
            Toggle(False), Toggle(True), Raiser(0),
        ]
        # On PyPy equal ints and floats are the same object (and have the same
        # id): keep one of each so that every object has its own label.
        unique, seen = [], set()
        for obj in pool:
            if id(obj) not in seen:
                seen.add(id(obj))
                unique.append(obj)
        if IS_CPYTHON:
            assert len(unique) == len(pool)
        self.labels = {id(o): i for i, o in enumerate(unique)}
        return unique


def _pool_layout():
    pool = Scenario().build_pool()
    raising = sorted(
        i for i, o in enumerate(pool)
        if type(o).__name__ == "Raiser"
        or getattr(o, "tag", None) == "raise"
        or (isinstance(o, Decimal) and o.is_snan())
    )
    return len(pool), raising


# Raiser, Truthy("raise") and the signaling NaN make a comparison raise; they
# are picked rarely so that most trials complete.
POOL_SIZE, RAISING = _pool_layout()
COMMON = [i for i in range(POOL_SIZE) if i not in RAISING]


def make_case(seed):
    """The pool indices of the list and of the value for one trial."""
    rng = random.Random(seed)
    focus = rng.sample(COMMON, rng.randrange(1, 9))  # a few values, often repeated

    def pick():
        r = rng.random()
        if r < 0.01:
            return rng.choice(RAISING)
        if r < 0.6:
            return rng.choice(focus)
        return rng.choice(COMMON)

    n = rng.choice([0, 1, 2, 3, 5, 8, 13, 21, 40])
    indices = [pick() for _ in range(n)]
    if indices and rng.random() < 0.3:
        value = ("item", rng.randrange(n))
    else:
        value = ("pool", pick())
    return indices, value


def run(fn, case):
    """Build the scenario of `case` afresh and run fn on it."""
    indices, (where, which) = case
    sc = Scenario()
    pool = sc.build_pool()
    lst = [pool[i] for i in indices]
    value = lst[which] if where == "item" else pool[which]
    before = list(lst)
    try:
        result = fn(lst, value)
    except Exception as exc:  # compared below; any exception type is allowed
        result = type(exc)
        assert len(lst) == len(before) and all(x is y for x, y in zip(lst, before)), "changed on error"
    return result, [sc.label(x) for x in lst], sc.log


def count_only(lst, value):
    return lst.count(value)


def test_differential(impl):
    for seed in range(TRIALS):
        case = make_case(seed)
        expected = run(reference, case)
        got = run(impl, case)
        assert got == expected, f"seed={seed} case={case}"
        if IS_CPYTHON:
            # list.count() applies the same test, in the same order
            count, _, log = run(count_only, case)
            assert (count, log) == (expected[0], expected[2]), f"seed={seed}"


def test_differential_with_value_in_list(impl):
    # every item is the value object or equal to it in some way
    for seed in range(TRIALS // 10):
        rng = random.Random(seed)
        indices, _ = make_case(seed)
        if not indices:
            continue
        case = (indices, ("item", rng.randrange(len(indices))))
        assert run(impl, case) == run(reference, case), f"seed={seed}"


@pytest.mark.parametrize("n", [100, 3000])
def test_differential_long_lists(impl, n):
    for seed in range(20 if not STRESS else 500):
        rng = random.Random(seed)
        _, value = make_case(seed)
        base, _ = make_case(seed + 1)
        if not base:
            base = [0]
        indices = [rng.choice(base) for _ in range(n)]
        case = (indices, value if value[0] == "pool" else ("item", rng.randrange(n)))
        assert run(impl, case) == run(reference, case), f"seed={seed}"
