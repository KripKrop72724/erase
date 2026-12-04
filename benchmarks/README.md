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

Every timed call gets a fresh copy of the list (the copy is not timed). The
statements run interleaved, in a new random order each round, with the garbage
collector off, and the minimum over all rounds is reported. The 10-item case
times a loop of copies and calls and subtracts the same loop without the call.
Before timing, each scenario checks that all three statements leave exactly the
same objects in the same order, and that `erase` returns the number removed.

On a busy machine, `--cpu-time` measures the thread's CPU time instead of wall
time. The output starts with the `erase` version, whether the C extension or
the pure-Python implementation was used (set `ERASE_PURE=1` to time the
latter), the Python version and the CPU. The two Markdown tables that follow
(time, and peak extra memory measured with `tracemalloc`) are in the format of
the Performance section of the main README, so they can be pasted there.
