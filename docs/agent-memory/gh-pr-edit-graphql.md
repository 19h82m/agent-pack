# gh pr edit fails on this repository

Status: candidate
Created: 2026-12-07
Updated: 2026-12-07
Source: handoff 2026-12-06 (local, not in Git): `gh pr edit` failed on this repository; `gh api -X PATCH` worked

## Validation

- 2026-12-07: Moved from a local handoff so it survives without it; not rechecked (it needs an open pull request).

## What exists

`gh pr edit N` fails here with the GraphQL error "Projects (classic) is being deprecated". The REST call works:
`gh api -X PATCH repos/OWNER/agent-pack/pulls/N -f title=... -f body=...`.

## Working agreement

To change a pull request's title or body, use the REST call above instead of `gh pr edit`. Recheck on the next pull
request; deprecate this note when `gh pr edit` works again.
