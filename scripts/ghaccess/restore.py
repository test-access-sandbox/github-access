"""Give back the access a snapshot recorded: the rollback for a wave. Dry run unless --execute.

  python scripts/restore.py snapshots/<product>-<time>.json            list what it would restore
  python scripts/restore.py snapshots/<product>-<time>.json --execute  restore it

It only adds back: each team's level on each repository, and each direct grant. It removes nothing,
so the new product teams stay; delete them afterwards if the wave is abandoned.

Before --execute, stop apply from removing it all again: merge `mode: additive` for the product (or
remove its file) and pause the daily schedule. The script refuses while the product's file says
`mode: enforce`, unless you add --force.

Outside collaborators get an invitation and must accept it again. Org members get access at once.
A team that no longer exists is reported, not recreated. Needs GH_TOKEN: the access App's token.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .cli import ROOT, client
from .github import GitHubError, Transport, path
from .model import WORD, load

ROLE_TO_PERMISSION = {"read": "pull", "triage": "triage", "write": "push", "maintain": "maintain", "admin": "admin"}


def main(argv: list[str] | None = None, *, root: str | None = None, transport: Transport | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="restore.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("snapshot", metavar="SNAPSHOT.json")
    p.add_argument("--execute", action="store_true", help="restore it (default: only list what it would do)")
    p.add_argument("--force", action="store_true", help="restore even though the product is in mode: enforce")
    args = p.parse_args(argv)
    with open(args.snapshot) as f:
        snap = json.load(f)
    cfg, files = load(root or ROOT)
    org, product = snap["org"], snap["product"]
    if org != cfg["org"]:
        sys.exit(f"The snapshot is of {org}, this config is for {cfg['org']}.")
    d = next((d for d in files.values() if d.get("product") == product), None)
    if args.execute and d and (d.get("mode") or "additive") == "enforce" and not args.force:
        sys.exit(
            f"`{product}` is in mode: enforce, so the next apply would remove what this restores. "
            f"Merge `mode: additive` (or remove teams/{product}.yaml) and pause the schedule first."
        )

    gh = client(transport)
    existing_teams = {t["slug"] for t in gh.paginate(path("orgs", org, "teams"))}
    steps: list[tuple[str, tuple[str, str, dict[str, Any]]]] = []
    notes: list[str] = []
    for r, rec in sorted(snap["repositories"].items()):
        now_teams = {t["slug"]: t["permission"] for t in gh.paginate(path("repos", org, r, "teams"))}
        for slug, perm in sorted(rec["teams"].items()):
            if slug not in existing_teams:
                notes.append(
                    f"Team `{slug}` no longer exists, so its {WORD.get(perm, perm)} on `{r}` is not restored. "
                    f"Its members were: {', '.join(snap['teams'].get(slug, [])) or 'none'}."
                )
            elif now_teams.get(slug) != perm:
                steps.append(
                    (
                        f"Give `{slug}` {WORD.get(perm, perm)} on `{r}`",
                        ("PUT", path("orgs", org, "teams", slug, "repos", org, r), {"permission": perm}),
                    )
                )
        now_direct = {
            c["login"]: c["role_name"]
            for c in gh.paginate(path("repos", org, r, "collaborators") + "?affiliation=direct")
        }
        for login, g in sorted(rec["direct"].items()):
            if now_direct.get(login) != g["role"]:
                perm = ROLE_TO_PERMISSION.get(g["role"], g["role"])  # custom roles are passed by name
                extra = " (outside collaborator: sends an invitation)" if g["outside"] else ""
                steps.append(
                    (
                        f"Give @{login} {g['role']} on `{r}` directly{extra}",
                        ("PUT", path("repos", org, r, "collaborators", login), {"permission": perm}),
                    )
                )

    print(f"Restore of `{product}` from the snapshot taken {snap['taken_at']}" + ("" if args.execute else " (dry run)"))
    print("\n".join(f"- {s}" for s, _ in steps) or "- Nothing: every recorded grant is already there.")
    for n in notes:
        print(f"! {n}")
    if not args.execute:
        if steps:
            print("\nRun again with --execute to restore.")
        return 0
    failed = 0
    for desc, (method, url, body) in steps:
        try:
            gh.request(method, url, body)
            print(f"done: {desc}")
        except GitHubError as err:
            failed += 1
            print(f"FAILED: {desc}: {err}")
    return 1 if failed else 0
