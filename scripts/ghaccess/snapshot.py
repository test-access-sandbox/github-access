"""Save who reaches a product's repositories right now, before a wave moves it. Reads only.

  python scripts/snapshot.py PRODUCT [PRODUCT ...] [--out DIR]

For every repository in the product's file: the teams with access and their level, each of those
teams' members, the direct collaborators and their role (member or outside collaborator), and
pending invitations. Writes snapshots/<product>-<UTC time>.json, the input to restore.py.
Needs GH_TOKEN with read access to the org (the access App's token, or an org owner's).
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
from typing import Any

from .cli import ROOT, client
from .github import GitHubClient, Transport, path
from .model import Config, ProductFile, load


def repos_of(d: ProductFile) -> list[str]:
    out: set[str] = set()
    for t in (d.get("teams") or {}).values():
        out |= set(t.get("repositories") or [])
    out |= {oc["repository"] for oc in d.get("outside_collaborators") or []}
    return sorted(out)


def snapshot(cfg: Config, d: ProductFile, gh: GitHubClient) -> dict[str, Any]:
    org = cfg["org"]
    snap: dict[str, Any] = {
        "org": org,
        "product": d["product"],
        "taken_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode_at_snapshot": d.get("mode") or "additive",
        "repositories": {},
        "teams": {},
    }
    for r in repos_of(d):
        outside = {c["login"] for c in gh.paginate(path("repos", org, r, "collaborators") + "?affiliation=outside")}
        teams = {t["slug"]: t["permission"] for t in gh.paginate(path("repos", org, r, "teams"))}
        snap["repositories"][r] = {
            "teams": teams,
            "direct": {
                c["login"]: {"role": c["role_name"], "outside": c["login"] in outside}
                for c in gh.paginate(path("repos", org, r, "collaborators") + "?affiliation=direct")
            },
            "invitations": {
                i["invitee"]["login"]: i["permissions"]
                for i in gh.paginate(path("repos", org, r, "invitations"))
                if i.get("invitee")
            },
        }
        for slug in teams:
            if slug not in snap["teams"]:
                snap["teams"][slug] = sorted(
                    m["login"] for m in gh.paginate(path("orgs", org, "teams", slug, "members"))
                )
    return snap


def main(argv: list[str] | None = None, *, root: str | None = None, transport: Transport | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="snapshot.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("products", nargs="+", metavar="PRODUCT")
    p.add_argument("--out", metavar="DIR", help="where to write the snapshots (default: snapshots/)")
    args = p.parse_args(argv)
    root = root or ROOT
    out_dir = args.out or os.path.join(root, "snapshots")
    cfg, files = load(root)
    by_product = {d.get("product"): d for d in files.values()}
    for product in args.products:
        if product not in by_product:
            sys.exit(f"No product file for `{product}`. Products: {', '.join(sorted(map(str, by_product)))}")
    gh = client(transport)
    os.makedirs(out_dir, exist_ok=True)
    for product in args.products:
        snap = snapshot(cfg, by_product[product], gh)
        stamp = snap["taken_at"].replace(":", "").replace("-", "")
        out = os.path.join(out_dir, f"{product}-{stamp}.json")
        with open(out, "w") as f:
            json.dump(snap, f, indent=2, sort_keys=True)
        n_direct = sum(len(r["direct"]) for r in snap["repositories"].values())
        print(f"{out}: {len(snap['repositories'])} repositories, {len(snap['teams'])} teams, {n_direct} direct grants")
    return 0
