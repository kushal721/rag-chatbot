# Contributing

This is a solo project built with an AI coding agent, run like a team project: every change goes through an issue, a branch, a pull request and green CI.

## Workflow

1. **Issue first.** Every piece of work has a GitHub issue using a template (feature / bug / task), linked to requirement IDs (FR-x / NFR-x) and assigned to a milestone.
2. **Branch** from `main`: `feat/<issue#>-short-name`, `fix/<issue#>-...`, `docs/<issue#>-...`, `chore/...`, `ci/...`.
3. **Build** with the AI agent using `AGENTS.md` (see `docs/ai-workflow.md`). Read and understand every line before committing.
4. **Check locally:**
   ```bash
   ruff check . && ruff format --check . && mypy app && pytest -q
   ```
5. **Commit** with Conventional Commits:
   ```
   feat: add SC-3 live-data check (#14)
   fix: keep tables intact when chunking (#7)
   test: cover placeholder with missing live field (#15)
   docs: document /chat response shape
   refactor: move RRF into retrieval module
   chore: pin dependencies
   ci: cache pip in CI
   ```
6. **Pull request** using the template; body includes `Closes #<issue>`. Update `CHANGELOG.md` under *Unreleased* and any affected docs.
7. **Merge** only when CI is green. Squash-merge; delete the branch.
8. **Release** at the end of each milestone: move *Unreleased* to a version in `CHANGELOG.md`, tag `vX.Y.Z`, create a GitHub release.

## Labels

| Label | Use |
|---|---|
| `type:feature` `type:bug` `type:task` `type:docs` | What kind of work |
| `area:pipeline` `area:ingest` `area:livedata` `area:admin` `area:web` `area:reports` `area:db` `area:ci` | Where |
| `priority:must` `priority:should` `priority:could` | From requirements |
| `good-first-ai-task` | Small, well-specified; safe to hand to the agent in one go |
| `blocked` | Waiting on something (e.g. template approval) |

## Definition of done

- [ ] Acceptance criteria in the issue are met
- [ ] Tests added/updated; all checks pass locally and in CI
- [ ] No secrets, real personal data or debug prints committed
- [ ] Docs, `.env.example` and `CHANGELOG.md` updated if affected
- [ ] I can explain every line of the change

## Versioning

Semantic Versioning. `0.x` until v1.0 (portfolio release). Milestones map to versions: v0.1 Foundation, v0.2 Knowledge, v0.3 Answer engine, v0.4 Admin, v0.5 Reports, v1.0 Portfolio.

## Prompt, model and threshold changes

These change behaviour without changing much code. Every such PR includes before/after evaluation numbers (correct, wrong, calibration) and a history entry in `docs/prompts/answer-prompt.md`. A PR that raises the wrong-answer rate is not merged.
