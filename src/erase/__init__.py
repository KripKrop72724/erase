"""Remove every occurrence of a value from a list, in place.

    >>> from erase import erase
    >>> a = ['x', 'y', 'z', 'x', 'x']
    >>> erase(a, 'x')
    3
    >>> a
    ['y', 'z']

``erase(seq, value)`` removes every item ``x`` of *seq* for which
``x is value or x == value`` -- the test ``list.remove()`` uses -- and returns
how many items it removed (0 if there were none: a missing value is not an
error).  It works in one pass, keeps the order of the remaining items and
never builds a second list.

The function comes from the C extension ``erase._erase`` when it is
available, and from the pure-Python module ``erase._pure`` otherwise (PyPy,
GraalPy, or a source install without a C compiler).  Both behave the same;
``HAS_C_EXTENSION`` tells which one is in use.  Setting the environment
variable ``ERASE_PURE=1`` before the import selects the pure-Python
implementation even when the extension is installed.
"""

import os as _os

__version__ = "0.1.0"
__all__ = ["erase", "HAS_C_EXTENSION", "__version__"]

HAS_C_EXTENSION: bool
"""True if :func:`erase` is the C implementation, False if it is the pure-Python one."""

if _os.environ.get("ERASE_PURE") == "1":
    from ._pure import erase

    HAS_C_EXTENSION = False
else:
    try:
        from ._erase import erase
    except ImportError:  # no compiled extension for this interpreter
        from ._pure import erase

        HAS_C_EXTENSION = False
    else:
        HAS_C_EXTENSION = True

del _os
