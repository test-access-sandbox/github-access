# github-access (sandbox pilot)

Who can reach which repository, declared as code. **Dummy data only: this repository is public.**

Each product is one file in `teams/`. Every team in it becomes a GitHub team with exactly that name, and
repositories give access only to those teams. Nobody edits GitHub by hand: anything added there is removed
on the next run.

## How a change happens

1. Someone fills in the form in [access-requests](https://github.com/test-access-sandbox/access-requests/issues/new/choose),
   or edits a product file in GitHub (✏️, then "Propose changes") with a `Reason:` line in the description.
2. A bot edits the product's file and opens a pull request here (for form requests).
3. `checks` runs the rules and comments what merging would change in GitHub.
4. `independent-approval` works out who may approve and asks them: **the product's admins** (`<product>-admins`,
   as the file is on main), never the person who asked, anyone who pushed to the pull request, or anyone whose
   access goes up. When no admin is left, the backup team (`backup_team`) approves. Changes outside `teams/`
   always need the backup team.
5. After that approval, merge. `apply` makes GitHub match the files and tells the requester. It also runs every
   morning, undoing anything changed by hand.

Closing a pull request with a comment declines it: the requester sees the comment.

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

- Team names start with the product name; child teams sit under the product team.
- `-admins` has 1 or 2 people, and they approve changes; only `-admins` has admin. Only `-maintainers` has
  maintain (3 at most).
- Developers never write to the repositories listed under `infrastructure:`.
- Everyone in a team is under `people:` with a work email.
- A repository belongs to one product file only.
- Direct grants only for `outside_collaborators`: write at most, with a sponsor, reason and expiry.

## Run it by hand

```
pip install pyyaml
python scripts/access.py check                 # the rules
GH_TOKEN=... python scripts/access.py plan     # what apply would change
```
