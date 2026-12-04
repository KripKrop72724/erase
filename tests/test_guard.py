"""S4: a list modified while erase() compares its items.

The comparisons can run Python code (``__eq__``, ``__bool__``) that changes
the list.  erase() must then either raise RuntimeError("list modified during
erase()") and leave the list as that code left it, or finish with a correct
result.  It must never remove an item that did not compare equal, and items
in positions that are kept are taken as they are at the end.

Some scenarios have two defensible outcomes, depending on whether a slot
that is replaced before the scan reaches it is compared with its new or its
old object.  Those tests accept both outcomes, and test_parity_* checks that
the two implementations agree.
"""

import random
import re
import sys
import threading
from collections import Counter

import pytest

MODIFIED = "list modified during erase()"


def raises_modified():
    return pytest.raises(RuntimeError, match="^" + re.escape(MODIFIED) + "$")


def same(a, b):
    return len(a) == len(b) and all(x is y for x, y in zip(a, b))


class Hook:
    """List item whose __eq__ runs `action` on its first call and returns `result`."""

    def __init__(self, action=None, result=False):
        self.action = action
        self.result = result
        self.calls = 0

    def __eq__(self, other):
        self.calls += 1
        if self.calls == 1 and self.action is not None:
            self.action()
        return self.result

    __hash__ = object.__hash__

    def __repr__(self):
        return "Hook()"


class Token:
    """A distinct object, equal only to itself."""

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return self.name


class Key:
    """Equal to other Key objects with the same key: equal but never identical."""

    def __init__(self, key):
        self.key = key

    def __eq__(self, other):
        return isinstance(other, Key) and other.key == self.key

    __hash__ = object.__hash__

    def __repr__(self):
        return f"Key({self.key!r})"


# ----------------------------------------------- slots replaced by __eq__


def test_matched_slot_replaced(impl):
    a = []
    new = Token("new")
    hook = Hook(lambda: a.__setitem__(0, new))
    a.extend([1, hook, 1])
    with raises_modified():
        impl(a, 1)
    assert same(a, [new, hook, a[2]]) and a[2] == 1


def test_matched_slot_replaced_by_an_equal_object(impl):
    value = Key("v")
    first = Key("v")
    a = []
    hook = Hook(lambda: a.__setitem__(0, Key("v")))
    a.extend([first, hook, Key("v")])
    snapshot_2 = a[2]
    with raises_modified():
        impl(a, value)
    assert len(a) == 3 and a[0] is not first and a[0] == value
    assert a[1] is hook and a[2] is snapshot_2


def test_matched_slot_reassigned_the_same_object(impl):
    a = []
    hook = Hook(lambda: a.__setitem__(0, a[0]))
    m0, m2 = Key("v"), Key("v")
    a.extend([m0, hook, m2])
    assert impl(a, Key("v")) == 2
    assert same(a, [hook])


def test_kept_slot_replaced_behind_the_scan(impl):
    a = []
    new, kept = Token("new"), Token("kept")
    hook = Hook(lambda: a.__setitem__(0, new))
    a.extend([Token("old"), hook, 1, kept])
    assert impl(a, 1) == 1
    assert same(a, [new, hook, kept])


def test_kept_slot_replaced_ahead_of_the_scan(impl):
    a = []
    new, kept = Token("new"), Token("kept")
    hook = Hook(lambda: a.__setitem__(3, new))
    a.extend([hook, 1, kept, Token("old")])
    assert impl(a, 1) == 1
    assert same(a, [hook, kept, new])


def test_slot_ahead_replaced_by_a_matching_object(impl):
    a = []
    new = Key("v")
    hook = Hook(lambda: a.__setitem__(2, new))
    old = Key("old")
    a.extend([hook, "x", old])
    removed = impl(a, Key("v"))
    if removed:
        # the new object was compared, found equal and removed
        assert removed == 1 and same(a, [hook, "x"])
    else:
        # the old object was compared; the new one is kept untouched
        assert same(a, [hook, "x", new])


