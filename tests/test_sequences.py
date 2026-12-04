"""S5: which objects are accepted, and how each kind of sequence is updated."""

import re
import sys
import warnings
from array import array
from collections import UserList, deque
from collections.abc import MutableSequence, Sequence
from fractions import Fraction

import pytest

MODIFIED = "list modified during erase()"


def same(a, b):
    a, b = list(a), list(b)
    return len(a) == len(b) and all(x is y for x, y in zip(a, b))


def reference(items, value):
    return [x for x in items if not (x is value or x == value)]


class Boom(Exception):
    pass


class Bomb:
    def __eq__(self, other):
        raise Boom

    __hash__ = object.__hash__


# ------------------------------------------------------------ list subclasses


def test_list_subclass_without_overrides_works_on_the_storage(impl):
    calls = []

    class L(list):
        def __iter__(self):
            calls.append("__iter__")
            return super().__iter__()

        def __len__(self):
            calls.append("__len__")
            return super().__len__()

        def __getitem__(self, index):
            calls.append("__getitem__")
            return super().__getitem__(index)

        def copy(self):
            calls.append("copy")
            return super().copy()

    for items, value, expected in [
        ([1, 2, 1, 3, 1], 1, [2, 3]),
        ([1, 2, 3], 2, [1, 3]),
        ([1, 2, 3], 4, [1, 2, 3]),
        (list(range(100)) * 2, 7, [x for x in list(range(100)) * 2 if x != 7]),
        ([5] * 50, 5, []),
    ]:
        a = L(items)
        a.attr = "kept"
        assert impl(a, value) == len(items) - len(expected)
        assert type(a) is L and a.attr == "kept"
        assert list.__eq__(a, expected)
    assert calls == []


def test_list_subclass_overriding_setitem(impl):
    calls = []

    class L(list):
        def __setitem__(self, index, value):
            calls.append(index)
            super().__setitem__(index, value)

    a = L([1, 2, 1, 3, 1])
    assert impl(a, 1) == 3
    assert type(a) is L and list.__eq__(a, [2, 3])
    assert calls == [slice(None, None, None)]
    calls.clear()
    assert impl(a, 9) == 0
    assert calls == []


def test_list_subclass_overriding_delitem_only(impl):
    calls = []

    class L(list):
        def __delitem__(self, index):
            calls.append(index)
            super().__delitem__(index)

    a = L([1, 2, 1, 3, 1])
    assert impl(a, 1) == 3
    assert list.__eq__(a, [2, 3])
    assert calls == [4, 2, 0]


def test_list_subclass_overriding_iteration_and_mutation(impl):
    calls = []

    class L(list):
        def __iter__(self):
            calls.append("__iter__")
            return super().__iter__()

        def __setitem__(self, index, value):
            calls.append("__setitem__")
            super().__setitem__(index, value)

    a = L(["a", "b", "a"])
    assert impl(a, "a") == 2
    assert list.__eq__(a, ["b"])
    assert "__setitem__" in calls and "__iter__" in calls


def test_list_subclass_with_validating_setitem(impl):
    class Ints(list):
        def __setitem__(self, index, value):
            values = value if isinstance(index, slice) else [value]
            if not all(isinstance(v, int) for v in values):
                raise TypeError("ints only")
            super().__setitem__(index, value)

    a = Ints([1, 2, 1, 3])
    assert impl(a, 1) == 2 and list.__eq__(a, [2, 3])


def test_list_subclass_mutation_errors_propagate(impl):
    class ReadOnly(list):
        def __setitem__(self, index, value):
            raise PermissionError("read-only")

        __delitem__ = None

    a = ReadOnly([1, 2, 1])
    with pytest.raises(PermissionError):
        impl(a, 1)
    assert list.__eq__(a, [1, 2, 1])
    assert impl(a, 5) == 0


# ------------------------------------------------------------ UserList


