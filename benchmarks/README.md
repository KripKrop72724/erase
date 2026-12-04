# Benchmarks

`bench.py` times `erase(a, v)` against the two list comprehensions it replaces:

- `a[:] = [x for x in a if x != v]`, the usual idiom;
- `a[:] = [x for x in a if not (x is v or x == v)]`, which uses the same test as `erase`.

It needs only the standard library and an installed `erase`:

```
pip install erase              # or: pip install . (in the repository root)
python benchmarks/bench.py     # 1,000,000-item lists, 15 rounds
python benchmarks/bench.py --quick
python benchmarks/bench.py --help
```

Scenarios (`--size` sets the 1,000,000):

- 1,000,000 strings with 0.1% and with 10% matches; every item is its own `str`
  object, and the value equals the matches without being the same object;
- 1,000,000 small ints with 10% matches;
- 1,000,000 strings and ints with 10% `None`, removing `None`;
- 100,000 instances of a class whose `__eq__` is written in Python, 10% matches;
- a 10-item list of strings with 2 matches.

Every timed call gets a fresh copy of the list (the copy is not timed). The
statements run interleaved, in a new random order each round, with the garbage
collector off, and the minimum over all rounds is reported. The 10-item case
times a loop of copies and calls and subtracts the same loop without the call.
Before timing, each scenario checks that all three statements leave exactly the
same objects in the same order, and that `erase` returns the number removed.

The output starts with the `erase` version, whether the C extension or the
pure-Python implementation was used (set `ERASE_PURE=1` to time the latter),
the Python version and the CPU. Then come two Markdown tables: the times, in the
format of the table in the Performance section of the main README, and the peak
extra memory of one call, measured with `tracemalloc`, which the memory note
there quotes. On a busy machine, `--cpu-time` measures the thread's CPU time
instead of wall time.