def test_matched_slot_ahead_replaced_by_a_non_matching_object(impl):
    a = []
    new, kept = Token("new"), Token("kept")
    hook = Hook(lambda: a.__setitem__(2, new))
    a.extend([hook, kept, Key("v")])
    try:
        removed = impl(a, Key("v"))
    except RuntimeError as exc:
        assert str(exc) == MODIFIED
    else:
        assert removed == 0
    assert same(a, [hook, kept, new])


def test_item_replacing_itself(impl):
    a = []
    replacement = Key("other")

    class SelfReplacing:
        def __eq__(self, other):
            a[1] = replacement
            return True

        __hash__ = object.__hash__

    item = SelfReplacing()
    a.extend([1, item, 1])
    with raises_modified():
        impl(a, 1)
    assert same(a, [a[0], replacement, a[2]])


def test_item_deleting_itself(impl):
    a = []

    class SelfDeleting:
        def __eq__(self, other):
            del a[1]  # the list held the only reference to this item
            return True

        __hash__ = object.__hash__

    a.extend([1, SelfDeleting(), 1])
    with raises_modified():
        impl(a, 1)
    assert a == [1, 1]


# ------------------------------------------------ size and order changes


def test_append_during_scan(impl):
    a = []
    extra = Token("extra")
    hook = Hook(lambda: a.append(extra))
    a.extend([1, hook, 1])
    with raises_modified():
        impl(a, 1)
    assert same(a, [1, hook, a[2], extra]) and a[2] == 1


def test_pop_during_scan(impl):
    a = []
    hook = Hook(lambda: a.pop())
    a.extend([1, hook, 1, "z"])
    with raises_modified():
        impl(a, 1)
    assert same(a, [1, hook, a[2]]) and a[2] == 1


def test_insert_and_delete_keep_the_length(impl):
    a = []
    m0 = Key("v")

    def action():
        del a[0]
        a.insert(0, "new")

    hook = Hook(action)
    a.extend([m0, hook, Key("v")])
    with raises_modified():
        impl(a, Key("v"))
    assert a[0] == "new" and a[1] is hook and len(a) == 3


def test_clear_and_refill_with_the_same_objects(impl):
    a = []

    def action():
        saved = a[:]
        a.clear()
        a.extend(saved)

    hook = Hook(action)
    m0, m2 = Key("v"), Key("v")
    a.extend([m0, hook, m2, "k"])
    assert impl(a, Key("v")) == 2
    assert same(a, [hook, "k"])


def test_clear_and_refill_with_equal_copies(impl):
    a = []
    hook = Hook(lambda: a.__setitem__(slice(None), [Key("v"), hook, Key("v")]))
    a.extend([Key("v"), hook, Key("v")])
    with raises_modified():
        impl(a, Key("v"))
    assert len(a) == 3 and a[1] is hook


def test_reverse_during_scan(impl):
    a = []
    hook = Hook(lambda: a.reverse())
    m1, m2 = Key("v"), Key("v")
    a.extend([m1, "x", hook, "y", m2])
    with raises_modified():
        impl(a, Key("v"))
    assert same(a, [m2, "y", hook, "x", m1])


def test_reverse_of_a_palindrome_is_harmless(impl):
    a = []
    hook = Hook(lambda: a.reverse())
    m = Key("v")
    a.extend([m, hook, m])
    assert impl(a, Key("v")) == 2
    assert same(a, [hook])


def test_sort_during_scan(impl):
    a = []
    hook = Hook(lambda: a.sort(key=lambda x: str(getattr(x, "key", x))))
    items = [Key("v"), "b", hook, "a", Key("v")]
    a.extend(items)
    after_sort = sorted(items, key=lambda x: str(getattr(x, "key", x)))
    try:
        removed = impl(a, Key("v"))
    except RuntimeError as exc:
        assert str(exc) == MODIFIED
        assert same(a, after_sort)
    else:
        assert removed == 2 and same(a, [x for x in after_sort if not isinstance(x, Key)])


def test_value_mutates_the_list(impl):
    a = ["a", "b", "c"]

    class Mutator:
        def __eq__(self, other):
            if other == "b":
                a.append("d")
            return other == "c"

        __hash__ = object.__hash__

    with raises_modified():
        impl(a, Mutator())
    assert a == ["a", "b", "c", "d"]