def test_userlist(impl):
    u = UserList([1, 2, 1, 3, 1])
    data = u.data
    assert impl(u, 1) == 3
    assert u.data == [2, 3] and u.data is data
    assert impl(u, 7) == 0 and u.data == [2, 3]
    u = UserList(["q"] * 10)
    assert impl(u, "q") == 10 and u.data == []


def test_userlist_subclass_methods_are_used(impl):
    calls = []

    class U(UserList):
        def __setitem__(self, index, value):
            calls.append(index)
            super().__setitem__(index, value)

    u = U(["a", "b", "a"])
    assert impl(u, "a") == 2
    assert u.data == ["b"] and calls == [slice(None, None, None)]


# ------------------------------------------------------------ deque


def test_deque(impl):
    d = deque([1, 2, 1, 3, 1])
    assert impl(d, 1) == 3 and d == deque([2, 3])
    assert impl(d, 5) == 0 and d == deque([2, 3])
    d = deque(range(1000))
    assert impl(d, 500) == 1 and len(d) == 999 and 500 not in d


def test_deque_maxlen_is_kept(impl):
    d = deque([1, 2, 1], maxlen=3)
    assert impl(d, 1) == 2
    assert d == deque([2]) and d.maxlen == 3
    d.extend([4, 5, 6])
    assert list(d) == [4, 5, 6]


def test_deque_subclass_methods_are_used(impl):
    calls = []

    class D(deque):
        def clear(self):
            calls.append("clear")
            super().clear()

        def extend(self, items):
            calls.append("extend")
            super().extend(items)

    d = D(["a", "b", "a", "c"])
    assert impl(d, "a") == 2
    assert list(d) == ["b", "c"] and calls == ["clear", "extend"]


def test_deque_keeps_objects_by_identity(impl):
    class K:
        def __init__(self, k):
            self.k = k

        def __eq__(self, other):
            return isinstance(other, K) and other.k == self.k

        __hash__ = object.__hash__

    items = [K(1), K(2), K(1), K(3)]
    d = deque(items)
    assert impl(d, K(1)) == 2
    assert same(d, [items[1], items[3]])


# ------------------------------------------------------------ array.array

INT_CODES = ["b", "B", "h", "H", "i", "I", "l", "L", "q", "Q"]


@pytest.mark.parametrize("typecode", INT_CODES + ["f", "d"])
def test_array(impl, typecode):
    values = [0, 1, 2, 1, 3, 1, 100]
    for value in (1, 1.0, True, Fraction(1), 7, 0, "1", None):
        a = array(typecode, values)
        expected = array(typecode, reference(a.tolist(), value))
        assert impl(a, value) == len(values) - len(expected)
        assert a == expected and a.typecode == typecode


def test_array_of_floats(impl):
    nan = float("nan")
    values = [0.5, -0.0, 0.0, nan, float("inf"), 0.5, 1e300]
    for value in (0.5, 0.0, -0.0, float("inf"), nan, 2.0):
        a = array("d", values)
        expected = reference(a.tolist(), value)
        assert impl(a, value) == len(values) - len(expected)
        assert array("d", expected).tobytes() == a.tobytes()


def test_array_of_characters(impl):
    try:
        a = array("w", "abcab")
        code = "w"
    except (ValueError, TypeError):  # "w" is new in Python 3.13; "u" is deprecated there
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            a = array("u", "abcab")
        code = "u"
    assert impl(a, "a") == 2
    assert a.tolist() == ["b", "c", "b"] and a.typecode == code
    assert impl(a, "é") == 0


def test_array_large(impl):
    a = array("i", [i % 10 for i in range(20000)])
    assert impl(a, 3) == 2000
    assert len(a) == 18000 and 3 not in a


def test_array_subclass(impl):
    calls = []

    class A(array):
        def __setitem__(self, index, value):
            calls.append(index)
            super().__setitem__(index, value)

    a = A("i", [1, 2, 1, 3])
    assert impl(a, 1) == 2
    assert a.tolist() == [2, 3] and calls == [slice(None, None, None)]


# ------------------------------------------------------------ bytearray


