# Pack file ownership

Status: approved
Created: 2026-10-27
Updated: 2026-12-06
Source: Commits f9fc88d and e1c7ff7 (scripts/bootstrap.py PROJECT_OWNED, inventory, upgrade_plan); user asked for this candidate note 2026-10-27, see sessions/2026-10-27-codex-review-improvements.md
Paths: `scripts/bootstrap.py`
Review after: 2027-01-31

## Validation

- 2026-12-06: Issue #19: bootstrap.PACK_ONLY keeps `scripts/test_*` and `scripts/fixtures/*` out of pack_paths, so projects no longer get the pack's tests and upgrade_plan deletes unchanged old copies (an edited one is a conflict). The 0.98.1 entry below (tests running in projects) is historical; its fallbacks were removed. Tested in scripts/test_bootstrap.py (test_pack_tests_stay_in_the_pack_and_an_upgrade_removes_old_copies).
- 2026-12-06: config/subagents joins PACK_TREES (user decision 2026-12-06): the shipped subagent prompts are pack-managed files named by prompt_file, so an upgrade updates them while config/agent-pack.json stays project-owned (a project with inline prompts keeps them until it accepts the REVIEW). PROJECT_OWNED is unchanged. Tested in scripts/test_bootstrap.py.
- 2026-12-06: The upgrade rules moved from README to docs/install-and-upgrade.md, which this note now links; config/ci-checks.json added to the project-owned list below, checked against PROJECT_OWNED in scripts/bootstrap.py (11 files).
- 2026-12-06: Added `config/ci-checks.json` to `PACK_FILES` and `PROJECT_OWNED` (template `templates/ci-checks.json`) for declared CI preflight checks (#12). Tested in scripts/test_preflight.py and scripts/test_doctor.py.
- 2026-12-06: Added crash-safe on-disk upgrade journal (#11) at `.agents/sync-backups/upgrade-journal.json` with `--recover` restoring only unmodified post-crash files while preserving local edits. Tested in scripts/test_bootstrap.py.
- 2026-12-06: Fixed pending REVIEW tracking on upgrade (#6): `write_lock` keeps the previous `project_owned` hash and records `pending_reviews` when an upgraded project-owned file still differs from the pack copy; `--accept-review PATH` records the new hash and clears it, and `doctor.py` warns while pending. Tested in scripts/test_bootstrap.py and scripts/test_doctor.py.
- 2026-12-06: 0.98.1 (issue 22): the pack's tests run in projects too, where ROOT may lack a DERIVED_OWNED file. Their fixtures copy that file's template instead (test_bootstrap.copy_pack_files; any other missing pack file still fails), and the agent settings test compares config/agents.json with its template only where the file exists. ProjectRootTests in scripts/test_bootstrap.py reproduces the project case.
- 2026-12-06: 0.98.0 adds config/agents.json to PACK_FILES and PROJECT_OWNED (11 files), defaults in templates/agents.json. DERIVED_OWNED keeps an upgrade from adding it to a project that has config/cross-check.json, from which cross_check.py derives the same settings when the file is absent (issue 5 asked for full backwards compatibility); a new project gets it. Tested in scripts/test_bootstrap.py.
- 2026-12-01: 0.91.0 adds config/parallel.json to PACK_FILES and PROJECT_OWNED (10 files), with its pack-managed defaults in templates/parallel.json, the same pattern as config/cross-check.json; an upgrade adds it once to a project whose lock does not know it. Tested in scripts/test_bootstrap.py.
- 2026-11-25: Checked the second change of the day to scripts/bootstrap.py: the generated outputs gain .agents/mcp_config.json and .agents/agents/NAME.md, and unmanaged_outputs reports a handwritten file there (and at the older generated paths) as a conflict in an upgrade preview too, not only on install. PROJECT_OWNED is unchanged; templates/cross-check.json gains `second` and `antigravity`, which an existing project merges by hand. Tested in scripts/test_bootstrap.py.
- 2026-11-25: Checked the change to scripts/bootstrap.py: the task workflow left the pack (user decision 2026-11-24), with TASK_WORKFLOW, task_file and --task-workflow. config/task-workflow.json left PROJECT_OWNED (8 files) and is a LEGACY_OWNED entry of old locks, docs/task-workflow.md a LEGACY_FILES one; an upgrade of a lock with task_workflow true or absent needs --no-task-workflow. Tested in scripts/test_bootstrap.py. The other decisions are unchanged.
- 2026-11-12: 0.53.1 makes scripts/bootstrap.py and the other scripts with a shebang executable; the content is unchanged. Bootstrap copies new files with shutil.copy2 (mode kept), while upgrade compares content only, so existing projects keep their old modes. PROJECT_OWNED and the decisions are unchanged.
- 2026-11-11: 0.52.0 adds config/cross-check.json to PROJECT_OWNED (9 files) with its pack-managed defaults in templates/cross-check.json, the same pattern as task-workflow.json; scripts/cross_check.py, its test and templates belong to the task workflow's files. integration_gaps also names the .gitignore entry for cross-check runs. Unit tests in scripts/test_bootstrap.py and scripts/test_cross_check.py pass; the myapp upgrade is next.
- 2026-11-09: Checked the 0.46.1 change to scripts/bootstrap.py: it only moves the hook commands into HOOKS (doctor crash fix); PROJECT_OWNED and the decisions are unchanged. newsfeed was migrated from Cursor for real on 2026-11-09 (its commit fd1d848): the 5 project-owned files present were kept and merged by hand, 10 pack/project conflicts were resolved before the run by taking the pack's versions.
- 2026-11-08: User approved the note. myapp was migrated for real on 2026-10-28 (its commit b16d3704) and its config/agent-pack.lock.json changed in 27 commits up to 0.42.0; the project_owned list in its lock equals PROJECT_OWNED (8 files), unchanged since 2026-10-29. Not checked: whether any of those upgrades needed a manual conflict resolution. ai-router still has .cursor/ and is not migrated.
- 2026-10-27: Unit tests in scripts/test_bootstrap.py and one upgrade in a scratch clone pass. Unverified: whether the PROJECT_OWNED list fits real projects; so far only previewed against a copy of ai-router, not migrated.
- 2026-10-27: An external review reproduced lock path traversal, writes through symlinked directories and half-applied upgrades. Path and lock validation, the pre-write config check and snapshot restore were added with tests in scripts/test_bootstrap.py; the undo decision below changed accordingly.
- 2026-10-28: Cursor support was dropped ([Cursor removal](cursor-removal.md)); .cursor/hooks.json left PROJECT_OWNED and is dropped from old locks. A dry run against clones of myapp main and its chore/agent-pack-trial branch (install and upgrade) migrated with no conflicts; not yet run on the real myapp checkout.
- 2026-10-27: A later review showed a failure after a successful sync left generated files from the new pack. Bootstrap now rolls back its sync runs before restoring the snapshot; tests cover a failing lock write, a failing check and a migrated legacy link directory.

- 2026-10-31: templates/task-workflow.json (the pack's defaults) is pack-managed beside the project-owned config/task-workflow.json, so tests and the canary no longer read a project's settings; bootstrap --no-task-workflow leaves the workflow's files out and records task_workflow in the lock (a lock without it means true). A real upgrade of agent-pack-demo from 0.5.0 to 0.11.1 had no conflicts and only config/task-workflow.json to review. Unverified: a project with many local changes, such as myapp on 0.1.0.
- 2026-10-29: config/task-workflow.json became project-owned; upgrade_plan now adds a project-owned file that neither the project nor its lock has (tested in scripts/test_bootstrap.py and on a clone of myapp).

## What exists

Bootstrap and upgrade sort every path into pack-managed, project-owned or generated. The rules are in [scripts/bootstrap.py](../../scripts/bootstrap.py) and described in [install and upgrade](../install-and-upgrade.md#upgrade-a-project) and [shared context](../shared-agent-context.md#bootstrap-and-checks).

## Decisions (why)

- Project-owned files (AGENTS.md, CLAUDE.md, .gitignore, config/agent-pack.json, config/cross-check.json, config/parallel.json, config/agents.json, config/ci-checks.json, docs/agent-memory/README.md, .claude/settings.json, .pre-commit-config.yaml) are copied only when absent and never overwritten; an upgrade also adds one the pack introduced after the lock was written. Projects customise them, so a pack update can only flag them for a manual merge.
- Defaults of a project-owned file that tests or tools need live in a separate pack-managed copy (templates/cross-check.json): the project's own file may differ, and an upgrade must still keep the defaults current.
- The pack has no task workflow since 2026-11-25. A lock that records it (`task_workflow` true or absent) stops an upgrade unless --no-task-workflow is given, so the removal is never silent; the new lock says false.
- config/agent-pack.lock.json is the base for a three-way upgrade. Without a base, a local edit cannot be told apart from an outdated copy.
- A file edited locally keeps its old base in the lock. A later upstream change then becomes a conflict instead of a silent overwrite.
- Migration and upgrade validate config and lock first, roll back their sync runs and restore an in-memory snapshot of pack files on failure, and write the lock last; only a killed process falls back to Git. A full on-disk backup would need safe_path in sync_backups.py to allow every pack path and keep file modes.

## Working agreement

Run --preview before every migration or upgrade and resolve conflicts by hand. Never force a file over a conflict.
