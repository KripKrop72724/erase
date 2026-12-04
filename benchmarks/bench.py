#!/usr/bin/env python3
"""Time erase() against the list comprehensions it replaces.

Run it with erase installed (from the repository root or anywhere else):

    python benchmarks/bench.py            # 1,000,000-item lists, 15 rounds
    python benchmarks/bench.py --quick    # 100,000-item lists, 7 rounds
    python benchmarks/bench.py --help     # all options

Compared statements (``a`` is a fresh copy of the scenario's list, ``v`` the
value to remove), each written inline exactly as a user would write it:

    erase(a, v)
    a[:] = [x for x in a if x != v]                    # the usual idiom
    a[:] = [x for x in a if not (x is v or x == v)]    # same test as erase

Method: every timed call gets a fresh copy of the list (the copy is not
timed), the statements run interleaved in a new random order each round, the
garbage collector is off while timing, and the minimum over all rounds is
reported.  The 10-item case times a loop of copies plus calls and subtracts
the same loop without the call.  Before timing, every scenario checks that the
three statements leave exactly the same objects in the same order and that
erase() returns the number of items removed.

Output: Markdown tables (time, then peak extra memory) in the format used in
README.md.  Only the standard library is needed.
"""
import argparse
import gc
import os
import platform
import random
import sys
import time

try:
    import erase as erase_module
    from erase import erase
except ImportError:
    sys.exit("erase is not installed: run 'pip install erase' (or 'pip install .' "
             "in the repository) first")

STATEMENTS = {
    "erase": "erase(a, v)",
    "ne": "a[:] = [x for x in a if x != v]",
    "identity": "a[:] = [x for x in a if not (x is v or x == v)]",
}
COLUMNS = {
    "erase": "`erase`",
    "ne": "`!=` comprehension",
    "identity": "identity-aware comprehension",
}
LEGEND = (
    "`!=` comprehension: `a[:] = [x for x in a if x != v]`. "
    "Identity-aware comprehension: `a[:] = [x for x in a if not (x is v or x == v)]`, "
    "the same test as `erase`. In parentheses: that time divided by the time of `erase`."
)


class Record:
    """A class whose __eq__ is written in Python (Python derives != from it)."""

    __slots__ = ("key",)

    def __init__(self, key):
        self.key = key

    def __eq__(self, other):
        if isinstance(other, Record):
            return self.key == other.key
        return NotImplemented

    __hash__ = None


# ----------------------------------------------------------------- scenarios
def _plant(rng, n, ratio, make_other, make_match):
    """A list of n items with exactly round(n * ratio) matches at random places,
    built front to back (as a list filled by append() would be)."""
    hits = set(rng.sample(range(n), round(n * ratio)))
    return [make_match() if i in hits else make_other() for i in range(n)]


def _word(key):
    return f"w{key:05d}"  # a new str object on every call


def _words(rng, n, ratio):
    # Every item is its own str object (as when read from a file); the
    # matches are equal to the value but are not the same object.
    keys = [k for k in range(1000) if k != 7]
    items = _plant(rng, n, ratio, lambda: _word(rng.choice(keys)), lambda: _word(7))
    return items, _word(7)


def _small_ints(rng, n, ratio):
    keys = [k for k in range(10) if k != 3]
    return _plant(rng, n, ratio, lambda: rng.choice(keys), lambda: 3), 3


def _none_in_mixed(rng, n, ratio):
    pool = ["a", "bb", "ccc", 1, 22, 333]
    return _plant(rng, n, ratio, lambda: rng.choice(pool), lambda: None), None


def _records(rng, n, ratio):
    keys = [k for k in range(10) if k != 3]
    items = _plant(rng, n, ratio, lambda: Record(rng.choice(keys)), lambda: Record(3))
    return items, Record(3)


