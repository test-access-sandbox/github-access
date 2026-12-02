#!/usr/bin/env python3
"""Save who reaches a product's repositories right now, before a wave moves it. See ghaccess/snapshot.py."""

import sys

if sys.version_info < (3, 10):  # noqa: UP036 (checked before any import that needs 3.10)
    sys.exit(f"Python 3.10 or later is needed; this is {sys.version_info[0]}.{sys.version_info[1]}.")

from ghaccess.snapshot import main

if __name__ == "__main__":
    sys.exit(main())
