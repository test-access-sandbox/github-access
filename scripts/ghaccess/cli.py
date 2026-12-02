"""Check the product files in teams/, preview what they would change in GitHub, and apply them.

  python scripts/access.py check                 the rules every file must follow (no GitHub calls)
  python scripts/access.py plan [--comment-pr N] what apply would change; optionally posted on PR N
  python scripts/access.py apply [--notify]      make GitHub match the files; tell the requesters
  python scripts/access.py declined N            PR N was closed unmerged; tell the requester why
  python scripts/access.py approval N BASE HEAD  PR N, at commit HEAD, has an approval that counts

plan, apply, declined and approval need GH_TOKEN: an installation token of the access App. APP_SLUG (or
config.yaml `app_slug`) names the App, so its own pull requests are told apart from people's.

Who approves: the people in the product's `-admins` team, as the file is on main. Never the person who
asked, anyone who pushed to the pull request, or anyone whose access goes up. When no admin is left, the
backup team (config.yaml `backup_team`) approves. Changes outside teams/ need the backup team.

mode: additive (the default) creates teams and grants access but removes nothing, listing what enforce
would remove. mode: enforce also removes undeclared teams and direct grants from the product's repositories.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

from . import marker
from .approval import approval
from .github import GitHubClient, Transport, path
from .model import APPROVAL_MARK, GIT_REF, PLAN_MARK, Config, files_at, load, normalize
from .notify import declined, notify_applied
from .plan import apply, markdown, plan, products_of, without
from .rules import check

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")


def git_ref(value: str) -> str:
    if not GIT_REF.match(value):
        raise argparse.ArgumentTypeError(f"not a git ref: {value!r}")
    return value


def sha(value: str) -> str:
    if not SHA.match(value):
        raise argparse.ArgumentTypeError(f"not a commit SHA: {value!r}")
    return value


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="access.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")
    sub.add_parser("check", help="the rules every file must follow (no GitHub calls)")
    pf = sub.add_parser("pr-files", help="replace teams/ with the product files of commit SHA (no GitHub calls)")
    pf.add_argument("head", type=sha, metavar="SHA", help="the pull request's head commit, fetched")
    pl = sub.add_parser("plan", help="what apply would change")
    pl.add_argument("--comment-pr", type=int, metavar="N", help="post the plan on pull request N")
    pl.add_argument("--base", type=git_ref, metavar="REF", help="main's commit: refuse to take over existing teams")
    ap = sub.add_parser("apply", help="make GitHub match the files")
    ap.add_argument("--notify", action="store_true", help="tell the requests merged into HEAD that are still open")
    de = sub.add_parser("declined", help="PR N was closed unmerged: tell the requester why")
    de.add_argument("pr", type=int, metavar="N")
    av = sub.add_parser("approval", help="PR N, at commit HEAD, has an approval from someone allowed to give it")
    av.add_argument("pr", type=int, metavar="N")
    av.add_argument("base", type=git_ref, metavar="BASE", help="the git ref of main, e.g. HEAD")
    av.add_argument("head", type=sha, metavar="HEAD_SHA", help="the commit judged: the event's head SHA")
    av.add_argument("--status", action="store_true", help="post the independent-approval commit status on HEAD_SHA")
    return p


def git_head(root: str) -> str:
    return subprocess.run(
        ["git", "-C", root, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def summary(text: str) -> None:
    """Add to the workflow run's summary page, when running in GitHub Actions."""
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(text + "\n")


def upsert_comment(gh: GitHubClient, cfg: Config, n: int, mark: str, body: str) -> None:
    """Post `body` on PR n, or edit the comment that carries `mark` if there is one already."""
    org, repo = cfg["org"], cfg.get("access_repo", "github-access")
    comments = gh.paginate(path("repos", org, repo, "issues", n, "comments"))
    mine = [c for c in comments if mark in (c.get("body") or "")]
    if mine:
        gh.request("PATCH", path("repos", org, repo, "issues", "comments", mine[0]["id"]), {"body": body})
    else:
        gh.request("POST", path("repos", org, repo, "issues", n, "comments"), {"body": body})


def pr_files(root: str, head: str) -> int:
    """Replace teams/ with the product files of commit `head`, read as blobs: never `git checkout`, so nothing in
    the commit (a .gitattributes, a filter, a symbolic link) has any effect. Only `teams/<name>.yaml` regular
    files are taken; anything else under teams/ stops it."""
    teams = os.path.join(root, "teams")
    listed = subprocess.run(
        ["git", "-C", root, "ls-tree", "-z", head, "teams/"], check=True, capture_output=True, text=True
    ).stdout
    blobs: dict[str, str] = {}
    for entry in filter(None, listed.split("\0")):
        meta, _, name = entry.partition("\t")
        mode, kind, obj = meta.split()
        base = name.removeprefix("teams/")
        if kind != "blob" or mode not in ("100644", "100755") or not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.yaml", base):
            print(f"{name} ({mode} {kind}): only product files, teams/<product>.yaml, may be under teams/.")
            return 1
        blobs[base] = obj
    if os.path.isdir(teams) and not os.path.islink(teams):
        for old in os.listdir(teams):
            os.unlink(os.path.join(teams, old))
    else:
        if os.path.lexists(teams):
            os.unlink(teams)
        os.mkdir(teams)
    for base, obj in sorted(blobs.items()):
        data = subprocess.run(["git", "-C", root, "cat-file", "blob", obj], check=True, capture_output=True).stdout
        with open(os.path.join(teams, base), "xb") as fh:
            fh.write(data)
    print(f"teams/: {len(blobs)} product files from {head}.")
    return 0


