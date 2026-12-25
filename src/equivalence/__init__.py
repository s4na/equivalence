"""Local, bounded comparison of endpoint implementations."""

from .engine import compare
from .model import Unsupported

__all__ = ["Unsupported", "compare"]
