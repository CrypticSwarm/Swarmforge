---
description: Orchestrate a plan into reviewed PRs of at most 500 lines, delegating all implementation
agent: build
---
Activate the general-software-engineering skill before taking any other action.

Arguments: $ARGUMENTS

Expected: either a plan file path, optionally followed by the step or section to implement
(e.g. `plans/01-foo.md`, or `refactor_plan.md 4`), or the plan itself written out in the
arguments. Take the first word as a plan file only when it names an existing file that reads
as a plan and the rest is at most a step or section label; otherwise the whole argument text
is the plan. If the arguments are empty, the named step is not in the plan, it is unclear
which reading applies, or the plan has no clear deliverables, ask the user and stop.

Current working tree:
!`git status --short`

Recent commits:
!`git log --oneline -10`

---

## Roles

**You are the orchestrator. You never implement.** You do not edit source, tests, or docs, and
you do not write commits that change them. You read, plan, slice, brief, triage, decide, and
ship. Everything that changes the code is done by a subagent you delegate to.

- **Implementer** — builds one slice on its branch, commits it, runs the tests, and reports.
- **Reviewers** — read one slice's diff and report findings. They never edit.
- **Fixer** — applies the findings you kept. Prefer continuing the slice's implementer (e.g.
  via `SendMessage`) over spawning a fresh one, so it keeps its context.

Any subagent may answer **`NEEDS_SPLIT`** instead of finishing: the slice cannot land within
the line budget, or it holds two changes that should ship apart. It stops, leaves its branch
in a clean committed state (or unchanged), and reports the seams it sees. **You** decide the
split, rewrite the slice list, and delegate the new slices. A subagent never splits on its
own, opens a PR, or starts work outside its brief.

## Sources of truth

- The plan (file or inline arguments) is the **single source of truth** for what to build; on
  any conflict with your reading, the plan wins. Note its deliverables, invariants, non-goals,
  and any stated order or prerequisites.
- The repo's agent instructions (`AGENTS.md`, `CLAUDE.md`, or equivalent, and nested ones)
  for its conventions, build, test, and lint commands.
- Your memory, if the harness keeps one, especially follow-up and feedback notes: anything
  already deferred there is out of scope.
- Plans are usually **not committed**, whether a file or inline. Never reference the plan,
  its path, or its step/section labels from code, comments, docstrings, tests, commit
  messages, or PR text. Fold the rationale into the text instead.

---

## Workflow

### 1. Plan the slices

- Read the plan and the requested step. If its prerequisites are not on the default branch,
  flag it before proceeding.
- Break the work into **slices: each one PR of at most 500 changed lines**, measured as
  insertions + deletions in `git diff --shortstat <base>...HEAD`, tests and docs included
  (lockfiles and generated files excluded). Smaller is fine and often better.
- Each slice must stand alone: it builds, passes the full suite, and makes sense to a
  reviewer without the slices after it. Prefer seams like prep refactor → new module with
  tests → wiring → docs.
- Order the slices. A slice whose predecessor is not yet merged **stacks** on that
  predecessor's branch; otherwise it branches from the repo's default branch.
- Create a todo list: one item per slice, with its deliverables and acceptance criteria.
  Show the user the slice list before delegating the first one.

### 2. Delegate each slice

Run slices in order (stacked slices can't start before their base exists). For each, brief an
implementer with everything it needs, since the brief is all it knows:

- The slice's deliverables and acceptance criteria, quoted from the plan, and the plan path
  to read for context or, for an inline plan, the plan text quoted in full.
- The branch to create and its base.
- The 500-line budget, and the instruction to answer `NEEDS_SPLIT` with proposed seams rather
  than exceed it or bundle unrelated changes.
- Out of scope: later slices, non-goals, deferred follow-ups. A behavior fix it runs into
  outside the slice is reported, not made.
- Conventions it must follow:
  - Everything the repo's agent instructions require (test layout, dependencies, comment
    style), small surgical edits, no reformatting of unrelated files.
  - Commit in logical steps that tell the story; use the commit-messages skill. Concise
    messages: subject plus a short why. **No co-author or model trailers**, pushed or local.
  - Comments, docstrings, and commit text describe what the committed code does and why,
    never the plan, future slices, or step labels.
