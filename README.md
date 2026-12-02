# github-access (sandbox pilot)

Who can reach which repository, declared as code. **Dummy data only: this repository is public.**

Each product is one file in `teams/`. Every team in it becomes a GitHub team with exactly that name, and
repositories give access only to those teams. Nobody edits GitHub by hand: anything added there is removed
on the next run.

## How a change happens

1. Someone fills in a form in [access-requests](https://github.com/test-access-sandbox/access-requests/issues/new/choose).
   That is the only way in for product teams: product admins can review and close pull requests here, but not
   push to it. Pull requests from forks don't pass (`checks` and `independent-approval` need the App's key,
   which fork runs never get). Only the backup team (`backup_team`) pushes here, for changes the forms don't
   cover, with a `Reason:` line in the description.
2. The access App edits the product's file on a branch `request-<N>` (its commits are made through the API,
   so GitHub verifies them) and opens a pull request here.
3. `checks` runs the rules (main's scripts on the pull request's `teams/`) and comments what merging would change in GitHub.
4. `independent-approval` works out who may approve and asks them: **the product's admins** (`<product>-admins`,
   as the file is on main), never the person who asked, anyone who pushed to the pull request, or anyone whose
   access goes up. When no admin is left, the backup team approves. The backup team also approves changes
   outside `teams/`, new or removed product files, and any change to what a product is: a repository added, a
   new team, or a team moved under another parent.
5. After that approval, merge. `apply` makes GitHub match the files and tells the requester: done, or what is
   still missing (someone not in the org, a repository that does not exist), or that applying failed. It also
   runs every morning, undoing anything changed by hand, and catching up on any request a skipped run did not
   tell. Each notice is posted once, even when a run fails half way.

Closing a pull request with a comment declines it: the requester sees the latest comment of a product admin or
of the backup team. Only they, or the requester withdrawing, can close a request this way: when anyone else
closes the pull request, it is reopened with a comment saying so, and the request stays open.

Who asked is never read from text anyone can edit. For the App's pull requests it is the author of request
issue `<N>` (from the branch name), read through the API, once the App's own comment on that issue names the
pull request (a branch renamed to another number has none), and only while every commit on the branch is the
App's own. After a commit by anyone else, who pushed is unknown: nothing is approved automatically, and the
approval must come from someone who neither asked nor gains access. Logins are compared in
lower case everywhere, and only reviews of the commit being judged count.

## Modes

Each product file has `mode:`.

- `additive` (the default): `apply` creates the teams and gives them access, and **removes nothing**. The plan
  lists what `enforce` would remove, under *Held*. Use it for the first days of a migration, while people still
  have their old access too.
- `enforce`: `apply` also removes undeclared teams, direct grants and hand-added members from the product's
  repositories. Teams in `keep_teams` (config.yaml) are never removed.

## Rollback

```
GH_TOKEN=... python scripts/snapshot.py demo          # before enforce: who reaches the repos now
GH_TOKEN=... python scripts/restore.py snapshots/demo-<time>.json            # what it would give back
GH_TOKEN=... python scripts/restore.py snapshots/demo-<time>.json --execute  # give it back
```