def large_scenarios(size):
    """(label, builder(rng) -> (list, value)) for the per-call timings."""
    small = max(size // 10, 1)
    return [
        (f"{size:,} str, 0.1% match", lambda rng: _words(rng, size, 0.001)),
        (f"{size:,} str, 10% match", lambda rng: _words(rng, size, 0.10)),
        (f"{size:,} small int, 10% match", lambda rng: _small_ints(rng, size, 0.10)),
        (f"{size:,} str and int, 10% None", lambda rng: _none_in_mixed(rng, size, 0.10)),
        (f"{small:,} objects with a Python `__eq__`, 10% match",
         lambda rng: _records(rng, small, 0.10)),
    ]


SMALL_LABEL = "10-item list, 2 matches"
SMALL_LIST = ["a", "x", "b", "c", "x", "d", "e", "f", "g", "h"]
SMALL_VALUE = "x"


# ----------------------------------------------------------------- timing
def _compile(stmt, loop):
    """A function running `stmt` inline between two clock reads.

    loop=False: timed(a, v, clock) runs it once on the list a.
    loop=True:  timed(base, v, n, clock) runs `a = base[:]` + stmt n times."""
    if loop:
        src = ("def timed(base, v, n, clock):\n"
               "    t0 = clock()\n"
               "    for _ in range(n):\n"
               "        a = base[:]\n"
               f"        {stmt}\n"
               "    return clock() - t0\n")
    else:
        src = ("def timed(a, v, clock):\n"
               "    t0 = clock()\n"
               f"    {stmt}\n"
               "    return clock() - t0\n")
    namespace = {}
    exec(compile(src, f"<bench: {stmt}>", "exec"), {"erase": erase}, namespace)
    return namespace["timed"]


def _same(a, b):
    """Same length and the very same objects in the same order."""
    return len(a) == len(b) and all(x is y for x, y in zip(a, b))


def check(label, base, v, once, clock):
    """All statements must leave the same objects; erase must return the count."""
    expected = [x for x in base if not (x is v or x == v)]
    for key, fn in once.items():
        a = base.copy()
        fn(a, v, clock)
        if not _same(a, expected):
            raise AssertionError(f"{label}: {STATEMENTS[key]!r} gives a different result")
    a = base.copy()
    removed = erase(a, v)
    if removed != len(base) - len(expected):
        raise AssertionError(f"{label}: erase() returned {removed!r}, "
                             f"expected {len(base) - len(expected)}")


def time_large(base, v, once, rounds, clock, rng):
    best = {key: float("inf") for key in once}
    order = list(once)
    for _ in range(rounds):
        rng.shuffle(order)
        for key in order:
            a = base.copy()
            best[key] = min(best[key], once[key](a, v, clock))
            del a
        gc.collect()
    return best


def time_small(iterations, rounds, clock, rng):
    loops = {key: _compile(stmt, loop=True) for key, stmt in STATEMENTS.items()}
    loops["floor"] = _compile("pass", loop=True)
    once = {key: _compile(stmt, loop=False) for key, stmt in STATEMENTS.items()}
    check(SMALL_LABEL, SMALL_LIST, SMALL_VALUE, once, clock)
    best = {key: float("inf") for key in loops}
    order = list(loops)
    for _ in range(rounds):
        rng.shuffle(order)
        for key in order:
            best[key] = min(best[key], loops[key](SMALL_LIST, SMALL_VALUE, iterations, clock))
    floor = best.pop("floor")
    return {key: max(t - floor, 0) / iterations for key, t in best.items()}


def peak_memory(fn, base, v, clock):
    """Peak memory allocated during one call beyond what was in use just
    before it, in bytes (tracemalloc); None where tracemalloc is unavailable."""
    try:
        import tracemalloc
        tracemalloc.reset_peak  # noqa: B018 (exists on CPython 3.9+)
        gc.collect()
        tracemalloc.start()
    except Exception:  # tracemalloc is not available on every Python implementation
        return None
    try:
        a = base.copy()
        before = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        fn(a, v, clock)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return peak - before


# ----------------------------------------------------------------- output
def _micro():
    try:
        "\u00b5".encode(sys.stdout.encoding or "ascii")
        return "\u00b5s"
    except (LookupError, UnicodeError):
        return "us"


def _fmt_time(ns):
    for unit, scale in (("s", 1e9), ("ms", 1e6), (_micro(), 1e3), ("ns", 1.0)):
        if ns >= scale or unit == "ns":
            x = ns / scale
            digits = 2 if x < 10 else 1 if x < 100 else 0
            return f"{x:.{digits}f} {unit}"


def _fmt_bytes(nbytes):
    if nbytes < 100_000:
        return f"{nbytes / 1e3:.1f} kB"
    mb = nbytes / 1e6
    return f"{mb:.2f} MB" if mb < 10 else f"{mb:.1f} MB"


def _cpu_name():
    try:
        if sys.platform == "darwin":
            import subprocess
            out = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                                 capture_output=True, text=True, timeout=5).stdout.strip()
            if out:
                return out
        elif sys.platform.startswith("linux"):
            with open("/proc/cpuinfo") as fh:
                for line in fh:
                    if line.lower().startswith(("model name", "hardware", "cpu model")):
                        return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or platform.machine()