def client(transport: Transport | None) -> GitHubClient:
    token = os.environ.get("GH_TOKEN")
    if not token:
        sys.exit("GH_TOKEN is not set: plan, apply, declined and approval need the access App's token.")
    return GitHubClient(token, transport=transport, user_agent="github-access")


def main(argv: list[str] | None = None, *, root: str | None = None, transport: Transport | None = None) -> int:
    args = parser().parse_args(argv)
    root = root or ROOT
    if args.command == "pr-files":
        try:
            return pr_files(root, args.head)
        except subprocess.CalledProcessError:
            sys.exit(f"git can't read commit {args.head}: fetch it first.")
    try:
        cfg, files = load(root)
        if args.command == "approval":  # the files of the commit judged, whatever is in the working tree
            files = files_at(root, args.head, normalized=False)
    except subprocess.CalledProcessError:
        sys.exit(f"git can't read commit {args.head}: fetch it first.")
    except ValueError as err:
        print(f"The files break these rules:\n- {err}")
        return 1
    errs = check(cfg, files)
    if args.command == "check":
        if errs:
            print("The files break these rules:\n" + "\n".join(f"- {e}" for e in errs))
            summary("### Checks failed\n\n" + "\n".join(f"- {e}" for e in errs))
            return 1
        print(f"All {len(files)} product files follow the rules.")
        return 0
    if errs:
        sys.exit("Fix the files first:\n" + "\n".join(f"- {e}" for e in errs))
    files = normalize(files)
    gh = client(transport)
    org, repo = cfg["org"], cfg.get("access_repo", "github-access")

    if args.command == "approval":
        result = approval(cfg, files, args.pr, args.base, args.head, gh, root)
        print(result.text)
        summary(result.text)
        if result.moved:
            return 1  # nothing posted: the newer push has its own run
        upsert_comment(gh, cfg, args.pr, APPROVAL_MARK, f"{APPROVAL_MARK}\n{result.text}")
        if not result.ok and result.ask:
            requested = path("repos", org, repo, "pulls", args.pr, "requested_reviewers")
            already = {u["login"].lower() for u in gh.get(requested)["users"]}
            if not already & set(result.ask):
                gh.request("POST", requested, {"reviewers": result.ask[:10]}, ok=(422,))
        # The result is a commit status named independent-approval on the commit judged, posted with the App's
        # token so branch protection can require it from the access App only: a workflow's GITHUB_TOKEN can't
        # fake it. A status of the same name is replaced on every run, unlike a job result.
        if args.status:
            server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
            run = f"{server}/{org}/{repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
            desc = (
                "Approved by someone allowed to approve"
                if result.ok
                else "Waiting for an approval that counts (see comment)"
            )
            gh.request(
                "POST",
                path("repos", org, repo, "statuses", args.head),
                {
                    "state": "success" if result.ok else "failure",
                    "context": "independent-approval",
                    "description": desc,
                    "target_url": run,
                },
            )
        elif not result.ok:
            return 1  # run by hand: report through the exit code

    elif args.command == "plan":
        the_plan = plan(cfg, files, gh, files_at(root, args.base) if args.base else None)
        text = markdown(
            [s.description for s in the_plan.steps],
            the_plan.notes,
            "### What merging this changes in GitHub",
            the_plan.held,
        )
        if the_plan.refused:
            text = "### Refused\n\n" + "\n".join(f"- {r}" for r in the_plan.refused) + "\n\n" + text
        print(text)
        summary(text)
        if args.comment_pr is not None:
            body = (
                f"{PLAN_MARK}\n{text}\n\n"
                "<sub>Compared with GitHub as it is now. Updated on every push to this pull request.</sub>"
            )
            upsert_comment(gh, cfg, args.comment_pr, PLAN_MARK, body)
        if the_plan.refused:
            return 1

    elif args.command == "apply":
        # Compared with the commit last applied in full (a tag apply moves), whatever started this run: a team
        # someone made by hand after the pull request's checks is still not taken over. The teams apply created
        # or took over are recorded on their own tag, at once, so a refused or failed run never makes the next
        # one take its own teams for hand-made ones. No tags yet: every existing team is refused unless
        # adopt_teams names it.
        try:
            last = marker.read(gh, cfg)
            record = marker.Managed(gh, cfg)
            before = files_at(root, last) if last else {}
        except subprocess.CalledProcessError:
            print(f"ERROR: the tag `{marker.tag(cfg)}` points at {last}, which is not in this checkout of main.")
            return 1
        except marker.MarkerError as err:
            print(f"ERROR: {err}")
            return 1
        the_plan = plan(cfg, files, gh, before, where="applied before", taken=record.teams)
        for r in the_plan.refused:
            print(f"REFUSED: {r}")
        applied = apply(
            gh, without(the_plan, the_plan.refused_products, files), created=lambda slug: record.add({slug})
        )
        # Every team of a product that was not refused is apply's now, created or taken over.
        product_of = {str(t).lower(): str(d.get("product")) for d in files.values() for t in d.get("teams") or {}}
        record.add(
            {
                t
                for t, p in product_of.items()
                if p not in the_plan.refused_products and (t in the_plan.team_ids or t in record.teams)
            }
        )
        notes = the_plan.notes + [f"Failed: {f}" for f in applied.failed]
        notes += [f"Not applied: {r}" for r in the_plan.refused]
        summary(markdown(applied.done, notes, "### Applied", the_plan.held))
        failed_products = {p for step in applied.failed_steps for p in products_of(step, files)}
        if args.notify:
            notify_applied(gh, cfg, root, failed_products | the_plan.refused_products, last, the_plan.blockers)
        if applied.failed or the_plan.refused:
            return 1  # the tag stays: the next run compares with the last commit applied in full
        if git_head(root) != last:
            marker.move(gh, cfg, git_head(root))

    elif args.command == "declined":
        declined(gh, cfg, files, args.pr)
    return 0
