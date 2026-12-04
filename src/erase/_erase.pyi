"""Type stub for the C extension module erase._erase."""

from collections.abc import MutableSequence
from typing import Any

def erase(seq: MutableSequence[Any], value: object, /) -> int:
    """Remove every occurrence of value from seq, in place; return how many were removed."""
