---
name: ap-ui-mockup
description: Draw a UI proposal as a text mockup. Use whenever proposing, planning or discussing a new or changed screen, window, dialog, tab, table, form, footer buttons or loading / empty / error state, also when only an analysis or proposal is asked ("how would it look", "just a plan"), and before building any of them.
---

# UI proposals as a text mockup

## When

- Every proposal that changes what the user sees, before any code, also when only analysis is asked.
- Not for one changed text or colour that a sentence tells exactly.

## How to draw

1. **First find the closest existing element** (the project's UI consistency rule, if it has one) and draw its real frame: title, tab bar, content, footer. Name that element under the drawing, and say what the app does **not** have yet, so the user approves that look.
2. A fenced code block without a language, at most 90 characters wide (it is read in a terminal).
3. UI texts exactly as they will read, in the app's language. Notes inside the drawing and the text around it are in the conversation's language.
4. Marks:
   - the open tab in brackets, `[Progress]`; disabled tabs plain, with a bracket line under them;
   - states `✓` done, `⟳` running, `○` waiting, `✗` failed;
   - buttons in brackets, `[ Cancel ]`, at the side of the footer where they will stand;
   - numbers and names are examples: say so.
5. Draw another state only when what the user can do changes. For footer buttons that change by state, a small table (state → buttons) is clearer than more drawings.
6. After the drawing: the open decisions, numbered, each with a recommendation.

## Example (an illustration, not a real app)

```
 Import contacts
 [Progress]  Imported   Skipped   Failed
             └──────── disabled while it runs ────────┘

  ✓  Read the file                                              0:01
  ✓  Check the rows                      120 of 120 · 3 skipped 0:04
  ⟳  Save the contacts                   40 of 117              0:06
  ○  Build the search index

  Running… 0:11                                              [ Cancel ]
```

| State | Footer buttons |
|---|---|
| Running | `[ Cancel ]` |
| Finished | `[ Close ]` |
| Failed | `[ Retry ]` `[ Close ]` |

Open decisions: 1. Keep the finished steps visible after a failure? Recommended: yes, so the user sees where it stopped.

## After building

A mockup is not proof: show screenshots next to the reference element, and tell where the result differs from the drawing (for example a duration the app formats as `0m 14s` where the drawing says `0:14`).
