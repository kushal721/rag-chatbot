# Working with the AI agent (Antigravity)

How to build this project with an AI coding agent while working like a professional: issue → branch → small change → tests → PR → green CI → merge.

The agent reads `AGENTS.md` at the repo root automatically at the start of each session. Keep it up to date: when you correct the agent twice about the same thing, add a rule there.

## 0. One-time setup

1. Create an empty GitHub repo `rag-chatbot` (public). Clone it and copy these files in (including the hidden `.github/`, `.env.example` and `.gitignore`). Commit: `docs: add project documentation and rules`. CI will fail on this first commit because there is no code yet — issue #1 makes it green.
2. Open the folder in Antigravity.
3. Install the GitHub CLI and run `gh auth login` so the agent can create issues and PRs from the terminal (it will ask before running commands).
4. Create milestones and labels, then the issues from `docs/backlog.md` — prompt below.

## 1. Kick-off prompt (first session)

```
Read AGENTS.md, docs/requirements.md, docs/answer-pipeline.md, docs/architecture.md, docs/live-data.md, docs/accuracy-reports.md, docs/api.md and docs/backlog.md.
Then:
1. Summarise the project in 5 bullets and list anything unclear or contradictory in the docs.
2. Using the GitHub CLI, create milestones (v0.1 Foundation, v0.2 Knowledge, v0.3 Answer engine,
   v0.4 Admin, v0.5 Reports, v1.0 Portfolio) and the labels listed in docs/backlog.md.
3. Create issues #1–#34 from docs/backlog.md in order, with their title, labels, milestone and
   acceptance criteria as the body. Show me the commands before running them.
Do not write application code yet.
```

## 2. Per-issue prompt (every task)

```
Work on issue #<N>. Read the issue (gh issue view <N>), AGENTS.md and the docs sections it links.
1. Create branch <type>/<N>-<short-name> from an up-to-date main.
2. Give me a short plan: files to change, functions, tests. Wait for my OK.
3. Implement in small commits (Conventional Commits, reference #<N>). Write tests first for logic.
4. Run: ruff check . && ruff format --check . && mypy app && pytest -q  — fix until green.
5. Update docs, .env.example and CHANGELOG.md (Unreleased) if affected.
6. Push and open a PR with the template, "Closes #<N>". Tell me the CI result.
```

## 3. Review prompt (before you merge)

```
Review the diff of this PR against AGENTS.md and the acceptance criteria of issue #<N>.
List: bugs, missing tests, rule violations (secrets, confidence/drafts leaking to public responses,
safety checks that could raise confidence, prices not from live data, SQL outside app/repo/,
naive datetimes), and anything I should understand better. Do not change code.
```

Then read the diff yourself. If you can't explain a line, ask the agent to explain it — clients and interviewers will ask you.

## 4. Fix-CI prompt

```
CI failed on this branch. Run the same checks locally, show me the failing output,
explain the cause in one paragraph, then fix it without disabling any check.
```

## 5. Good habits

- One issue per session where possible; start a fresh session for a new issue so context stays clean.
- Keep issues small (≤ ~300 lines changed). Split big ones.
- Never paste real keys into the chat. Put them in `.env` yourself.
- After each milestone: release (changelog + tag), and update the portfolio/README with progress.
- If the agent wants to change the stack, schema, thresholds' meaning or the confidence gate, it must write an ADR first.
- After any prompt, model or threshold change, run the evaluation (`eval.yml` or locally) and compare with the previous run before merging.
- Commit the docs updates the agent makes; stale docs mislead the next session.
