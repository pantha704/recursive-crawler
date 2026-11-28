"""rcf — recursive crawler framework.

Goal-driven exploratory harvesting: expand link-to-link and person-to-person until the
frontier closes or the terrain runs dry, then extract into user-defined categories.
"""

__version__ = "0.1.0"

from .crawl import Config, Crawl  # noqa: F401
from .store import Store  # noqa: F401

__all__ = ["Config", "Crawl", "Store", "__version__"]