def test_bytearray(impl):
    b = bytearray(b"abcabca")
    assert impl(b, ord("a")) == 3 and b == bytearray(b"bcbc")
    b = bytearray(b"\x00\x01\x00\xff")
    assert impl(b, 0) == 2 and b == bytearray(b"\x01\xff")
    cases = [(True, 1), (1.0, 1), (Fraction(1), 1), (256, 0), (-1, 0), (b"\x01", 0), ("\x01", 0), (None, 0)]
    for value, removed in cases:
        b = bytearray(b"\x01\x02\x03")
        assert impl(b, value) == removed
        assert len(b) == 3 - removed


def test_bytearray_large(impl):
    b = bytearray(range(256)) * 100
    assert impl(b, 7) == 100
    assert len(b) == 25500 and 7 not in b
    assert impl(b, 7.0) == 0


def test_bytearray_subclass(impl):
    calls = []

    class B(bytearray):
        def __setitem__(self, index, value):
            calls.append(index)
            super().__setitem__(index, value)

    b = B(b"xyx")
    assert impl(b, ord("x")) == 2
    assert bytes(b) == b"y" and calls == [slice(None, None, None)]


# ------------------------------------------------- other MutableSequences


class Seq(MutableSequence):
    """A minimal MutableSequence that records its mutations."""

    def __init__(self, items):
        self.items = list(items)
        self.log = []

    def __getitem__(self, index):
        return self.items[index]

    def __setitem__(self, index, value):
        self.log.append(("set", index))
        self.items[index] = value

    def __delitem__(self, index):
        self.log.append(("del", index))
        del self.items[index]

    def __len__(self):
        return len(self.items)

    def insert(self, index, value):
        self.log.append(("insert", index))
        self.items.insert(index, value)


def test_custom_mutable_sequence(impl):
    s = Seq([1, 2, 1, 3, 1])
    assert impl(s, 1) == 3
    assert s.items == [2, 3]
    assert s.log == [("del", 4), ("del", 2), ("del", 0)]
    assert impl(s, 9) == 0 and s.log == [("del", 4), ("del", 2), ("del", 0)]


def test_registered_mutable_sequence(impl):
    class Registered:
        def __init__(self, items):
            self.items = list(items)

        def __iter__(self):
            return iter(self.items)

        def __len__(self):
            return len(self.items)

        def __getitem__(self, index):
            return self.items[index]

        def __delitem__(self, index):
            del self.items[index]

    MutableSequence.register(Registered)
    r = Registered("abcab")
    assert impl(r, "b") == 2 and r.items == ["a", "c", "a"]


# ------------------------------------------------------------ rejected


class ReadOnlySeq(Sequence):
    def __getitem__(self, index):
        return [1, 2][index]

    def __len__(self):
        return 2


class DuckList:
    """Has the methods of a mutable sequence but is not registered as one."""

    def __init__(self):
        self.items = [1, 2, 1]

    def __getitem__(self, index):
        return self.items[index]

    def __setitem__(self, index, value):
        self.items[index] = value

    def __delitem__(self, index):
        del self.items[index]

    def __len__(self):
        return len(self.items)


REJECTED = [
    (1, 2), "abc", b"abc", range(5), {1: 2}, {1, 2}, frozenset({1}), None, 0, 2.5, 3j,
    memoryview(bytearray(b"ab")), iter([1, 2]), (x for x in [1]), {1: 2}.keys(), {1: 2}.values(),
    ReadOnlySeq(), DuckList(), object(), list, type,
]


@pytest.mark.parametrize("obj", REJECTED, ids=lambda o: type(o).__name__)
def test_not_a_mutable_sequence(impl, obj):
    message = f"erase() argument 1 must be a mutable sequence, not {type(obj).__name__}"
    with pytest.raises(TypeError, match="^" + re.escape(message) + "$"):
        impl(obj, 1)


# ---------------------------------------- S3 and S4 for other sequences


def _makers():
    class SetItemList(list):
        def __setitem__(self, index, value):
            super().__setitem__(index, value)

    return [
        ("deque", deque),
        ("UserList", UserList),
        ("Seq", Seq),
        ("list subclass", SetItemList),
    ]