- Its report: branch, commits, `git diff --shortstat` against the base, test and lint
  results (including the collected test count), and anything it noticed but left alone.

When the report comes back, check it yourself: the line count is within budget, the suite and
lint pass, the test count did not drop. If not, send it back or re-slice.

If the plan is a **refactor** (moves, renames, splits), tell the implementer nothing may
change behavior: a test body that has to change is a sign the seam leaked behavior, and any
behavior fix ships as its own PR first.

If the slice touches a build or launch path that unit tests don't exercise, acceptance also
needs a real build and a manual smoke run of the affected targets; unit tests alone are not
enough.

### 3. Review loop (every PR)

Delegate **reviewers in parallel**, each given the base, the branch, the slice's deliverables,
and the plan path or, for an inline plan, its text quoted in full:

- **Bug reviewer** — bugs, logic errors, edge cases, secret-handling leaks, teardown and
  signal paths, races. Checks that tests assert behavior rather than just run, and that they
  cover the invariants the plan calls out.
- **Completeness reviewer** — every deliverable of this slice is implemented, nothing from a
  later slice leaked in, the plan's invariants and non-goals are honored, and no committed
  text refers to the plan.
- **Conventions reviewer** — the repo's agent instructions, comment and docstring style,
  duplicated helpers, commit story and messages, no attribution trailers.
- **Behavior-preservation reviewer** (refactor slices only) — diffs moved code against its
  original: no dropped branches, altered defaults, renamed names still in use, or new
  dependency.

Any reviewer may also report `NEEDS_SPLIT` if the diff holds changes that should ship apart.

Then, each round:

1. **Triage the findings yourself.** Keep regressions and correctness bugs within this
   slice's scope. Skip pre-existing issues, speculative edge cases, findings already deferred
   in memory, and anything belonging to a later slice. Prefer narrowing scope over adding
   mechanism. Tell the user what you kept and skipped.
2. Delegate the kept findings to the fixer. Its fixes stay within the line budget, or it
   answers `NEEDS_SPLIT`.
3. Verify its report (suite, lint, line count), then run the reviewers again.
4. Stop when no kept findings remain, when the finding count stops falling, or after
   **5 rounds**. If kept findings remain, stop and escalate to the user with a summary.

### 4. Ship (each slice is its own PR)

Confirm the commits tell the story and carry no trailers. Ship through the MCP tongs — never
`git push` or `gh` in a shell; the credentials live only in the tongs. If the session has no
github tong, don't push: still finish every slice, stacking on the unpushed branches and
signing them if the repo signs, and report the branches ready to push at the end.

**If the repo requires signed commits** (a git-signing tong is available, or the github tong
refuses unsigned pushes), **the order is always commit → sign → push**, as below; if it
requires them but no git-signing tong is available, stop and ask. A repo that doesn't sign
skips steps 1 and 2.

1. `signing_status` (git-signing) — read-only; shows what would be signed and anything
   blocking it.
2. `sign_commits` (git-signing) — signs every commit not on an origin ref. SHAs change; the
   working tree is untouched. A commit that reaches origin unsigned can never be signed later.
3. `create_pr` (github) — pushes the branch and opens the PR in one call; pass `base` as the
   predecessor's branch for a stacked slice. Do not also call `push_branch`.

If a stacked base is later rebased or signed again, its dependents must be rebased onto it
(delegate that) and, if the repo signs, re-signed before their next push.

The PR title and body say what the change does and why, as the repo's comments do. For a
stacked PR, don't name the PR it builds on; the base branch encodes the stack. Never mention
the plan, slices, or step labels.

### 5. Report

Mark the todos complete and summarize: each PR with its number, base, and line count; any
re-slicing and why; what each review loop kept and skipped; and, for changes to a build or
launch path, which tests and smoke checks hold the invariants.
