"""erase: remove every occurrence of a value from a list, in place."""
import os

__version__ = "0.1.0"
__all__ = ["erase", "HAS_C_EXTENSION", "__version__"]

HAS_C_EXTENSION = False
if os.environ.get("ERASE_PURE") != "1":
    try:
        from ._erase import erase
        HAS_C_EXTENSION = True
    except ImportError:
        pass
if not HAS_C_EXTENSION:
    from ._pure import erase