@pytest.mark.parametrize("name, make", _makers())
def test_exception_leaves_sequence_unchanged(impl, name, make):
    items = [1, 2, Bomb(), 1]
    s = make(items)
    with pytest.raises(Boom):
        impl(s, 1)
    assert same(s, items)


@pytest.mark.parametrize("name, make", _makers())
def test_modification_during_comparisons(impl, name, make):
    s = make(["a", "b", "a", "c"])

    class Appending:
        def __eq__(self, other):
            if other == "b":
                s.append("x")
            return other == "a"

        __hash__ = object.__hash__

    with pytest.raises(RuntimeError, match="^" + re.escape(MODIFIED) + "$"):
        impl(s, Appending())
    assert list(s) == ["a", "b", "a", "c", "x"]


@pytest.mark.parametrize("name, make", _makers())
def test_matched_item_replaced_during_comparisons(impl, name, make):
    s = make(["a", "b", "a", "c"])

    class Replacing:
        def __eq__(self, other):
            if other == "b":
                s[0] = "z"
            return other == "a"

        __hash__ = object.__hash__

    with pytest.raises(RuntimeError, match="^" + re.escape(MODIFIED) + "$"):
        impl(s, Replacing())
    assert list(s) == ["z", "b", "a", "c"]


@pytest.mark.parametrize("name, make", _makers())
def test_kept_item_replaced_during_comparisons(impl, name, make):
    s = make(["a", "b", "a", "c"])

    class Replacing:
        def __eq__(self, other):
            if other == "b":
                s[3] = "z"
            return other == "a"

        __hash__ = object.__hash__

    assert impl(s, Replacing()) == 2
    assert list(s) == ["b", "z"]


class Changing:
    """Runs action(seq) when compared with the byte b"b"; equal to the byte b"a"."""

    def __init__(self, seq, action):
        self.seq = seq
        self.action = action

    def __eq__(self, other):
        if other == ord("b"):
            self.action(self.seq)
        return other == ord("a")

    __hash__ = object.__hash__


@pytest.mark.parametrize("kind", ["bytearray", "array"])
@pytest.mark.parametrize(
    "action, raises, expected",
    [
        (lambda s: s.__setitem__(0, ord("z")), True, b"zbac"),  # a matched slot
        (lambda s: s.append(ord("x")), True, b"abacx"),  # the length
        (lambda s: s.__setitem__(3, ord("z")), False, b"bz"),  # a kept slot
        (lambda s: s.__setitem__(2, ord("a")), False, b"bc"),  # same value
    ],
    ids=["matched slot", "length", "kept slot", "same value"],
)
def test_buffer_modified_during_comparisons(impl, kind, action, raises, expected):
    s = bytearray(b"abac") if kind == "bytearray" else array("b", b"abac")
    if raises:
        with pytest.raises(RuntimeError, match="^" + re.escape(MODIFIED) + "$"):
            impl(s, Changing(s, action))
    else:
        assert impl(s, Changing(s, action)) == 2
    assert bytes(s) == expected


def test_buffer_exception_leaves_it_unchanged(impl):
    for s in (bytearray(b"aXa"), array("d", [1.0, 2.0, 1.0])):
        before = bytes(s)

        class Picky:
            def __eq__(self, other):
                if other in (ord("X"), 2.0):
                    raise Boom
                return False

            __hash__ = object.__hash__

        with pytest.raises(Boom):
            impl(s, Picky())
        assert bytes(s) == before


@pytest.mark.skipif(sys.implementation.name != "cpython", reason="buffer export rules are CPython's")
def test_buffer_is_not_locked_during_comparisons(impl):
    # The comparisons may resize the array (no buffer export is held while they run).
    s = bytearray(b"ab")

    class Grow:
        def __eq__(self, other):
            s.extend(b"c")
            return False

        __hash__ = object.__hash__

    with pytest.raises(RuntimeError, match="^" + re.escape(MODIFIED) + "$"):
        impl(s, Grow())
    assert bytes(s) == b"abcc"
