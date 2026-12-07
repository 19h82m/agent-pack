---
description: LLM wiki under llm-wiki/ — ingest/query/lint via ap-karpathy-llm-wiki skill; not product docs
paths:
  - llm-wiki/**
---

# LLM wiki

This tree is the LLM wiki (`raw/` sources + `wiki/` compiled pages). Follow [`.agents/skills/ap-karpathy-llm-wiki/SKILL.md`](../skills/ap-karpathy-llm-wiki/SKILL.md).

- Wiki root is `llm-wiki/`, not the git repo root.
- Do not treat these files as product docs. Architecture and ops stay in `docs/` (or README) when those exist.
- Never ingest product docs, `.agents/` or `.claude/` rules/skills, `.env`, or secrets into the wiki.
- Lint: `python3 .agents/skills/ap-karpathy-llm-wiki/scripts/check_evidence.py llm-wiki`
