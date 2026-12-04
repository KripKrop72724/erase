# erase

[![PyPI version](https://img.shields.io/pypi/v/erase)](https://pypi.org/project/erase/)

Remove every occurrence of a value from a list in place, in linear time, and get back how many were removed.

## Install

```
pip install erase
```

Requires Python 3.9 or newer. Binary wheels cover CPython 3.9 to 3.15, plus free-threaded 3.14t and 3.15t, on Linux, macOS and Windows. Everywhere else (PyPy, GraalPy, other platforms) pip installs the pure-Python wheel, which gives the same results.

## Usage

```pycon
>>> from erase import erase
>>> a = ['x', 'y', 'z', 'x', 'x']
>>> erase(a, 'x')
3
>>> a
['y', 'z']
>>> erase(a, 'w')            # nothing to remove: returns 0, no ValueError
0
```

`erase(seq, value, /)` removes every item equal to `value` from `seq`, in place, and returns how many items it removed. `seq` stays the same object, so every reference to it sees the change. Items and values can be of any type:

```pycon
>>> row = ['id', None, 'name', None]
>>> erase(row, None)
2
>>> row
['id', 'name']
>>> nums = [1, 1.0, 2, True, 3]
>>> erase(nums, 1)           # 1 == 1.0 == True, so all three go, as with list.remove
3
>>> nums
[2, 3]
>>> import math
>>> data = [0.5, math.nan, 1.5, math.nan]
>>> erase(data, math.nan)    # the very object passed is removed, as with list.remove
2
>>> data
[0.5, 1.5]
```

## Why not a one-liner?

| Idiom | Pitfall |
|---|---|
| `a = [x for x in a if x != v]` | Builds a new list and rebinds the name `a`. Every other reference to the list (the caller's variable, an attribute) still sees the old contents. |
| `a[:] = [x for x in a if x != v]` | In place, but first builds a temporary list of all kept items. Unlike `list.remove`, it does not check identity first, so if `v` is a NaN object, the items that are that very object are kept. |
| `list(filter((2).__ne__, a))`, the first suggestion in the [accepted Stack Overflow answer](https://stackoverflow.com/a/1157160) | Builds a new list, and mishandles equal values of other numeric types: removing `1` keeps `1.0`, because `(1).__ne__(1.0)` returns `NotImplemented`, which counts as true. On Python 3.14+ it raises `TypeError` at the first item that is not an `int`. |
| `while v in a: a.remove(v)` | Correct, but every removal searches again from the start and shifts the rest of the list: O(n·k) for k matches. At 32,000 items with 10% matches it is about 1,000 times slower than a comprehension. |
| `a.remove(x)` inside `for x in a:` | Changes the list while iterating over it, so the item after each removed one is skipped: `[1, 1, 2]` becomes `[1, 2]`. |
| `a[:] = [x for x in a if not (x is v or x == v)]` | Same result as `erase` (same test), but builds a temporary list and is usually slower than the `!=` version (see Performance). |

## Semantics

- **Same test as `list.remove`.** An item `x` is removed when `x is value or x == value`, with the item on the left of `==` and the result's truth value used. `list.remove`, `list.count` and `in` use the same test. Each item is compared exactly once, in index order. If the comparisons have no side effects, `erase(a, v)` returns what `a.count(v)` returned before the call and leaves `a` as `while v in a: a.remove(v)` would.
- **In place.** The sequence is changed, not replaced. Kept items keep their order.
- **All or nothing.** If a comparison raises, or testing its result for truth raises, the exception propagates and the sequence is left unchanged.
- **Safe if the sequence changes during the comparisons.** Code that runs while `erase` compares (an `__eq__` method, a `__del__` it triggers, another thread) may change the sequence. If its length changed, or a slot about to be removed no longer holds the object that compared equal, `erase` raises `RuntimeError("list modified during erase()")` and changes nothing. Changes that pass this check, such as an item replaced at a kept position, are preserved. `erase` never removes an item that did not compare equal (for threads, see the FAQ).
- **Memory is given back.** When most items of a list are removed, its spare capacity is released, as `del` and `list.pop()` release it (on free-threaded builds, at the list's next resize).

## Performance

Apple M2, CPython 3.13. Measured with [`benchmarks/bench.py`](https://github.com/KripKrop72724/erase/blob/main/benchmarks/bench.py): minimum of 15 interleaved runs, each on a fresh copy of the list.

| Scenario | `erase` | `!=` comprehension | identity-aware comprehension |
|---|--:|--:|--:|
| 1,000,000 str, 0.1% match | 2.20 ms | 17.9 ms (8.2x) | 24.8 ms (11.3x) |
| 1,000,000 str, 10% match | 2.93 ms | 19.2 ms (6.5x) | 26.4 ms (9.0x) |
| 1,000,000 small int, 10% match | 1.38 ms | 14.9 ms (10.8x) | 22.3 ms (16.1x) |
| 1,000,000 str and int, 10% None | 1.88 ms | 32.2 ms (17.2x) | 36.4 ms (19.4x) |
| 100,000 objects with a Python `__eq__`, 10% match | 4.38 ms | 7.78 ms (1.8x) | 5.76 ms (1.3x) |
| 10-item list, 2 matches | 43.1 ns | 218 ns (5.1x) | 310 ns (7.2x) |

`!=` comprehension: `a[:] = [x for x in a if x != v]`. Identity-aware comprehension: `a[:] = [x for x in a if not (x is v or x == v)]`, the same test as `erase`. In parentheses: that time divided by the time of `erase`.

**Memory.** The C extension builds no temporary list. On the 1,000,000 strings its peak extra memory is 0.13 MB with 0.1% matches and 0.93 MB with 10% (one bit per item plus one pointer per removed item), against 16.4 MB and 15.5 MB for the `!=` comprehension (the temporary list of kept items, plus a buffer for the old items that the slice assignment allocates).

**Where it gains little.** For objects whose `__eq__` is written in Python, almost all of the time goes into running `__eq__`, which `erase` has to call just like a comprehension does, so it is only a little faster than the identity-aware comprehension, which also uses `==`. The `!=` comprehension is slower than that one because, for a class that defines only `__eq__`, `!=` goes through the inherited `__ne__`, which calls `__eq__` and inverts the result.

The pure-Python implementation has the same semantics but is not faster than a comprehension.

## Supported types

- **`list`**, and subclasses of `list` that do not override `__setitem__` or `__delitem__`: the fast path, which with the C extension works directly on the list's storage.
- **Other mutable sequences**: list subclasses that override those methods, `collections.UserList`, `collections.deque`, `array.array`, `bytearray`, and any other `collections.abc.MutableSequence`. They take a generic path that changes the object only through its own methods, with the same test and the same checks.
- **Anything else** (`tuple`, `str`, `bytes`, `range`, `dict`, `set`, `None`, ...) raises `TypeError`.

```pycon
>>> from collections import deque
>>> d = deque([1, 2, 1, 3])
>>> erase(d, 1)
2
>>> d
deque([2, 3])
>>> buf = bytearray(b'a,b,,c')
>>> erase(buf, ord(','))
3
>>> buf
bytearray(b'abc')
>>> erase((1, 2, 1), 1)
Traceback (most recent call last):
  ...
TypeError: erase() argument 1 must be a mutable sequence, not tuple
```

## Implementation notes

- **C extension.** For lists, `erase._erase` makes one O(n) pass that compares every item once and marks the matches in a bitmap, then compacts the list in place: kept items slide down with plain pointer moves, the length is set, and only then are the removed items released, so any `__del__` they trigger sees a consistent list.
- **Fast comparisons.** Values of the exact types `str`, `int`, `float` and `bytes` are compared in C without calling `__eq__`, and built-in types that can never be equal, such as `None` and `str`, are not compared at all. Everything else goes through the normal `==`.
- **Pure-Python fallback.** `erase._pure` implements the same semantics. It is used on PyPy, GraalPy and wherever no binary wheel fits, and when the extension cannot be compiled from the source distribution.
- **Which one is active.** `erase.HAS_C_EXTENSION` is `True` when the C extension is in use. Set the environment variable `ERASE_PURE=1` before importing `erase` to use the pure-Python implementation anyway, for example to compare the two. `erase.__version__` gives the version.
- **Free-threaded CPython.** Wheels for 3.14t and 3.15t. The extension does not need the GIL; it locks the list with a per-object critical section, as list methods do. On free-threaded builds a list's spare capacity is released at its next resize instead of during `erase`.

## FAQ

**Why isn't this a list method?**
Built-in types cannot be extended from Python: `list.erase = ...` raises `TypeError`. CPython core developers declined `list.remove_all()`, `list.removeall()` and a count argument for `list.remove()` several times between 2013 and 2026, and said that such a single-pass variant belongs in an extension. This is that extension.

**Is it thread-safe?**
With the C extension, on a list, yes: the comparisons, the check and the compaction run under the GIL, or under the list's lock on free-threaded builds. Another thread can only change the list while a comparison runs Python code, such as an `__eq__` written in Python, and such changes are handled as described under Semantics: `erase` never corrupts the list or removes an item that did not compare equal, and raises `RuntimeError` rather than guess. The pure-Python implementation and the generic path for other sequences make the same check, but another thread can still change the sequence between the check and the write-back, so protect a sequence shared between threads with a lock, as for any read-modify-write.

**Why did `erase(a, 1)` also remove `1.0` and `True`?**
Because they are equal to `1`: `1 == 1.0 == True`. `erase` uses the same test as `list.remove`, `list.count` and `in`. To remove only ints, use a comprehension with a type check.

**Can it remove every NaN?**
No. NaN is not equal to anything, itself included, so `erase` removes only the very NaN object you pass, as `list.remove` does; `float('nan')` makes a new object each time. To drop every NaN, use `a[:] = [x for x in a if x == x]`.

## License

MIT. See [LICENSE](https://github.com/KripKrop72724/erase/blob/main/LICENSE).