`restore.py` only adds back (old teams' levels, direct grants). It refuses while the product is in
`mode: enforce`: merge `mode: additive` and pause the schedule first, or the next apply removes it again.
Outside collaborators get a new invitation.

## Rules the checks enforce

- Team names start with the product name; child teams sit under the product team, at most 3 levels deep,
  with no loops.
- `-admins` has 1 or 2 people, and they approve changes. It has admin on every repository of the product, and
  only `-admins` has admin. Only `-maintainers` has maintain (3 at most).
- No product lists the access or request repository or `.github`, or uses the name of the backup team, the
  all-members team, a `keep_teams` team or either repository.
- A login appears once, whatever its capitals.
- Product files and config.yaml are plain files, not symbolic links.
- A team that is new to the files but already exists in GitHub is refused unless config.yaml `adopt_teams`
  names it: the backup team adopts an existing team on purpose, with its members and access. `checks` compares
  with main; `apply` compares with the commit it last applied in full, the tag `access-applied` (config.yaml
  `applied_tag`), whatever started the run, and with its record of the teams it created or took over (the tag
  `access-managed`, config.yaml `managed_tag`, a commit holding `managed.json`, written as soon as a team is
  created). A refusal holds back that product's changes only, and the tag `access-applied` moves only after a
  run with no failure and no refusal; the record means a refused or failed run never makes the next one see its
  own teams as made by hand. With no tag yet (the first run), every team that
  already exists is refused unless `adopt_teams` names it.
- Developers never write to the repositories listed under `infrastructure:`.
- Everyone in a team is under `people:` with a work email.
- A repository belongs to one product file only.
- Direct grants only for `outside_collaborators`: write at most, with a sponsor, reason and expiry.

## Run it by hand

```
pip install --require-hashes -r requirements.txt
python scripts/access.py check                 # the rules
GH_TOKEN=... python scripts/access.py plan     # what apply would change
python scripts/access.py --help                # every command
```

## Layout

```
scripts/access.py, snapshot.py, restore.py   entry points, as the workflows call them
scripts/ghaccess/
  github.py     the GitHub client: token, pagination, retries, rate limits, timeouts, GitHubError
  model.py      reading config.yaml and teams/*.yaml; what access a file gives
  rules.py      check: the rules above
  state.py      what GitHub looks like now (only the teams and repositories the files name)
  plan.py       the changes that make GitHub match the files, and applying them
  changes.py    whose access goes up or down between two versions of the files
  approval.py   who may approve a pull request; automatic approval of low-risk changes
  origin.py     where a pull request came from: the App, the request issue, who asked
  notify.py     comments on the request issues after apply, or when a pull request is declined
  cli.py        the commands
tests/          pytest, against an in-memory GitHub (tests/fake_github.py)
```

## Settings in GitHub

The workflows need:

- the variable `APP_ID` (the access App), and `REQUEST_REPO` when the request repository is not called
  `access-requests`;
- an environment, `access-bot` (or the name in the variable `APP_ENVIRONMENT`), holding the secret
  `APP_PRIVATE_KEY`. Not a repository secret: in the environment, only the runs it allows can read it.
  Allow the branch `main` only. No required reviewers, or every run waits for one.

  Every job that uses the key runs from main: `apply` on push and schedule, and `checks`, `independent-approval`
  and `declined` on `pull_request_target` (and `workflow_run`, after a review). Their workflow and scripts are
  main's, so a pull request or a pushed branch can't change them or reach the key. From the pull request they
  take only `teams/<product>.yaml`, read as git blobs (never checked out, so no `.gitattributes` or filter
  applies) and parsed with `safe_load`; nothing from it runs. `independent-approval` judges only pull requests
  into `main`, and takes the paths a commit changes from `git diff`, not from the pull request's file list.
  Pull requests from forks are skipped. A review (`pull_request_review`, which has no `_target` form) starts
  `review`, which holds no secret and no permission; `independent-approval` then runs from main and judges the
  pull request again through the API. The pull request's own code is tested by `tests`, a plain `pull_request`
  run with no secrets.
- the access App installed with: Members read and write (teams), Administration read and write (repository
  teams and collaborators), Contents read and write (the bot's commits on `request-*` branches, and the tag
  `access-applied`), Pull requests and Issues read and write, Commit statuses read and write, and no Workflows
  permission. These permissions are the App's, so they hold on every repository it is installed on; each
  workflow asks for less when it can (the `repositories` and `permission-*` lines).
- branch protection (or a ruleset) on `main`: require the status checks `checks` and `tests` (from GitHub
  Actions) and `independent-approval` **from the access App** (its app ID, not GitHub Actions' 15368), so a
  workflow's `GITHUB_TOKEN` can't post a passing status; **require branches to be up to date before merging**,
  so the checks and the approval judged the pull request against main as it is; no required approval count
  (independent-approval decides; it reads reviews through the API, so reviewers need only Read); code owner
  review on; no bypass but the backup team.
- a ruleset on this repository so that only the access App may create, update or delete branches matching
  `request-*`: the request number is the branch name, and a person must not make one.
- before the first `apply`: list the existing teams the files take over in `adopt_teams`, or create the tag
  `access-applied` on the commit that describes them. Protect the tags `access-applied` and `access-managed`
  with a ruleset so that only the access App may create, move or delete them.
- team access to this repository, which `apply` keeps: the backup team Write (or more), product admins Triage (review, and decline by closing).

## Development

Python 3.10 or later.

```
python -m venv .venv && . .venv/bin/activate
pip install --require-hashes -r requirements-dev.txt
pytest                      # tests: no network, no token
ruff check . && ruff format --check .
mypy                        # strict
```

`checks` runs the same on every pull request. Dependencies are pinned with hashes; to change one, edit
`requirements.in` or `requirements-dev.in` and run the `pip-compile` line at the top of the matching `.txt`.
