#!/usr/bin/env python3
"""Give back the access a snapshot recorded: the rollback for a wave. See ghaccess/restore.py."""

import sys

if sys.version_info < (3, 10):  # noqa: UP036 (checked before any import that needs 3.10)
    sys.exit(f"Python 3.10 or later is needed; this is {sys.version_info[0]}.{sys.version_info[1]}.")

from ghaccess.restore import main

if __name__ == "__main__":
    sys.exit(main())
