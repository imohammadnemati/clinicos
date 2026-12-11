# Clinicos

Telegram-first AI assistant for aesthetic clinics. The current repository state is an MVP remediation branch, not a production-certified release.

## Current implemented scope

- Telegram patient intake and conversation handling
- Clinic-scoped patient identity through platform aliases
- Google Gemini as the sole runtime AI provider
- Medical-risk escalation to clinic staff
- Lead creation, scoring, and pipeline tracking
- Clinic-scoped knowledge/FAQ reuse
- Appointment request and staff confirmation workflow
- Staff roles and clinic-aware working-hours behavior
- Facial analysis using the MediaPipe Face Mesh API
- Sanitized facial-analysis output and optional PDF reporting
- Regression tests and GitHub Actions CI

Some product modules in the broader Clinicos vision (including the full Mini App, web/mobile clients, advanced reporting, A/B testing, and complete automation suite) are not represented as completed in this MVP scope.

## Runtime configuration

Required environment variables:

- `BOT_TOKEN`
- `OWNER_TELEGRAM_ID`
- `DATABASE_URL`
- `GEMINI_API_KEY`

Optional configuration includes:

- `GEMINI_MODEL` (default: `gemini-3.8-flash`)
- `GEMINI_MAX_TOKENS`
- `GEMINI_TEMPERATURE`
- `REDIS_URL`
- `PDF_REPORT_ENABLED`
- `TEST_DATABASE_URL` (optional; dedicated PostgreSQL URL for database integration tests)

Gemini is the only permitted runtime provider. The internal AI service abstraction is retained, but there is no alternate-provider routing or fallback. A missing Gemini API key disables AI initialization; configure the key before enabling AI features.

## Local verification

Install dependencies and run:

```bash
python -m pip install -r requirements.txt
python -m pip check
python -m compileall -q .
python -m pytest -q
```

## Continuous integration

The active workflow is `.github/workflows/ci.yml`. It runs on pull requests targeting `main` and pushes to `main`, using Python 3.11. It installs dependencies, runs `pip check`, compiles Python modules, and executes the test suite.

Latest verification for this remediation branch:

- GitHub Actions: [Run #48818942519](https://github.com/imohammadnemati/clinicos/actions/runs/48818942519) — success, using a PostgreSQL 18 service container.
- CI suite: **65 passed**, 1 non-blocking Python deprecation warning; no tests skipped.
- Railway staging: **65 passed**, 1 non-blocking Python deprecation warning.
- PostgreSQL integration tests use a unique temporary schema per test and drop it after each test. Coverage includes appointment lifecycle, tenant isolation, reminder delivery, no-show handling, and concurrent request/confirmation/reschedule/reminder operations.
- Appointment tests use a fake Telegram sender and mocked Gemini clients. Separate Railway smoke checks verified Telegram Bot API `getMe` and a live Gemini generation request (model `gemini-3.8-flash`, response `OK`); no patient messages were sent.

## Deployment notes

The repository includes Docker/Railway deployment configuration. Before deployment, configure the required environment variables and validate database connectivity, Telegram bot behavior, and live Gemini access in the target environment.

## Safety and tenancy

Patient identity and data access must remain scoped to a trusted clinic context. Cross-clinic identity resolution and appointment operations are intended to fail closed. Facial-analysis output is sanitized before persistence or delivery; it must not be treated as a diagnosis or as a substitute for clinician review.

A successful CI or staging run is regression evidence, not proof of production readiness. This repository does not yet include a versioned Alembic migration history; existing production schema upgrades, live external integrations, operational monitoring, backup/restore, and deployment hardening still require separate verification.
