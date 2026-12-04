# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-12-04

Initial release.

### Added

- `erase(seq, value, /)`: removes every occurrence of `value` from the mutable
  sequence `seq` in place and returns the number of items removed (0 if none).
  An item `x` is removed when `x is value or x == value`, the test
  `list.remove()` uses, and each item is compared exactly once.
- Atomic behaviour: if a comparison raises, the exception propagates and `seq`
  is left unchanged. If `seq` is modified during the comparisons so that its
  length changes or a matched item is replaced, `RuntimeError` is raised and
  `seq` is left unchanged.
- C extension `erase._erase` for lists and for list subclasses that do not
  override `__setitem__` or `__delitem__`: one comparison pass, then in-place
  compaction. It supports free-threaded CPython, and on GIL builds it releases
  a list's spare capacity after large removals.
- Generic path for other mutable sequences, which changes them only through
  their own methods: list subclasses that override `__setitem__` or
  `__delitem__`, `collections.UserList`, `collections.deque`, `array.array`,
  `bytearray` and any other `collections.abc.MutableSequence`. Other types
  raise `TypeError`, as do a wrong number of arguments and keyword arguments.
- Pure-Python implementation `erase._pure` with the same behaviour, used on
  PyPy and other interpreters, where no binary wheel fits, and when the
  environment variable `ERASE_PURE=1` is set.
- `erase.HAS_C_EXTENSION` and `erase.__version__`.
- Type information (`py.typed`).
- Binary wheels for CPython 3.9 to 3.15 and free-threaded 3.14t and 3.15t, a
  pure-Python `py3-none-any` wheel for everything else, and an sdist.
- `benchmarks/bench.py`, which compares `erase` with list comprehensions.

[Unreleased]: https://github.com/KripKrop72724/erase/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/KripKrop72724/erase/releases/tag/v0.1.0
