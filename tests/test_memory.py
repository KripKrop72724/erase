"""Memory: capacity given back (S6), objects released exactly once, no leaks.

CPython only: these tests rely on reference counting (objects die as soon as
the last reference goes) and on sys.getrefcount / sys.getsizeof.
"""

import gc
import sys
import sysconfig
import weakref
from collections import deque

import pytest

pytestmark = pytest.mark.skipif(
    sys.implementation.name != "cpython",
    reason="needs CPython's reference counting, sys.getrefcount and sys.getsizeof",
)

FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


def is_pure(impl):
    from erase import _pure

    return impl is _pure.erase


class Boom(Exception):
    pass


class Bomb:
    def __eq__(self, other):
        raise Boom

    __hash__ = object.__hash__


class Obj:
    """Weak-referenceable; equal to Obj instances with the same key."""

    def __init__(self, key):
        self.key = key

    def __eq__(self, other):
        return isinstance(other, Obj) and other.key == self.key

    __hash__ = object.__hash__


class Plain:
    """Weak-referenceable, compared by identity only (no Python __eq__)."""


# ------------------------------------------------------------ capacity (S6)


def test_capacity_shrinks_after_removing_most_items(impl):
    if FREE_THREADED and not is_pure(impl):
        pytest.skip("the C extension keeps the capacity on free-threaded builds")
    a = [0] * 100_000 + [1] * 10
    big = sys.getsizeof(a)
    assert impl(a, 0) == 100_000
    assert a == [1] * 10
    assert sys.getsizeof(a) < big // 100
    a.append(2)
    assert a.pop() == 2 and a == [1] * 10


def test_capacity_released_when_everything_is_removed(impl):
    if FREE_THREADED and not is_pure(impl):
        pytest.skip("the C extension keeps the capacity on free-threaded builds")
    a = ["q"] * 50_000
    assert impl(a, "q") == 50_000
    assert a == []
    assert sys.getsizeof(a) <= sys.getsizeof([]) + 8 * 8
    a.extend(range(10))
    assert a == list(range(10))


def test_capacity_kept_after_removing_a_few_items(impl):
    a = list(range(1000))
    assert impl(a, 500) == 1
    assert len(a) == 999 and 500 not in a
    a.append(500)
    assert a[-1] == 500


# ------------------------------------------- objects released exactly once


@pytest.mark.parametrize("cls, make_value", [(Obj, lambda: Obj(1)), (Plain, None)])
def test_removed_objects_are_released_kept_ones_survive(impl, cls, make_value):
    if cls is Obj:
        objs = [Obj(i % 3) for i in range(3000)]
        value = make_value()
    else:
        value = Plain()
        objs = [value if i % 3 == 1 else Plain() for i in range(3000)]
    refs = [weakref.ref(o) for o in objs]
    a = list(objs)
    del objs
    assert impl(a, value) == 1000
    alive = [ref() is not None for ref in refs]
    if cls is Obj:
        assert alive == [i % 3 != 1 for i in range(3000)]
    else:
        assert sum(alive) == 3000  # every Plain is the value object or still in the list
        del value
        assert [ref() is not None for ref in refs] == [i % 3 != 1 for i in range(3000)]
    assert [type(x) for x in a] == [cls] * 2000


def test_del_runs_once_and_sees_the_final_list(impl):
    events = []
    a = []

    class Tracked:
        def __init__(self, key):
            self.key = key

        def __eq__(self, other):
            return isinstance(other, Tracked) and other.key == self.key

        __hash__ = object.__hash__

        def __del__(self):
            events.append((self.key, len(a), [t.key for t in a]))

    for key in [1, 2, 1, 3, 1]:
        a.append(Tracked(key))
    probe = Tracked(1)
    assert impl(a, probe) == 3
    assert [t.key for t in a] == [2, 3]
    assert events == [(1, 2, [2, 3])] * 3
    del probe
    assert len(events) == 4


def test_nothing_is_released_on_error(impl):
    released = []

    class Tracked:
        def __del__(self):
            released.append(1)

    a = [Tracked(), Tracked(), Bomb(), Tracked()]
    value = a[0]
    try:
        impl(a, value)
    except Boom:
        pass
    else:
        pytest.fail("Boom not raised")
    assert released == [] and len(a) == 4


# ---------------------------------------------------------- reference counts


def test_reference_counts_are_restored(impl):
    s = object()
    v = object()
    s_before, v_before = sys.getrefcount(s), sys.getrefcount(v)
    for _ in range(200):
        a = [s, 1, s, "a", v, None] * 10
        assert impl(a, s) == 20
        assert impl(a, v) == 10
        assert impl(a, 1) == 10
        assert impl(a, "zz") == 0
        assert impl(a, None) == 10
        del a
    assert sys.getrefcount(s) == s_before
    assert sys.getrefcount(v) == v_before


def test_reference_counts_with_python_comparisons_in_between(impl):
    # identity matches before and after items whose __eq__ is Python code
    class PyEq:
        def __eq__(self, other):
            return False

        __hash__ = object.__hash__

    s = object()
    before = sys.getrefcount(s)
    for _ in range(100):
        a = [s, s, PyEq(), s, PyEq(), s]
        assert impl(a, s) == 4
        assert len(a) == 2
        a = [PyEq()] + [s] * 40 + [PyEq()]
        assert impl(a, s) == 40
        del a
    assert sys.getrefcount(s) == before


def test_del_may_change_the_list_after_the_removal(impl):
    a = []

    class Doomed:
        def __eq__(self, other):
            return isinstance(other, Doomed)

        __hash__ = object.__hash__

        def __del__(self):
            a.append("appended")

    a.extend([Doomed(), "k", Doomed(), "m"])
    probe = Doomed()
    # the removed objects die only once the list is consistent; their
    # __del__ then appends to it
    assert impl(a, probe) == 2
    assert a == ["k", "m", "appended", "appended"]
    del probe
    assert a == ["k", "m", "appended", "appended", "appended"]


class Swap:
    """Replaces the first item of `lst` when compared."""

    def __init__(self, lst):
        self.lst = lst

    def __eq__(self, other):
        self.lst[0] = "x"
        return False

    __hash__ = object.__hash__


def test_reference_counts_after_errors(impl):
    s = object()
    before = sys.getrefcount(s)
    for _ in range(100):
        a = [s, s, Bomb(), s]
        try:
            impl(a, s)
        except Boom:
            pass
        assert len(a) == 4
        b = []
        b.extend([s, Swap(b), s])
        try:
            impl(b, s)
        except RuntimeError:
            pass
        else:
            pytest.fail("RuntimeError not raised")
        del a, b
    gc.collect()
    assert sys.getrefcount(s) == before


def test_reference_counts_generic_path(impl):
    s = object()
    before = sys.getrefcount(s)
    for _ in range(100):
        d = deque([s, 1, s])
        assert impl(d, s) == 2
        d = deque([s, Bomb(), s])
        try:
            impl(d, 1)
        except Boom:
            pass
        del d
    assert sys.getrefcount(s) == before


def test_value_and_list_are_not_leaked(impl):
    value = Obj(1)
    a = [Obj(1), Obj(2)]
    value_before, list_before = sys.getrefcount(value), sys.getrefcount(a)
    for _ in range(100):
        a.append(Obj(1))
        impl(a, value)
    assert sys.getrefcount(value) == value_before
    assert sys.getrefcount(a) == list_before
