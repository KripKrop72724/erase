"""Pure-Python implementation (stand-in for the CI dry run)."""

_MODIFIED = "list modified during erase()"


def erase(seq, value, /):
    """Remove every occurrence of value from seq in place; return how many were removed."""
    tp = type(seq)
    if tp is list or (isinstance(seq, list) and tp.__setitem__ is list.__setitem__
                      and tp.__delitem__ is list.__delitem__):
        return _erase_list(seq, value)
    return _erase_generic(seq, value)


def _erase_list(seq, value):
    items = list.copy(seq)
    n = len(items)
    matched = [i for i, x in enumerate(items) if x is value or x == value]
    if list.__len__(seq) != n:
        raise RuntimeError(_MODIFIED)
    if not matched:
        return 0
    for i in matched:
        if list.__getitem__(seq, i) is not items[i]:
            raise RuntimeError(_MODIFIED)
    gone = set(matched)
    list.__setitem__(seq, slice(None), [x for i, x in enumerate(list.copy(seq)) if i not in gone])
    return len(matched)


def _erase_generic(seq, value):
    from array import array
    from collections import UserList, deque
    from collections.abc import Mapping, MutableSequence
    if (not isinstance(seq, (list, MutableSequence, array))
            or isinstance(seq, (str, bytes, tuple, Mapping))):
        raise TypeError("erase() argument 1 must be a mutable sequence, not %s" % type(seq).__name__)
    items = list(seq)
    n = len(items)
    matched = [i for i, x in enumerate(items) if x is value or x == value]
    if len(seq) != n:
        raise RuntimeError(_MODIFIED)
    if not matched:
        return 0
    by_value = isinstance(seq, (array, bytearray))
    for i in matched:
        cur = seq[i]
        if cur is not items[i] and not (by_value and cur == items[i]):
            raise RuntimeError(_MODIFIED)
    gone = set(matched)
    kept = [x for i, x in enumerate(list(seq)) if i not in gone]
    if isinstance(seq, deque):
        seq.clear()
        seq.extend(kept)
    elif isinstance(seq, array):
        seq[:] = array(seq.typecode, kept)
    elif isinstance(seq, (list, bytearray, UserList)):
        seq[:] = kept
    else:
        for i in reversed(matched):
            del seq[i]
    return len(matched)
