# Agent memory contract

How to write and maintain notes in this directory: what to keep, required metadata, statuses and lifecycle, the checker, review signals and the note template. Read it before creating or changing a note; the [index](README.md) is what agents read at session start.

## Conventions

- **Keep:** decisions and their *why*, durable business rules and system invariants (with `Paths:` so agents see them before editing matching code), agreements about how to work (for example, confirm before destructive runs), infrastructure facts not visible in the repo, open follow-ups with a date.
- **Do not keep:** secrets, tokens, personal data, anything already in code or in product docs outside this folder (link to it instead), transient task notes, long logs.
- **Format:** one topic and one status per file, using the metadata and sections below. Split a topic when its claims need different statuses.
- **Lifecycle:** keep useful completed decisions; mark obsolete notes `deprecated` and link their replacement when one exists. Delete a note and its index row only when it has no continuing value.
- **Language:** same as the rest of the docs.
- This folder is not product documentation (architecture, ops). It is the allowed `docs/` exception. A note-only edit does not by itself fail the docs-sync gate.

## Metadata and lifecycle

Every note requires these fields immediately below its title:

| Field | Meaning |
|-------|---------|
| Status | Exactly `candidate`, `approved` or `deprecated` |
| Created | Date first recorded, YYYY-MM-DD; keep unchanged |
| Updated | Date of the last substantive edit or status change, YYYY-MM-DD |
| Source | Checkable file/commit/issue/URL, or a dated user decision with enough context to locate it; no private transcript or sensitive quotation |

- `candidate`: unverified observation or proposal. It may guide investigation, but must not be treated as an established fact or working agreement.
- `approved`: supported by a checked source or an explicit user decision. Record the evidence and approval date under **Validation**. Approval records evidence; it does not grant permission for future actions or turn a note into a rule.
- `deprecated`: obsolete, contradicted or replaced. Record the reason and date under **Validation**. Add `Replaced by: [topic](topic.md)` when applicable; the replacement links back with `Replaces: [topic](topic.md)`. Keep the old note for provenance, not as current guidance.

When adding a Checked entry to Validation, drop the older Checked entries that only record that the note still holds. Keep the newest one, every user decision and every fact the repository does not show; a dropped entry stays in Git history.

A re-check that leaves every claim and decision of the note as recorded (after a Paths warning, for example) needs no user approval: the agent records it as a Checked entry, naming the commits it checked, and sets Updated (user decision 2026-12-11). A change to a recorded claim, decision or status is shown to the user before it is written.

New agent inferences start as `candidate`. A checked fact or an explicit user decision may be recorded directly as `approved` with its evidence. Materially changed claims need fresh validation; return an approved note to `candidate` until checked. Do not silently promote a candidate or resolve conflicting claims by timestamp. Record both sources and the unresolved question; verify against current evidence or ask the user when a decision is needed.

The index repeats Status and Updated so agents can select relevant current notes without opening every file. It must match the note. Existing notes without metadata are unverified and fail the checker: add the fields before the next passing CI/commit check, preserve known dates, and use the migration date when the original creation date is unknown (state that in Validation). Never invent provenance or approval.

## Automated check

Run `python3 -B scripts/check_memory.py` from the repository, or pass `--directory PATH` for an isolated memory directory. Exit 0 means valid; exit 1 reports errors with file and line. The checker reads files only and uses the Python standard library. CI and the optional commit hook run it. It also warns (an error only with `--warnings-as-errors`) about a handoff in `sessions/` dated today or later (`--handoff-since YYYY-MM-DD` moves the cut-off) whose Open item names no issue (when the project has a tracker), that lacks a `## Resume`, or that is over the length limit; `scripts/sessions.py archive` moves finished handoffs to `sessions/archive/`.

Use the four-column index table in [README.md](README.md), with one `[Title](topic.md)` link per note in this directory. Every note needs a first-line title and the metadata block before its first section. Dates must be real ISO calendar dates, Created must not exceed Updated, and Validation needs at least one `- YYYY-MM-DD: evidence or reason` entry dated within that range. This applies to every status; for candidates the entry may describe what remains unverified. Keep each entry on one line. Blank values and template placeholders are rejected. Fenced examples do not count as evidence.

Every Markdown file in this directory and below it, handoffs and fenced examples included, fails on a line that scripts/redact.py would mask (API keys and tokens of common services, private key blocks, Authorization and Bearer values, URL passwords, values of names such as DB_PASSWORD). The error names the file and line, never the value. Angle-bracket placeholders such as `Bearer <user-token>` are allowed. The scan is best-effort and does not prove a file free of secrets.

The checker detects missing or duplicate index entries, links to absent notes, and Status/Updated mismatches. It checks structure and explicit review signals, not truth: source accuracy, approval authority, date history and undeclared contradictory claims still require review. It does not fetch sources or change statuses.

## Review signals and relationships

Optional metadata belongs in the same block as Status/Created/Updated/Source, before the first section:

