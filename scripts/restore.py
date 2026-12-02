#!/usr/bin/env python3
"""Give back the access a snapshot recorded: the rollback for a wave. See ghaccess/restore.py."""

import sys

from ghaccess.restore import main

if __name__ == "__main__":
    sys.exit(main())
