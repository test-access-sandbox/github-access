#!/usr/bin/env python3
"""Check the product files, preview their changes in GitHub, apply them. See ghaccess/cli.py, or run with --help."""

import sys

from ghaccess.cli import main

if __name__ == "__main__":
    sys.exit(main())
