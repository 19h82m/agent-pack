---
name: ap-brainstorm
description: "Before building something new or unclear, find out what the user wants (one question at a time, 2-3 approaches, a short design doc, one approval) and hand it to ap-tasks-from-notes. Start only for new or unclear functionality with several plausible interpretations; not for clear bug fixes, small edits or questions; writes no code"
---

Use the user's task input as command arguments; interpret $ARGUMENTS as that input.

Find out what to build before building it. Topic from the user: $ARGUMENTS

Write no code, no files and no tasks until step 5, and only what that step allows. Think before coding: ask instead of picking silently among interpretations.

## 1. Check that it fits

- Use this for new or unclear functionality that has several plausible readings. A clear bug fix, a small edit, a rename or a plain question does not need it: say so in one line and do the work or answer instead.
- Read what exists first (code, docs, `docs/agent-memory/`, open issues) so you do not ask what the repository already answers. State the topic in one line and your assumptions.

## 2. Ask, one question at a time

- Ask one question per message, in the user's language, about the goal, who or what it is for, constraints, what is out of scope and how "done" is seen. Prefer closed options with your recommended one first; leave free text for what options cannot cover.
- Claude Code: AskUserQuestion for each question. Other clients: their question tool, else a plain question with lettered answers. Do not show the next question before the answer.
- Each question stands on its own: it names the topic and what each option leads to. Stop asking when you can write the design doc; usually 3 to 6 questions.

## 3. Offer approaches

Offer 2 or 3 approaches, each with how it works, trade-offs (cost, risk, size, what it makes harder) and what it needs. Give exactly one recommendation with its reason from the answers so far, and ask which to take (same question tool as in step 2).

## 4. Draft the design doc

Show a short doc (about one screen) and nothing more: **Goal**, **Chosen approach**, **Scope** and **Non-goals**, **Open questions** (what the user has not decided; never a guess), **Done when** (observable criteria). Ask once for approval: approve, change (the user names the changes; show the changed lines) or drop. One approval ends the dialog; do not ask again for each section. On drop, the command ends: report the doc as dropped, hand nothing off and write nothing. On change, show the changed lines and ask again (still one approval for the doc as a whole).

## 5. Hand off

- The approved doc stays in the conversation. Write it to `docs/specs/<YYYY-MM-DD>-<topic>.md` (in English) only when the user asks for a file; do not commit it unless asked.
- Only after approve, hand the approved doc to the shared `ap-tasks-from-notes` command as its input (the doc as pasted text, or its file path). It turns the doc into tasks; nothing is created before the user confirms its draft.
- End with the doc's state (approved, changed, dropped) and the open questions still waiting. Do not start the implementation.
