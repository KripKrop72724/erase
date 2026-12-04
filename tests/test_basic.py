"""What erase(seq, value) removes and what it returns (S1, S2), on lists.

Every test runs against both implementations (see conftest.py).  Expected
results come from a reference evaluated on the same interpreter, so the
tests hold where identity semantics differ (on PyPy, equal ints and floats
are always ``is``-identical).
"""

import math
import random
import sys
from decimal import Decimal
from fractions import Fraction

import pytest

IS_CPYTHON = sys.implementation.name == "cpython"


def reference(items, value):
    """The items erase() must keep: those for which not (x is value or x == value)."""
    return [x for x in items if not (x is value or x == value)]


def same(a, b):
    """True if the sequences a and b hold the same objects, in the same order."""
    return len(a) == len(b) and all(x is y for x, y in zip(a, b))


def check(impl, items, value):
    """Run impl on a copy of items and compare with the reference, by identity."""
    expected = reference(items, value)
    a = list(items)
    alias = a
    removed = impl(a, value)
    assert type(removed) is int
    assert removed == len(items) - len(expected)
    assert a is alias
    assert same(a, expected)
    return removed, a


class Key:
    """Equal to other Key objects with the same key: equal but never identical."""

    def __init__(self, key):
        self.key = key

    def __eq__(self, other):
        return isinstance(other, Key) and other.key == self.key

    __hash__ = object.__hash__

    def __repr__(self):
        return f"Key({self.key!r})"


# --------------------------------------------------------------- basics


def test_readme_example(impl):
    a = ["x", "y", "z", "x", "x"]
    assert impl(a, "x") == 3
    assert a == ["y", "z"]


def test_returns_an_int(impl):
    for items, value in [([], 1), ([1], 1), ([1], 2), ([1, 1, 2], 1)]:
        assert type(impl(list(items), value)) is int


def test_empty_list(impl):
    a = []
    assert impl(a, 1) == 0
    assert impl(a, None) == 0
    assert a == []


def test_value_absent_leaves_the_list_alone(impl):
    items = [1, "a", None, 2.5, (1,), b"x", Key(1)]
    a = list(items)
    assert impl(a, "missing") == 0
    assert same(a, items)
    assert impl(a, Key(2)) == 0
    assert same(a, items)


@pytest.mark.parametrize("n", [1, 2, 7, 64, 3000])
def test_everything_removed(impl, n):
    a = ["q"] * n
    assert impl(a, "q") == n
    assert a == []
    a.append(1)
    a.extend(range(3))
    assert a == [1, 0, 1, 2]


def test_single_item(impl):
    a = [5]
    assert impl(a, 6) == 0 and a == [5]
    assert impl(a, 5) == 1 and a == []


@pytest.mark.parametrize("n", [1, 2, 3, 15, 16, 17, 63, 64, 65, 2047, 2048, 2049, 5000])
def test_positions_and_sizes(impl, n):
    target = "".join(["tar", "get"])  # matches are equal to it, some identical
    rng = random.Random(n)

    def hit(i):
        return target if i % 3 else "".join(["targ", "et"])

    patterns = {
        "none": lambda i: False,
        "all": lambda i: True,
        "even": lambda i: i % 2 == 0,
        "odd": lambda i: i % 2 == 1,
        "first": lambda i: i == 0,
        "last": lambda i: i == n - 1,
        "middle block": lambda i: n // 3 <= i < 2 * n // 3,
        "every 7th": lambda i: i % 7 == 3,
        "random 10%": lambda i: rng.random() < 0.1,
        "random 90%": lambda i: rng.random() < 0.9,
    }
    for matches in patterns.values():
        items = [hit(i) if matches(i) else f"keep{i}" for i in range(n)]
        check(impl, items, target)


# ------------------------------------------- identity first, then equality


