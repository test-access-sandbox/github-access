#!/usr/bin/env python3
"""Save who reaches a product's repositories right now, before a wave moves it. Reads only.

  python scripts/snapshot.py PRODUCT [PRODUCT ...] [--out DIR]

For every repository in the product's file: the teams with access and their level, each of those
teams' members, the direct collaborators and their role (member or outside collaborator), and
pending invitations. Writes snapshots/<product>-<UTC time>.json, the input to restore.py.
Needs GH_TOKEN with read access to the org (the access App's token, or an org owner's).
"""
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from access import ROOT, load, pages  # noqa: E402


def repos_of(d):
    out = set()
    for t in (d.get("teams") or {}).values():
        out |= set(t.get("repositories") or [])
    out |= {oc["repository"] for oc in d.get("outside_collaborators") or []}
    return sorted(out)


def snapshot(cfg, d):
    org = cfg["org"]
    snap = {"org": org, "product": d["product"], "taken_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "mode_at_snapshot": d.get("mode") or "additive", "repositories": {}, "teams": {}}
    for r in repos_of(d):
        outside = {c["login"] for c in pages(f"/repos/{org}/{r}/collaborators?affiliation=outside")}
        teams = {t["slug"]: t["permission"] for t in pages(f"/repos/{org}/{r}/teams")}
        snap["repositories"][r] = {
            "teams": teams,
            "direct": {c["login"]: {"role": c["role_name"], "outside": c["login"] in outside}
                       for c in pages(f"/repos/{org}/{r}/collaborators?affiliation=direct")},
            "invitations": {i["invitee"]["login"]: i["permissions"]
                            for i in pages(f"/repos/{org}/{r}/invitations") if i.get("invitee")},
        }
        for slug in teams:
            if slug not in snap["teams"]:
                snap["teams"][slug] = sorted(m["login"] for m in pages(f"/orgs/{org}/teams/{slug}/members"))
    return snap


def main():
    args = sys.argv[1:]
    out_dir = os.path.join(ROOT, "snapshots")
    if "--out" in args:
        i = args.index("--out")
        out_dir = args[i + 1]
        del args[i:i + 2]
    if not args:
        sys.exit(__doc__)
    cfg, files = load()
    by_product = {d.get("product"): d for d in files.values()}
    os.makedirs(out_dir, exist_ok=True)
    for p in args:
        if p not in by_product:
            sys.exit(f"No product file for `{p}`. Products: {', '.join(sorted(by_product))}")
        snap = snapshot(cfg, by_product[p])
        path = os.path.join(out_dir, f"{p}-{snap['taken_at'].replace(':', '').replace('-', '')}.json")
        with open(path, "w") as f:
            json.dump(snap, f, indent=2, sort_keys=True)
        n_direct = sum(len(r["direct"]) for r in snap["repositories"].values())
        print(f"{path}: {len(snap['repositories'])} repositories, {len(snap['teams'])} teams, {n_direct} direct grants")


if __name__ == "__main__":
    main()
