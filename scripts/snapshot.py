#!/usr/bin/env python3
"""Save who reaches a product's repositories right now, before a wave moves it. See ghaccess/snapshot.py."""

import sys

from ghaccess.snapshot import main

if __name__ == "__main__":
    sys.exit(main())
