# Security

## Reporting a problem

Please don't open a public issue for security problems. Email **bhattakushal1@gmail.com** with steps to reproduce. I'll reply within a few days.

## How this project handles security and privacy

- **Secrets** only in environment variables (Render, GitHub Actions secrets, local `.env`); `.env` and service-account files are git-ignored. Exposed keys are rotated (`docs/runbook.md`).
- **Hidden internals:** public endpoints never return confidence scores, draft answers, safety-check results, logs or admin data.
- **Admin and internal endpoints** require a signed expiring admin token or the cron secret.
- **Untrusted content:** document text, verified answers and user questions are treated as data. The prompt forbids following instructions inside them, and evaluation includes prompt-injection cases.
- **Uploads:** PDF/MD/TXT only, size-limited, parsed in memory, never executed.
- **Privacy:** emails and phone numbers are masked before storage; raw question logs are deleted after `LOG_RETENTION_DAYS`; the chat shows a privacy notice; demo data is fictional; no analytics or trackers.
- **Database:** parameterised SQL only.
- **Dependencies:** pinned; Dependabot enabled.

## Supported versions

Only the latest `main` is maintained.