| Field | Format and purpose |
|-------|--------------------|
| Review after | YYYY-MM-DD; a real date no earlier than Created. Omit when no deadline is needed. |
| Paths | Repository-relative globs of the files the note governs, separated by commas, each optionally in backticks: `` `scripts/sync_*.py`, `config/agent-pack.json` ``. `*` and `?` stay within one folder, `**` spans folders; braces, brackets, absolute paths and `.`/`..` segments are errors. |
| Replaced by | One [Title](topic.md) link to this note's successor. |
| Replaces | One or more [Title](topic.md) links separated by commas; supports merging older topics. |
| Conflicts with | One or more [Title](topic.md) links separated by commas, declaring unresolved contradictory context. |

Example optional metadata (use actual topic names and dates):

~~~markdown
Review after: 2027-01-15
Paths: `scripts/deploy.py`, `deploy/**`
Conflicts with: [Other decision](other-decision.md)
~~~

Paths makes a candidate or approved note visible where it applies: Claude Code's PreToolUse hook (scripts/note_context.py) names it once per session when Read, Edit, Write, MultiEdit or NotebookEdit touch a matching file, and scripts/sync_agents.py lists it under "Memory notes for files" in the generated AGENTS.md block for Codex, OpenCode and Antigravity. Deprecated notes are left out. That block changes with a note's Paths, Status or title, so run python3 scripts/sync_agents.py afterwards; --check reports the drift. Inside a Git repository the checker warns about a glob of a current note that matches no tracked or untracked, non-ignored file (--root selects the repository). It also warns when files matching Paths changed after the note was last validated: the newest commit that set the current `Updated:` line or changed a Validation entry with that date counts as that validation (so a second validation on the same day counts), and the warning names the commits since then that touched matching files (deletions included) and matching files with staged, unstaged or untracked changes. It means "check the note again", not that the note is wrong. Editing a note without changing Updated keeps that commit, so adding Paths or fixing a typo does not hide changes; after checking the note against the changed files, record the result in Validation and set a new Updated, and the warning stops once that is committed. While the new Updated line is uncommitted, the note is being validated and the check stays quiet. It reads only the current branch's history; a shallow clone may not reach the validating commit.

A candidate or approved note is overdue only when the check date is strictly later than Review after; the deadline day itself is not overdue. Deprecated notes do not generate overdue warnings. Updating a note does not automatically extend its deadline. After checking the sources, record the result in Validation, update Updated and the index, and explicitly set or remove the next deadline. Keep dates truthful; a deadline may remain earlier than Updated while review is still outstanding.

An approved note whose newest Validation date is earlier than Updated gets a warning: its content changed after its last validation, and "Metadata and lifecycle" asks for fresh validation of materially changed claims. A Validation entry dated on Updated stops it; when the change was not material, that entry says so. The check compares dates only, so equal dates do not prove a review and a later edit on the same day is not caught; the Paths warning above stays the stronger signal.

Relationship links must name another Markdown note in this directory; URLs, paths outside it, README.md, self-links and duplicate targets are errors. Every Replaced by link requires a reciprocal Replaces link, and vice versa. Replacement cycles and absent targets are errors. An old note that names a successor but is not deprecated generates a warning rather than an automatic status change. Deprecated notes may have no successor when there is no replacement.

Conflicts with may be one-sided. The checker warns once per declared pair while both notes are candidate/approved; a conflict with a deprecated note is historical and quiet. Preserve the evidence and describe the unresolved question under Validation or Open. Resolve it using current evidence or a user decision, then update the links/statuses explicitly. The script does not compare prose semantically, detect undeclared contradictions, fetch sources or decide which claim wins.

Warnings appear on stderr without failing the default CI/commit check. Use --warnings-as-errors to fail on warnings too. Use --today YYYY-MM-DD for a reproducible calendar date; otherwise the local system date is used. Neither mode writes files or changes statuses:

    python3 -B scripts/check_memory.py --today 2026-10-26
    python3 -B scripts/check_memory.py --warnings-as-errors

Exit 0 means no schema errors (warnings are allowed unless strict mode is selected); exit 1 means schema errors or strict-mode warnings. An invalid CLI date is a usage error (exit 2). Notes with no optional fields remain valid. All relationships are local metadata; broken links in arbitrary body text and changes to external source content are outside this check.

## Note template

`docs/agent-memory/<topic>.md`:

```markdown
# <Topic>

Status: candidate
Created: YYYY-MM-DD
Updated: YYYY-MM-DD
Source: <checkable reference or dated user decision>

## Validation

- YYYY-MM-DD: <evidence, unresolved question, or reason for status change>

## What exists

<1-3 lines plus links to code or docs>

## Decisions (why)

- <decision> — <reason>

## Working agreement

<how the agent must behave for this topic>

## Done

- YYYY-MM-DD: <what was finished>

## Open

- YYYY-MM-DD: <follow-up, how to verify it>
```