def test_endless_appends_are_bounded(impl):
    a = ["a", "b", "c"]

    class Appender:
        calls = 0

        def __eq__(self, other):
            Appender.calls += 1
            if Appender.calls <= 1000:
                a.append("junk")
            return False

        __hash__ = object.__hash__

    with raises_modified():
        impl(a, Appender())
    assert Appender.calls == 3  # the original items only
    assert a == ["a", "b", "c", "junk", "junk", "junk"]


def test_list_cleared_during_scan(impl):
    a = ["a", "b", "c", "d"]
    calls = []

    class Clearer:
        def __eq__(self, other):
            calls.append(other)
            a.clear()
            return True

        __hash__ = object.__hash__

    with raises_modified():
        impl(a, Clearer())
    assert a == []
    assert 1 <= len(calls) <= 4


# ------------------------------------- randomized: never a wrong removal


class Trial:
    """A list of Items whose __eq__ methods mutate the list at random."""

    ACTIONS = (
        "append", "pop", "insert", "delete", "replace", "same", "swap",
        "reverse", "refill", "extend", "sort", "nothing",
    )

    def __init__(self, seed, rate):
        self.rng = random.Random(seed)
        self.rate = rate
        self.labels = 0
        self.log = []  # (label, result) of every comparison
        self.mutations = 0
        n = self.rng.randrange(1, 13)
        self.lst = [self.new_item() for _ in range(n)]
        self.initial = list(self.lst)
        self.after = list(self.lst)  # the list after the last comparison

    def new_item(self):
        self.labels += 1
        return Item(self, self.labels, self.rng.random() < 0.4)

    def mutate(self):
        rng, lst = self.rng, self.lst
        action = rng.choice(self.ACTIONS)
        self.mutations += 1
        if action == "append":
            lst.append(self.new_item())
        elif action == "pop" and lst:
            lst.pop()
        elif action == "insert":
            lst.insert(rng.randrange(len(lst) + 1), self.new_item())
        elif action == "delete" and lst:
            del lst[rng.randrange(len(lst))]
        elif action == "replace" and lst:
            lst[rng.randrange(len(lst))] = self.new_item()
        elif action == "same" and lst:
            i = rng.randrange(len(lst))
            lst[i] = lst[i]
        elif action == "swap" and len(lst) > 1:
            i, j = rng.sample(range(len(lst)), 2)
            lst[i], lst[j] = lst[j], lst[i]
        elif action == "reverse":
            lst.reverse()
        elif action == "refill":
            saved = lst[:]
            lst.clear()
            lst.extend(saved)
        elif action == "extend":
            lst.extend(self.new_item() for _ in range(rng.randrange(3)))
        elif action == "sort":
            lst.sort(key=lambda item: item.label)

    def outcome(self, fn):
        """Run fn on the list; return a comparable description of what happened."""
        value = object()
        try:
            removed = fn(self.lst, value)
        except RuntimeError as exc:
            assert str(exc) == MODIFIED
            removed = "RuntimeError"
        return removed, [item.label for item in self.lst], list(self.log)


class Item:
    __slots__ = ("trial", "label", "matches")

    def __init__(self, trial, label, matches):
        self.trial = trial
        self.label = label
        self.matches = matches

    def __eq__(self, other):
        trial = self.trial
        trial.log.append((self.label, self.matches))
        if trial.rng.random() < trial.rate:
            trial.mutate()
        trial.after = list(trial.lst)
        return self.matches

    __hash__ = object.__hash__

    def __repr__(self):
        return f"Item({self.label}, {self.matches})"


def check_trial(trial, removed):
    after = trial.after
    if removed == "RuntimeError":
        # nothing removed: the list is as the comparisons left it
        assert same(trial.lst, after)
        return
    final = trial.lst
    assert len(after) == len(trial.initial), "length changed but no RuntimeError"
    assert removed == len(after) - len(final)
    # the result is `after` with some items taken out, order kept
    it = iter(after)
    assert all(any(x is y for y in it) for x in final)
    # every removed object compared equal (at least as often as it was removed)
    equal = Counter(label for label, ok in trial.log if ok)
    gone = Counter(item.label for item in after) - Counter(item.label for item in final)
    for label, count in gone.items():
        assert count <= equal[label], f"item {label} removed without comparing equal"
    if trial.mutations == 0:
        assert [item.label for item in final] == [item.label for item in trial.initial if not item.matches]