def test_identity_is_checked_before_equality(impl):
    class NeverEqual:
        def __eq__(self, other):
            return False

        __hash__ = object.__hash__

    o, p = NeverEqual(), NeverEqual()
    removed, a = check(impl, [o, p, o, 1, o], o)
    assert removed == 3
    assert same(a, [p, 1])


def test_nan_objects(impl):
    nan = float("nan")
    other_nan = float("nan")
    items = [nan, other_nan, 1.0, nan, math.inf, math.nan]
    removed, a = check(impl, items, nan)
    if IS_CPYTHON:
        # a NaN equals nothing, so only the very same object is removed
        assert removed == 2
        assert same(a, [other_nan, 1.0, math.inf, math.nan])
    check(impl, items, other_nan)
    check(impl, items, math.nan)
    check(impl, items, float("nan"))


@pytest.mark.parametrize(
    "value", [1, 1.0, True, 1 + 0j, Fraction(1, 1), Decimal("1.0")], ids=repr
)
def test_numbers_that_compare_equal(impl, value):
    items = [1, 1.0, True, 1 + 0j, Fraction(1), Decimal(1), 2, "1", b"\x01", None, 0, False]
    removed, a = check(impl, items, value)
    assert removed == 6
    assert a == [2, "1", b"\x01", None, 0, False]


@pytest.mark.parametrize("value", [-0.0, 0.0, 0, False, 0j], ids=repr)
def test_signed_zero(impl, value):
    items = [0.0, -0.0, 0, False, 0j, Decimal("-0"), Fraction(0), 1, -1.0]
    removed, a = check(impl, items, value)
    assert removed == 7
    assert a == [1, -1.0]


def test_ints_around_internal_size_limits(impl):
    values = [
        0, 1, -1, 255, 256, 257, 2**30 - 1, 2**30, 2**31, 2**32, 2**60,
        2**62, 2**63 - 1, 2**63, 2**64, -(2**63), -(2**63) - 1, 10**30, -(10**30),
    ]
    items = []
    for v in values:
        # the int, an equal int object made separately, the float, a neighbour
        items += [v, int(str(v)), float(v), v + 1]
    for v in values:
        removed, _ = check(impl, items, int(str(v)))
        assert removed >= 2


def test_floats(impl):
    items = [0.5, 1.5, math.inf, -math.inf, 1e308, 5e-324, 0.1 + 0.2, 0.3, 1, 2**53, 2**53 + 1, 1e16]
    for value in [0.5, math.inf, -math.inf, 0.30000000000000004, 0.3, 1.0, float(2**53), 5e-324, 1e16]:
        removed, _ = check(impl, items, float(repr(value)))
        assert removed >= 1


def test_str_of_every_kind(impl):
    words = ["", "a", "ab", "é", "aé", "€", "a€", "😀", "a😀", "x" * 50, "é" * 50, "😀" * 50, "abc", "abd", "ab\0c"]
    items = []
    for w in words:
        items += [w, "".join(list(w)), w + "!", w.encode("utf-8")]
    for w in words:
        removed, _ = check(impl, items, "".join(list(w)))
        assert removed == 2


def test_bytes(impl):
    items = [b"x", bytes([120]), bytearray(b"x"), b"xy", b"", memoryview(b"x"), "x", 120, b"X"]
    removed, _ = check(impl, items, b"x")
    assert removed >= 3  # b"x", bytes([120]), bytearray(b"x") (and memoryview(b"x"))
    removed, _ = check(impl, items, b"")
    assert removed == 1


def test_none(impl):
    items = [None, 0, False, "", [], (), {}, set(), None, 0.0, "None"]
    removed, a = check(impl, items, None)
    assert removed == 2
    assert None not in a


def test_containers_as_values(impl):
    items = [(1, 2), (1, 2.0), (1, 3), [1, 2], (1, 2, 3), ((1, 2),), {1: 2}, {1: 2.0}, {1, 2}, frozenset({1, 2}), ()]
    assert check(impl, items, (1, 2))[0] == 2
    assert check(impl, items, [1, 2])[0] == 1
    assert check(impl, items, {1: 2})[0] == 2
    assert check(impl, items, {1, 2})[0] == 2
    assert check(impl, items, ())[0] == 1


