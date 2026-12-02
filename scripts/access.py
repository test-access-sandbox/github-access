#!/usr/bin/env python3
"""Check the product files, preview their changes in GitHub, apply them. See ghaccess/cli.py, or run with --help."""

import sys

if sys.version_info < (3, 10):  # noqa: UP036 (checked before any import that needs 3.10)
    sys.exit(f"Python 3.10 or later is needed; this is {sys.version_info[0]}.{sys.version_info[1]}.")

from ghaccess.cli import main

if __name__ == "__main__":
    sys.exit(main())