@pytest.mark.parametrize("rate", [0.0, 0.15, 0.5])
def test_random_mutations_never_cause_a_wrong_removal(impl, rate):
    for seed in range(300):
        trial = Trial(seed, rate)
        removed, _, _ = trial.outcome(impl)
        check_trial(trial, removed)


# ------------------------------------------ the two implementations agree


def test_parity_random_mutations(both):
    c, pure = both
    for rate in (0.15, 0.5):
        for seed in range(300):
            assert Trial(seed, rate).outcome(c) == Trial(seed, rate).outcome(pure), (rate, seed)


def scenario_ahead_matching(fn):
    a = []
    hook = Hook(lambda: a.__setitem__(2, "v2"))
    a.extend([hook, "x", "old"])
    return fn(a, "v2"), a[:]


def scenario_ahead_non_matching(fn):
    a = []
    hook = Hook(lambda: a.__setitem__(2, "z"))
    a.extend([hook, "x", "vv"])
    try:
        return fn(a, "vv"), a[:]
    except RuntimeError:
        return "RuntimeError", a[:]


def scenario_cleared(fn):
    a = ["a", "b", "c", "d"]
    calls = []

    class Clearer:
        def __eq__(self, other):
            calls.append(other)
            a.clear()
            return True

        __hash__ = object.__hash__

    try:
        fn(a, Clearer())
    except RuntimeError:
        return "RuntimeError", calls


@pytest.mark.parametrize("scenario", [scenario_ahead_matching, scenario_ahead_non_matching, scenario_cleared])
def test_parity_scenarios(both, scenario):
    c, pure = both
    c_result, pure_result = scenario(c), scenario(pure)
    assert repr(c_result) == repr(pure_result)


# ------------------------------------------------------ other threads


class Slow:
    """Never equal; its __eq__ runs long enough to let other threads in."""

    def __eq__(self, other):
        total = 0
        for i in range(30):
            total += i
        return False

    __hash__ = object.__hash__


def test_concurrent_modification_keeps_invariants(impl):
    keeper = Slow()
    shared = [1, Slow()] * 300
    stop = threading.Event()
    errors = []

    def mutator():
        # Swaps two items, rewrites one in place, or appends and pops one: the
        # list always holds 1s and Slow objects only.
        rng = random.Random(3)
        try:
            while not stop.is_set():
                try:
                    n = len(shared)
                    i, j = rng.randrange(n), rng.randrange(n)
                    action = rng.random()
                    if action < 0.2:
                        shared[i], shared[j] = shared[j], shared[i]
                    elif action < 0.6:
                        shared[i] = shared[i]
                    else:
                        shared.append(keeper)
                        shared.pop()
                except (IndexError, ValueError):
                    pass  # the list shrank under us
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    set_interval = getattr(sys, "setswitchinterval", None)
    old_interval = sys.getswitchinterval() if set_interval else None
    if set_interval:
        set_interval(1e-5)
    thread = threading.Thread(target=mutator)
    thread.start()
    outcomes = Counter()
    try:
        for _ in range(25):
            try:
                removed = impl(shared, 1)
            except RuntimeError as exc:
                assert str(exc) == MODIFIED
                outcomes["RuntimeError"] += 1
            else:
                assert type(removed) is int and removed >= 0
                outcomes["ok"] += 1
            shared.extend([1, Slow()] * 20)
    finally:
        stop.set()
        thread.join()
        if set_interval:
            set_interval(old_interval)
    assert not errors
    assert all(x == 1 or isinstance(x, Slow) for x in shared)
    # alone again, it must succeed and remove every 1
    count = sum(1 for x in shared if not isinstance(x, Slow))
    assert impl(shared, 1) == count
    assert all(isinstance(x, Slow) for x in shared)
    assert sum(outcomes.values()) == 25
