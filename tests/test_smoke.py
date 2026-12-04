import os
from array import array
from collections import UserList, deque

import pytest

import erase as E
from erase import erase


def test_readme_example():
    a = ['x', 'y', 'z', 'x', 'x']
    assert erase(a, 'x') == 3 and a == ['y', 'z']


def test_c_required_when_asked():
    if os.environ.get("ERASE_REQUIRE_C") == "1" and os.environ.get("ERASE_PURE") != "1":
        assert E.HAS_C_EXTENSION


def test_identity_and_equality():
    nan = float('nan')
    a = [nan, 1.0, nan, float('nan')]
    expected = a.count(nan)  # 2 on CPython; 3 on PyPy, where floats compare 'is' by value
    assert erase(a, nan) == expected and len(a) == 4 - expected
    b = [1, 1.0, True, 2, '1']
    assert erase(b, 1) == 3 and b == [2, '1']


def test_other_sequences():
    d = deque([1, 2, 1, 3])
    assert erase(d, 1) == 2 and list(d) == [2, 3]
    u = UserList([1, 2, 1])
    assert erase(u, 1) == 2 and list(u) == [2]
    ar = array('i', [1, 2, 1])
    assert erase(ar, 1) == 2 and list(ar) == [2]
    by = bytearray(b'abca')
    assert erase(by, ord('a')) == 2 and by == bytearray(b'bc')
    with pytest.raises(TypeError):
        erase((1, 2), 1)


def test_guard_never_removes_the_wrong_item():
    class Swap:
        def __eq__(self, other):
            a[0] = 'z'
            return False
    a = [1, Swap(), 1]
    with pytest.raises(RuntimeError):
        erase(a, 1)
    assert a[0] == 'z' and len(a) == 3
