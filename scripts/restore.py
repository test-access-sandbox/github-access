#!/usr/bin/env python3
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
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from access import WORD, call, load, pages  # noqa: E402

ROLE_TO_PERMISSION = {"read": "pull", "triage": "triage", "write": "push", "maintain": "maintain", "admin": "admin"}


def main():
    args = sys.argv[1:]
    if not args or args[0].startswith("-"):
        sys.exit(__doc__)
    execute, force = "--execute" in args, "--force" in args
    with open(args[0]) as f:
        snap = json.load(f)
    cfg, files = load()
    org, product = snap["org"], snap["product"]
    if org != cfg["org"]:
        sys.exit(f"The snapshot is of {org}, this config is for {cfg['org']}.")
    d = next((d for d in files.values() if d.get("product") == product), None)
    if execute and d and (d.get("mode") or "additive") == "enforce" and not force:
        sys.exit(f"`{product}` is in mode: enforce, so the next apply would remove what this restores. "
                 f"Merge `mode: additive` (or remove teams/{product}.yaml) and pause the schedule first.")

    existing_teams = {t["slug"] for t in pages(f"/orgs/{org}/teams")}
    steps, notes = [], []
    for r, rec in sorted(snap["repositories"].items()):
        now_teams = {t["slug"]: t["permission"] for t in pages(f"/repos/{org}/{r}/teams")}
        for slug, perm in sorted(rec["teams"].items()):
            if slug not in existing_teams:
                notes.append(f"Team `{slug}` no longer exists, so its {WORD.get(perm, perm)} on `{r}` is not restored. "
                             f"Its members were: {', '.join(snap['teams'].get(slug, [])) or 'none'}.")
            elif now_teams.get(slug) != perm:
                steps.append((f"Give `{slug}` {WORD.get(perm, perm)} on `{r}`",
                              ("PUT", f"/orgs/{org}/teams/{slug}/repos/{org}/{r}", {"permission": perm})))
        now_direct = {c["login"]: c["role_name"] for c in pages(f"/repos/{org}/{r}/collaborators?affiliation=direct")}
        for login, g in sorted(rec["direct"].items()):
            if now_direct.get(login) != g["role"]:
                perm = ROLE_TO_PERMISSION.get(g["role"], g["role"])  # custom roles are passed by name
                extra = " (outside collaborator: sends an invitation)" if g["outside"] else ""
                steps.append((f"Give @{login} {g['role']} on `{r}` directly{extra}",
                              ("PUT", f"/repos/{org}/{r}/collaborators/{login}", {"permission": perm})))

    print(f"Restore of `{product}` from the snapshot taken {snap['taken_at']}" + ("" if execute else " (dry run)"))
    print("\n".join(f"- {s}" for s, _ in steps) or "- Nothing: every recorded grant is already there.")
    for n in notes:
        print(f"! {n}")
    if not execute:
        if steps:
            print("\nRun again with --execute to restore.")
        return
    failed = 0
    for desc, (method, path, body) in steps:
        try:
            call(method, path, body)
            print(f"done: {desc}")
        except RuntimeError as err:
            failed += 1
            print(f"FAILED: {desc}: {err}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
