"""Pure-Python implementation of :func:`erase.erase`.

This module is what ``import erase`` uses when the C extension
``erase._erase`` is not available (PyPy, GraalPy, a source install without a
C compiler) or when the environment variable ``ERASE_PURE=1`` is set.  It
follows the same rules as the C implementation:

* An item ``x`` is removed when ``x is value or x == value`` -- identity
  first, then ``x == value`` with the item on the left, the result
  truth-tested once.  This is the test ``list.remove()``, ``list.count()``
  and ``in`` use.  Every item is compared exactly once, in index order.
* The number of removed items is returned; the sequence is changed in place
  and the items that stay keep their order.
* If a comparison (or the truth test of its result) raises, the exception
  propagates and the sequence is left unchanged.
* The comparisons may run Python code (``__eq__``, ``__bool__``) that
  changes the sequence.  A list is scanned as it is at each step, up to its
  original length.  If its length changed, or a slot about to be cleared no
  longer holds the very object that compared equal there,
  ``RuntimeError("list modified during erase()")`` is raised and nothing is
  removed.  Other changes (an item replaced in a position that is kept) are
  preserved.  An item is never removed unless it compared equal.

It also provides :func:`_erase_generic`, the path for every mutable sequence
that is not a plain list.  The C extension calls it for those arguments too,
so both implementations handle them identically.

Exact lists, and list subclasses that do not override ``__setitem__`` or
``__delitem__``, are handled through ``list``'s own methods, so overriding
``__iter__``, ``__len__``, ``__getitem__`` or ``copy`` in such a subclass has
no effect -- just as in the C implementation, which works on the list storage.

Thread safety: this implementation is exact for modifications made by the
comparisons themselves.  Modifications made concurrently by other threads are
detected on a best-effort basis only: pure Python code cannot inspect and
rewrite a list in one atomic step.
"""

from __future__ import annotations

from itertools import compress as _compress
from itertools import islice as _islice
from operator import is_ as _is

TYPE_CHECKING = False
if TYPE_CHECKING:  # pragma: no cover - imports for type checkers only
    from collections.abc import MutableSequence
    from typing import Any

__all__ = ["erase"]

_MODIFIED = "list modified during erase()"

# list's own methods: the fast path reads and writes the list storage with
# them, so that subclasses overriding __iter__, __len__, ... are not consulted.
_list_len = list.__len__
_list_iter = list.__iter__
_list_copy = list.copy
_list_getitem = list.__getitem__
_LIST_SETITEM = list.__dict__["__setitem__"]
_LIST_DELITEM = list.__dict__["__delitem__"]
_MISSING = object()

# Swaps the bytes 0 and 1: turns a "keep" mask into a "remove" mask.
_FLIP = bytes.maketrans(b"\x00\x01", b"\x01\x00")

# Few matches (at most _FEW, or at most one per _SPARSE items): rebuild the
# list from slices, at a cost per match; otherwise with itertools.compress, at
# a (smaller) cost per item.
_FEW = 8
_SPARSE = 32


def _list_overrides(cls: type) -> tuple[bool, bool]:
    """Return (overrides __setitem__, overrides __delitem__) for a list subclass.

    The first definition along the MRO before ``list`` counts; one that is
    ``list``'s own method is not an override.  A class that is not really a
    list subclass (``isinstance`` fooled by ``__class__``) counts as
    overriding both.  A list subclass overriding neither takes the fast path,
    like an exact list.  This is the rule the C implementation applies to
    the type's ``mp_ass_subscript`` slot, which ``__setitem__`` and
    ``__delitem__`` share.
    """
    setitem = delitem = _MISSING
    for klass in cls.__mro__:
        if klass is list:
            break
        attrs = klass.__dict__
        if setitem is _MISSING:
            setitem = attrs.get("__setitem__", _MISSING)
        if delitem is _MISSING:
            delitem = attrs.get("__delitem__", _MISSING)
    else:
        return True, True
    return (
        setitem is not _MISSING and setitem is not _LIST_SETITEM,
        delitem is not _MISSING and delitem is not _LIST_DELITEM,
    )


