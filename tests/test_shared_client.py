"""One GitHub client for both repositories: github-access's scripts/ghaccess/github.py and access-requests'
.github/scripts/requestbot/github.py are the same file. Change both together, and the hash below in both."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
HERE = REPO / "scripts" / "ghaccess" / "github.py"
OTHER = (
    Path(os.environ.get("REQUESTS_CHECKOUT", REPO.parent / "access-requests"))
    / ".github"
    / "scripts"
    / "requestbot"
    / "github.py"
)
SHA256 = "0f275973cb3ed031fe4c969afdcb7a6e66d0804e0ca7ae69e67f164c9063eecf"


def test_the_client_is_the_shared_version() -> None:
    assert hashlib.sha256(HERE.read_bytes()).hexdigest() == SHA256


@pytest.mark.skipif(not OTHER.exists(), reason="no checkout of the other repository next to this one")
def test_the_client_is_the_same_in_the_other_repository() -> None:
    assert HERE.read_bytes() == OTHER.read_bytes()