def describe(timer_name):
    import sysconfig
    impl = "C extension" if getattr(erase_module, "HAS_C_EXTENSION", False) else "pure Python"
    if os.environ.get("ERASE_PURE") == "1":
        impl += ", ERASE_PURE=1"
    python = f"{platform.python_implementation()} {platform.python_version()}"
    if sysconfig.get_config_var("Py_GIL_DISABLED"):
        gil = getattr(sys, "_is_gil_enabled", lambda: True)()
        python += " free-threaded" + (" (GIL enabled)" if gil else "")
    version = getattr(erase_module, "__version__", "?")
    return (f"erase {version} ({impl}); {python}; {platform.system()} {platform.machine()}, "
            f"{_cpu_name()}; {timer_name}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--size", type=int, default=1_000_000,
                        help="items per list (default 1,000,000; objects with a "
                             "Python __eq__ use a tenth of it)")
    parser.add_argument("--rounds", type=int, default=15,
                        help="timed runs per statement and scenario (default 15)")
    parser.add_argument("--iterations", type=int, default=100_000,
                        help="calls per timed loop for the 10-item list (default 100,000)")
    parser.add_argument("--quick", action="store_true",
                        help="shortcut for --size 100000 --rounds 7 --iterations 20000")
    parser.add_argument("--cpu-time", action="store_true",
                        help="time with time.thread_time_ns (CPU time of this thread) "
                             "instead of time.perf_counter_ns; steadier on a busy machine")
    parser.add_argument("--no-memory", action="store_true",
                        help="skip the tracemalloc memory table")
    parser.add_argument("--seed", type=int, default=2026, help="random seed (default 2026)")
    args = parser.parse_args(argv)
    if args.quick:
        args.size, args.rounds, args.iterations = 100_000, 7, 20_000
    if args.size < 10 or args.rounds < 1 or args.iterations < 1:
        parser.error("--size must be >= 10, --rounds and --iterations >= 1")

    if args.cpu_time:
        clock, timer_name = time.thread_time_ns, "CPU time (thread_time_ns)"
    else:
        clock, timer_name = time.perf_counter_ns, "wall time (perf_counter_ns)"
    once = {key: _compile(stmt, loop=False) for key, stmt in STATEMENTS.items()}
    order_rng = random.Random(args.seed + 1)

    print(describe(timer_name))
    print(f"Minimum of {args.rounds} interleaved runs, each on a fresh copy of the list.",
          flush=True)
    rows, memory_rows = [], []
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        for label, build in large_scenarios(args.size):
            base, v = build(random.Random(f"{args.seed}/{label}"))
            check(label, base, v, once, clock)
            best = time_large(base, v, once, args.rounds, clock, order_rng)
            rows.append((label, best))
            if not args.no_memory:
                peaks = {key: peak_memory(once[key], base, v, clock) for key in ("erase", "ne")}
                memory_rows.append((label, peaks))
            del base, v
            gc.collect()
            print(f"  done: {label}", file=sys.stderr, flush=True)
        rows.append((SMALL_LABEL, time_small(args.iterations, args.rounds, clock, order_rng)))
    finally:
        if gc_was_enabled:
            gc.enable()

    print()
    print(f"| Scenario | {COLUMNS['erase']} | {COLUMNS['ne']} | {COLUMNS['identity']} |")
    print("|---|--:|--:|--:|")
    for label, best in rows:
        cells = [_fmt_time(best["erase"])]
        for key in ("ne", "identity"):
            factor = best[key] / best["erase"] if best["erase"] > 0 else float("inf")
            cells.append(f"{_fmt_time(best[key])} ({factor:.1f}x)")
        print(f"| {label} | " + " | ".join(cells) + " |")
    print()
    print(LEGEND)

    if memory_rows and all(m[1]["erase"] is not None for m in memory_rows):
        print()
        print("Peak extra memory during one call (tracemalloc):")
        print()
        print(f"| Scenario | {COLUMNS['erase']} | {COLUMNS['ne']} |")
        print("|---|--:|--:|")
        for label, mem in memory_rows:
            print(f"| {label} | {_fmt_bytes(mem['erase'])} | {_fmt_bytes(mem['ne'])} |")


if __name__ == "__main__":
    main()