def erase(seq: MutableSequence[Any], value: object, /) -> int:
    """Remove every occurrence of *value* from *seq*, in place; return how many were removed.

    An item ``x`` is removed when ``x is value or x == value`` -- the test
    ``list.remove()``, ``list.count()`` and ``in`` use, with the item on the
    left.  Each item is compared exactly once, in order, and the items that
    stay keep their order.  If *value* does not occur, nothing happens and 0
    is returned; no exception is raised for a missing value.

        >>> a = ['x', 'y', 'z', 'x', 'x']
        >>> erase(a, 'x')
        3
        >>> a
        ['y', 'z']

    *seq* is normally a list, but any mutable sequence works: list
    subclasses, ``collections.UserList``, ``collections.deque``,
    ``array.array``, ``bytearray`` and every other
    ``collections.abc.MutableSequence``.  Anything else (tuple, str, bytes,
    range, dict, set, None, ...) raises TypeError.

    If a comparison raises, the exception propagates and *seq* is left
    unchanged.  If the comparisons change *seq* (an ``__eq__`` method, for
    example) so that its length differs, or a slot about to be cleared no
    longer holds the object that compared equal there, RuntimeError is
    raised and nothing is removed; an item replaced in a position that is
    kept stays.  After removing most of the items of a large list, the
    memory they occupied is given back.
    """
    if not (
        isinstance(seq, list)
        and (type(seq) is list or not any(_list_overrides(type(seq))))
    ):
        return _erase_generic(seq, value)

    n = _list_len(seq)
    if not n:
        return 0
    # One pass over the live list (bounded by its original length), as the C
    # implementation does: keep[i] is True for an item that stays; the objects
    # that compared equal are collected in `found`, in order.
    found: list[object] = []
    note = found.append
    keep = [
        x is not value and not x == value or note(x) is not None
        for x in _islice(_list_iter(seq), n)
    ]
    if len(keep) != n or _list_len(seq) != n:
        raise RuntimeError(_MODIFIED)
    k = len(found)
    if not k:
        return 0

    mask = bytes(keep)  # 1 = keep, 0 = remove
    first = mask.find(0)
    if k == 1:
        try:
            unchanged = _list_getitem(seq, first) is found[0]
        except IndexError:
            unchanged = False
        if not unchanged:
            raise RuntimeError(_MODIFIED)
        del seq[first : first + 1]
        return 1

    # Every slot to be cleared must still hold the very object that compared
    # equal there; the other slots are taken as they are now.
    cur = _list_copy(seq)
    if len(cur) != n:
        raise RuntimeError(_MODIFIED)
    if k <= _FEW or k * _SPARSE <= n:
        tail: list[object] = []
        prev = pos = first
        for obj in found:
            if cur[pos] is not obj:
                raise RuntimeError(_MODIFIED)
            tail += cur[prev:pos]
            prev = pos + 1
            pos = mask.find(0, prev)
        tail += cur[prev:]
    else:
        if not all(map(_is, _compress(cur, mask.translate(_FLIP)), found)):
            raise RuntimeError(_MODIFIED)
        tail = list(_compress(_islice(cur, first, None), mask[first:]))
    # One slice assignment: the list is never seen half-updated, the removed
    # objects are released only once it is consistent (and only after this
    # function returns, since `found` still refers to them), and a list that
    # fell well below its capacity is shrunk.
    seq[first:] = tail
    return k


# ---------------------------------------------------------------------------
# Generic mutable sequences

# (array.array, collections.deque, collections.UserList,
#  collections.abc.MutableSequence), imported on first use so that
# ``import erase`` stays cheap.
_generic_types: tuple[type, type, type, type] | None = None

_SLICE, _DELETE, _DEQUE = range(3)


def _load_generic_types() -> tuple[type, type, type, type]:
    global _generic_types
    from array import array
    from collections import UserList, deque
    from collections.abc import MutableSequence

    _generic_types = (array, deque, UserList, MutableSequence)
    return _generic_types