def test_unhashable_value_and_no_hashing(impl):
    class NoHash:
        def __init__(self, key):
            self.key = key

        def __eq__(self, other):
            return isinstance(other, NoHash) and other.key == self.key

        def __hash__(self):
            raise AssertionError("erase() must not hash anything")

    items = [NoHash(1), NoHash(2), NoHash(1), [1], {"a": 1}]
    assert check(impl, items, NoHash(1))[0] == 2
    assert check(impl, items, {"a": 1})[0] == 1
    assert check(impl, items, [1])[0] == 1


def test_list_containing_itself(impl):
    a = [1]
    a.append(a)
    a.append(2)
    assert impl(a, a) == 1
    assert a == [1, 2]


# ------------------------------------------------------------ custom __eq__


class Left:
    """Equal to everything -- when it is the left operand of ==."""

    def __eq__(self, other):
        return True

    __hash__ = object.__hash__


class Right:
    """Equal to nothing -- when it is the left operand of ==."""

    def __eq__(self, other):
        return False

    __hash__ = object.__hash__


def test_item_is_the_left_operand(impl):
    lefts = [Left(), Left()]
    a = list(lefts)
    assert impl(a, Right()) == 2  # Left() == Right() -> Left.__eq__ -> True
    assert a == []
    rights = [Right(), Right()]
    a = list(rights)
    assert impl(a, Left()) == 0  # Right() == Left() -> Right.__eq__ -> False
    assert same(a, rights)


def test_not_implemented_both_ways_falls_back_to_identity(impl):
    class NotImpl:
        def __eq__(self, other):
            return NotImplemented

        __hash__ = object.__hash__

    v = NotImpl()
    items = [NotImpl(), v, NotImpl(), 1, "a", v, None]
    removed, a = check(impl, items, v)
    assert removed == 2


def test_reflected_method_of_a_subclass_goes_first(impl):
    calls = []

    class Base:
        def __eq__(self, other):
            calls.append("base")
            return False

        __hash__ = object.__hash__

    class Sub(Base):
        def __eq__(self, other):
            calls.append("sub")
            return isinstance(other, Base)

        __hash__ = object.__hash__

    items = [Base(), Base(), 1, "s"]
    a = list(items)
    assert impl(a, Sub()) == 2  # Base() == Sub() tries Sub.__eq__ first
    assert same(a, items[2:])
    assert calls == ["sub", "sub", "sub", "sub"]  # 1 and "s" defer to Sub.__eq__ too


def test_subclasses_of_builtin_types_are_not_shortcut(impl):
    class S(str):
        def __eq__(self, other):
            return False

        __hash__ = str.__hash__

    class Int(int):
        def __eq__(self, other):
            return True

        __hash__ = int.__hash__

    class Float(float):
        def __eq__(self, other):
            return other == "float"

        __hash__ = float.__hash__

    class B(bytes):
        def __eq__(self, other):
            return other is None

        __hash__ = bytes.__hash__

    class D(dict):
        def __eq__(self, other):
            return other is None

        __hash__ = None

    class T(tuple):
        def __eq__(self, other):
            return other == 0

        __hash__ = tuple.__hash__

    # the value's type is a subclass overriding __eq__: it is tried first
    assert check(impl, ["a", "a", "b"], S("a"))[0] == 0
    assert check(impl, [S("a"), "a"], "a")[0] == 1
    assert check(impl, ["a", None, 3, 3.0, (3,)], Int(3))[0] == 5
    assert check(impl, [1.5, "float", 2.5], Float(1.5))[0] == 1
    assert check(impl, [b"x", None, "x", b"y"], B(b"x"))[0] == 1
    # items whose type is a subclass of the value's type family
    assert check(impl, [D(), {}, None, "a", 0, (), []], None)[0] == 2
    assert check(impl, [T((1,)), (1,), 0, 0.0, None], 0)[0] == 3
    assert check(impl, [Int(7), 7, "x", None], "x")[0] == 2


