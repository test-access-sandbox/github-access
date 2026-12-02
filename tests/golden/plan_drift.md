### What merging this changes in GitHub

- Move team `demo-developers` under `demo`
- Create team `demo-maintainers` under `demo`
- Create team `pilot-admins` under `pilot`
- Add @m019 to `everyone`
- Remove @left-org from `everyone` (not in the file)
- Make @ann a plain member of `demo-admins` (the team-maintainer role is not used)
- Remove @zed from `demo-admins` (not in the file)
- Add @dan to `demo-maintainers`
- Add @ann to `pilot-admins`
- Give `everyone` Read on `access-requests`
- Give `iam` Write on `access-requests`
- Give `demo-developers` Write on `demo-api` (now Read)
- Give `demo-maintainers` Maintain on `demo-api`
- Remove `old-team` from `demo-api` (now Write; not in any file)
- Give `demo-maintainers` Maintain on `demo-infra`
- Give `demo` Read on `demo-web`
- Give `demo-admins` Admin on `demo-web`
- Give `demo-developers` Write on `demo-web`
- Give `demo-maintainers` Maintain on `demo-web`
- Give `demo-admins` Triage on `github-access` (now Write)
- Give `iam` Write on `github-access`
- Give `pilot-admins` Triage on `github-access`
- Remove `random` from `github-access` (now Write; not in any file)
- Give `pilot-admins` Admin on `pilot-api`
- Remove the direct grant of @alice on `demo-api` (write)
- Set @bob-ext to Write on `demo-api`
- Cancel the invitation of @carl to `demo-web`
- Invite outside collaborator @dave-ext to `demo-web` with Read

**Held (additive mode): what `mode: enforce` would remove**

- Remove @alice from `pilot` (not in the file)
- Remove `old-pilot` from `pilot-api` (now Write; not in any file)
- Remove the direct grant of @zed on `pilot-api` (admin)
- Cancel the invitation of @yan to `pilot-api`

**Notes**

- @ghost is not a member of test-org, so is not added to `demo-developers`. Invite them to the org first.
- Org owners have Admin on `access-requests` whatever its teams: @bob, @owner1.
- The org's base permission gives every member read on `access-requests`.
- `legacy-keep` keeps Read on `demo-api` (keep_teams in config.yaml).
- Org owners have Admin on `github-access` whatever its teams: @bob, @owner1.
- The org's base permission gives every member read on `github-access`.
- Repository `pilot-missing` does not exist in test-org.
- Additive mode: the removals listed under *Held* happen only after the product switches to `mode: enforce`.
