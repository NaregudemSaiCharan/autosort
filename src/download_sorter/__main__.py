"""Allow running via `python3 -m download_sorter`."""

import sys

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