@pytest.mark.parametrize(
    "result, removed",
    [(True, 2), (False, 0), (1, 2), (0, 0), ("yes", 2), ("", 0), ([0], 2), ([], 0), (None, 0), (2.5, 2), (0.0, 0)],
    ids=repr,
)
def test_results_that_are_not_bool_are_truth_tested(impl, result, removed):
    class R:
        def __eq__(self, other):
            return result

        __hash__ = object.__hash__

    items = [R(), "keep", R()]
    a = list(items)
    assert impl(a, "value") == removed
    assert len(a) == 3 - removed


def test_result_is_truth_tested_exactly_once(impl):
    tests = []

    class Truth:
        def __init__(self, flag):
            self.flag = flag

        def __bool__(self):
            tests.append(self.flag)
            return self.flag

    class LenTruth:
        def __init__(self, n):
            self.n = n

        def __len__(self):
            tests.append(self.n)
            return self.n

    class R:
        def __init__(self, result):
            self.result = result

        def __eq__(self, other):
            return self.result

        __hash__ = object.__hash__

    items = [R(Truth(True)), R(Truth(False)), R(LenTruth(0)), R(LenTruth(3)), "keep"]
    a = list(items)
    assert impl(a, "value") == 2
    assert same(a, [items[1], items[2], items[4]])
    assert tests == [True, False, 0, 3]


def test_order_and_number_of_comparisons(impl):
    log = []

    class Item:
        def __init__(self, k):
            self.k = k

        def __eq__(self, other):
            log.append(("item", self.k))
            return NotImplemented

        __hash__ = object.__hash__

    class Value:
        def __eq__(self, other):
            log.append(("value", getattr(other, "k", other)))
            return isinstance(other, Item) and other.k % 2 == 0

        __hash__ = object.__hash__

    v = Value()
    items = [Item(0), Item(1), 7, Item(2), v, Item(3), "s", v]
    a = list(items)
    assert impl(a, v) == 4  # Item(0), Item(2) and v twice (identity: no call)
    assert same(a, [items[1], 7, items[5], "s"])
    assert log == [
        ("item", 0), ("value", 0),
        ("item", 1), ("value", 1),
        ("value", 7),
        ("item", 2), ("value", 2),
        ("item", 3), ("value", 3),
        ("value", "s"),
    ]


def test_each_item_is_compared_once(impl):
    counts = {}

    class Counted:
        def __init__(self, k):
            self.k = k

        def __eq__(self, other):
            counts[self.k] = counts.get(self.k, 0) + 1
            return isinstance(other, int) and self.k % 3 == other

        __hash__ = object.__hash__

    items = [Counted(k) for k in range(300)]
    a = list(items)
    assert impl(a, 1) == 100
    assert counts == {k: 1 for k in range(300)}
    assert [c.k % 3 for c in a] == [0, 2] * 100


# --------------------------------------------------------- in place, order


def test_kept_items_keep_their_order(impl):
    rng = random.Random(7)
    items = [rng.randrange(5) for _ in range(500)] + [Key(k) for k in range(5)]
    rng.shuffle(items)
    for v in [0, 1, 2, 3, 4, 5, Key(1)]:
        check(impl, items, v)


def test_list_is_changed_in_place(impl):
    a = [1, 2, 1, 3]
    alias = a
    holder = {"k": a}
    nested = [a]
    assert impl(a, 1) == 2
    assert alias is a and holder["k"] is a and nested[0] is a
    assert alias == [2, 3] and holder["k"] == [2, 3] and nested == [[2, 3]]


def test_list_stays_usable(impl):
    a = list(range(100)) * 3
    assert impl(a, 50) == 3
    a.append(50)
    a.insert(0, 50)
    a.sort()
    assert a.count(50) == 2 and len(a) == 299
    assert impl(a, 50) == 2
    assert 50 not in a