def _erase_generic(seq: Any, value: object, /) -> int:
    """Erase *value* from a mutable sequence that is not a plain list.

    Called by :func:`erase` -- in both implementations -- for every argument
    that is not an exact list or a list subclass inheriting list's item
    assignment and deletion.  It goes through the object's own methods:

    * a list subclass overriding ``__setitem__``, and ``collections.UserList``:
      one slice assignment ``seq[:] = kept``;
    * a list subclass overriding only ``__delitem__``, and any other
      ``collections.abc.MutableSequence``: ``del seq[i]`` for each matched
      index, from the last to the first;
    * ``collections.deque``: ``seq.clear()`` then ``seq.extend(kept)``;
    * ``array.array`` and ``bytearray``: a slice assignment of an object of
      the same kind.

    The items are snapshotted with ``list(seq)`` (for array.array and
    bytearray: from the buffer) and compared like :func:`erase` does.  Before
    anything is written back, the length must be unchanged and every matched
    index must still hold the object that compared equal (for array.array and
    bytearray: the same stored value); otherwise RuntimeError is raised and
    *seq* is left unchanged.  Positions that are kept take their current
    contents.  Anything that is not a mutable sequence raises TypeError.
    """
    array_type, deque_type, userlist_type, mutable_sequence = (
        _generic_types or _load_generic_types()
    )
    if isinstance(seq, list):
        overrides_setitem, overrides_delitem = _list_overrides(type(seq))
        mode = _DELETE if overrides_delitem and not overrides_setitem else _SLICE
    elif isinstance(seq, (bytearray, array_type)):
        return _erase_buffer(seq, value, array_type)
    elif isinstance(seq, deque_type):
        mode = _DEQUE
    elif isinstance(seq, userlist_type):
        mode = _SLICE
    elif isinstance(seq, mutable_sequence):
        mode = _DELETE
    else:
        raise TypeError(
            "erase() argument 1 must be a mutable sequence, not "
            + type(seq).__name__
        )

    items = list(seq)
    n = len(items)
    keep = [x is not value and not x == value for x in items]
    if len(seq) != n:
        raise RuntimeError(_MODIFIED)
    mask = bytes(keep)  # 1 = keep, 0 = remove
    pos = mask.find(0)
    if pos < 0:
        return 0
    k = mask.count(0)

    if mode == _DELETE:
        matched = []
        while pos >= 0:
            if seq[pos] is not items[pos]:
                raise RuntimeError(_MODIFIED)
            matched.append(pos)
            pos = mask.find(0, pos + 1)
        for pos in reversed(matched):
            del seq[pos]
        return k

    cur = list(seq)
    if len(cur) != n:
        raise RuntimeError(_MODIFIED)
    drop = mask.translate(_FLIP)
    if not all(map(_is, _compress(cur, drop), _compress(items, drop))):
        raise RuntimeError(_MODIFIED)
    kept = list(_compress(cur, mask))
    if mode == _DEQUE:
        seq.clear()
        seq.extend(kept)
    else:
        seq[:] = kept
    return k


def _erase_buffer(seq: Any, value: object, array_type: type) -> int:
    """_erase_generic() for bytearray and array.array.

    Their items are stored as raw values and boxed anew on each access, so
    "the slot still holds the same object" means "the same stored bytes".
    """
    if type(seq) is bytearray and type(value) is int:
        # Byte == int: no Python code can run, so a C-speed shortcut is exact.
        if not 0 <= value <= 255:
            return 0
        k = seq.count(value)
        if k:
            seq[:] = seq.translate(None, bytes((value,)))
        return k

    is_bytearray = isinstance(seq, bytearray)
    with memoryview(seq) as view:
        before = view.tobytes()
        size = view.itemsize
    if is_bytearray:
        items = list(before)
    else:
        snapshot = array_type(seq.typecode)
        snapshot.frombytes(before)
        items = snapshot.tolist()
    n = len(items)
    keep = [x is not value and not x == value for x in items]
    if len(seq) != n:
        raise RuntimeError(_MODIFIED)
    mask = bytes(keep)  # 1 = keep, 0 = remove
    pos = mask.find(0)
    if pos < 0:
        return 0
    k = mask.count(0)

    with memoryview(seq) as view:
        after = view.tobytes()
    if len(after) != len(before):
        raise RuntimeError(_MODIFIED)
    parts = []
    prev = 0
    while pos >= 0:
        lo = pos * size
        hi = lo + size
        if after[lo:hi] != before[lo:hi]:
            raise RuntimeError(_MODIFIED)
        parts.append(after[prev * size : lo])
        prev = pos + 1
        pos = mask.find(0, prev)
    parts.append(after[prev * size :])
    data = b"".join(parts)
    if is_bytearray:
        seq[:] = data
    else:
        new = array_type(seq.typecode)
        new.frombytes(data)
        seq[:] = new
    return k
