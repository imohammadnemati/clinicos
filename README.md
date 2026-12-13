# Clinicos

Telegram-first AI assistant for aesthetic clinics. The current repository state is a hardened Phase 1 remediation branch; it is not yet a production-certified release.

## Implemented Phase 1 scope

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
- Appointment concurrency protections and retry-safe reminders
- Consent-gated follow-up task queue with clinic-scoped cancellation
- Policy-based follow-up generation from completed appointments and clinic follow-up windows
- Five-minute follow-up delivery worker with explicit-consent and latest-revocation checks
- Staff Telegram follow-up commands: `/followups`, `/cancel_followup <id>`
- Governed FAQ lifecycle: AI-generated candidates remain pending until doctor/owner approval
- Clinic-scoped FAQ review commands: `/faq_pending`, `/faq_approve <id>`, `/faq_reject <id>`
- Approved, unexpired, language-matched FAQ retrieval with dynamic pricing/availability excluded
- Versioned Alembic migration baseline
- Read-only Secretary Copilot briefing and seven-day Weekly Report from persisted KPIs
- Telegram-authenticated staff Mini App: clinic dashboard, follow-up queue, FAQ review, and weekly report
- PostgreSQL integration tests and GitHub Actions CI

## Multi-clinic platform foundation\n\nThe platform-level multi-clinic and tenant bot fleet architecture is documented in `clinicos-review/CLINICOS_MULTI_CLINIC_AND_BOT_FLEET_SPEC.md`. The initial registry foundation adds platform identities, multi-clinic memberships, encrypted bot credential records, platform audit logs, and a Platform Owner-only clinic directory/overview service. Tenant bot delivery is not active yet; secure onboarding and webhook fleet routing remain subsequent stages.\n\nBefore enabling bot credential onboarding, configure `TELEGRAM_BOT_TOKEN_ENCRYPTION_KEY` (or a versioned `TELEGRAM_BOT_TOKEN_ENCRYPTION_KEYS` JSON keyring) as a Railway secret. Never put bot tokens or encryption keys in source control, ordinary Telegram chat messages, logs, or browser storage.\n\n## Platform Owner clinic administration

The central bot exposes `/clinics` and a Platform Owner-only menu. It supports:
- Listing registered clinics with non-identifying aggregate counts and bot connection status.
- Selecting a clinic to inspect its aggregate operational overview.
- Creating a clinic with a unique subdomain and an initial owner membership.
- Auditing clinic creation and cross-tenant overview access.

The clinic owner membership is recorded in `ClinicMembership`; the current patient-facing bot runtime is not yet multi-bot aware. Newly created clinics therefore remain in a setup state until the secure bot onboarding and tenant webhook gateway stages are completed. The central overview intentionally does not expose patient records or images.


### Secure clinic bot connection (staged; webhook activation not yet enabled)

- A clinic owner can open the HTTPS Mini App with `/connect_bot <clinic_id>`; Platform Owners can also open it from a clinic's central overview.
- The Mini App accepts the bot token only in a password field and sends it via an authenticated HTTPS POST. It never writes the token to browser storage, URL parameters, or logs.
- The API verifies Telegram `getMe`, enforces Platform Owner or exact-clinic owner membership, encrypts the token and webhook secret with the dedicated Fernet key, and returns only the verified bot identity.
- Clinic owners can open the form with `/connect_bot <clinic_id>`; Platform Owners can also open it from the central clinic overview.
- Required Railway secret on the staff API service: `TELEGRAM_BOT_TOKEN_ENCRYPTION_KEY` (Fernet key). If absent, token registration fails closed.
- The bot remains `pending`; webhook registration and message processing are deliberately disabled until the tenant webhook gateway is implemented.

## Product scope still in progress

The broader Clinicos vision is larger than the current Phase 1 implementation. The staff Mini App is an initial operational slice, not a complete clinic-management interface. Full web/mobile clients, advanced reporting and analytics, follow-up retry/recovery and policy configuration UI, full secretary copilot workflows, A/B testing, and the complete multi-agent workflow remain in progress. Do not treat these roadmap items as finished features.

## Staff Telegram commands

Authorized clinic staff can use:

- `/followups` — list pending and failed follow-up tasks in their clinic.
- `/cancel_followup <id>` — cancel a pending follow-up in their clinic.
- `/faq_pending` — review AI-generated FAQ candidates.
- `/faq_approve <id>` and `/faq_reject <id>` — owner/doctor-only review actions.
- `/secretary_briefing` — read-only operational queue snapshot for authorized clinic staff.
- `/weekly_report` — seven-day KPI report with previous-period trends, available to owners/doctors.

AI-generated answers are not trusted knowledge until approved by an owner or doctor. FAQ matching is clinic- and language-scoped, uses conservative lexical similarity, and does not answer dynamic pricing or appointment-availability questions.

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
- `TEST_DATABASE_URL` (dedicated PostgreSQL URL for database integration tests)

Google Gemini is the only permitted runtime provider. The internal AI service abstraction is retained, with no alternate-provider routing or fallback. A missing Gemini API key disables AI initialization; configure the key before enabling AI features.

## Database migrations

Alembic owns schema evolution. Application initialization runs `alembic upgrade head`; it does not use `Base.metadata.create_all` as a production schema migration strategy.

The initial baseline supports clean database bootstrap and safely stamps an existing legacy schema without dropping or rewriting its existing data. Every future schema change must be delivered as an explicit forward migration. Before applying migrations to any production database, take and verify a restorable backup and review the migration against that exact schema.

## Local verification

Install dependencies and run:

```bash
python -m pip install -r requirements.txt
python -m pip check
python -m compileall -q .
python -m pytest -q
```

## Continuous integration

The active workflow is `.github/workflows/ci.yml`. It runs on pull requests targeting `main` and pushes to `main`, using Python 3.11 and PostgreSQL 18. It installs dependencies, runs `pip check`, compiles Python modules, and executes the full test suite.

Recorded verification:

- Phase 1 remediation baseline: GitHub Actions and the isolated Railway staging test runner each reported **67 passed**, with one non-blocking warning.
- Follow-up Engine + FAQ Intelligence + Secretary Copilot + Weekly Report backend: GitHub Actions run #103 passed **79 tests**, with one non-blocking Python deprecation warning.
- Staff Mini App + Telegram WebApp authentication: GitHub Actions run #111 passed **84 tests**, with one non-blocking Python deprecation warning.
- The latest CI run includes Python dependency checks, module compilation, SQLite migration/FAQ tests, and PostgreSQL integration tests using isolated temporary schemas.
- Earlier staging smoke checks verified Telegram Bot API `getMe` and live Gemini generation; no patient or staff messages were sent.
- CI and historical staging results are regression evidence, not production certification.

## Deployment notes and remaining production work

- The isolated Railway staging environment is separate from Production.
- Production database migration has not been performed. Connect the intended production database, take a verified backup, inspect its current schema, and plan the migration before deployment.
- Owner-command authorization still needs a controlled Telegram end-to-end test before starting the full bot.
- Operational monitoring, backup/restore drills, and final deployment hardening remain outstanding.
- CI and staging results are regression evidence, not production certification.

## Safety and tenancy

Patient identity and data access must remain scoped to a trusted clinic context. Cross-clinic identity resolution and appointment operations must fail closed. Facial-analysis output is sanitized before persistence or delivery; it is not a diagnosis and must not replace clinician review.

Medical Safety > Privacy > Authorization > Platform Policy > Domain Truth > Approved Knowledge > AI Reasoning > Commercial Optimization.

## Staff Mini App (Phase 1)

The first staff-facing Mini App slice is served by `staff_api.py` and `staff_dashboard.html`.
It provides clinic-scoped operational metrics, follow-up queue review/cancellation,
FAQ review, and weekly reporting. It authenticates every API request using Telegram
WebApp `initData` signature verification and a one-hour freshness window. The server
resolves the staff member, role, and clinic from the verified Telegram identity; the
client cannot submit a trusted role or clinic ID.

### Railway deployment

- Keep the Telegram bot process running with `python bot.py`.
- Run the staff API as a separate web process with `python staff_api.py` (the repository
  Procfile declares `web` and `worker` process types).
- Expose the web process over HTTPS and set `WEBAPP_URL` to its public HTTPS root URL.
- Re-deploy the bot after setting `WEBAPP_URL`; authorized owner, doctor, and secretary
  accounts can then open `/staff_app` in Telegram.
- The API uses the existing `BOT_TOKEN` to verify Telegram signatures and the existing
  `DATABASE_URL` for clinic membership. Do not expose `BOT_TOKEN` or send it to the browser.

The Mini App does not run database migrations. Apply reviewed migrations through the
normal deployment process before enabling it. This first UI slice is not a production
security certification; use HTTPS, restrict Railway access, and validate the deployed
service before onboarding real clinics.

## Tenant Telegram Webhook Gateway (staging implementation)

The tenant webhook ingress is implemented in `webhook_gateway.py` and is currently mounted at `POST /telegram/{opaque_route_id}` on the existing Staff API service. This avoids provisioning another Railway service while the staging workspace is at its resource limit. The module can also run as a separate aiohttp process later:

- Each registered clinic bot receives an opaque, random webhook route identifier; the route contains no Telegram bot token or clinic ID.
- Only a bot whose registry status is `active` can deliver updates. Newly registered bots remain `pending`.
- Every request must include Telegram's `X-Telegram-Bot-Api-Secret-Token` header. The secret is decrypted only inside the gateway and compared in constant time; neither secrets nor update bodies are logged.
- Valid updates are durably stored with the clinic ID resolved from the server-side bot registry. A unique constraint on (clinic_bot_id, update_id) makes Telegram retries idempotent.
- The gateway acknowledges only after the receipt transaction commits. Duplicate updates receive a successful duplicate acknowledgement.
- The gateway commits each authenticated update before acknowledgement, then schedules immediate best-effort processing. `tenant_update_worker.py` decrypts only the active tenant bot credential at runtime, accepts private-chat text updates, and invokes the existing patient agent with the clinic ID resolved from the receipt. Group chats, unsupported update types, and unsupported commands are marked ignored. Failed processing is recorded for manual review; expired five-minute processing leases are recoverable after a process restart. A low-frequency ten-minute recovery loop avoids continuous database polling on the free Neon compute.

Run the integrated API with the existing Staff API process. For isolated local testing, `python webhook_gateway.py` exposes `GET /health` and `POST /telegram/{opaque_route_id}`. Do not point a real bot's webhook at this route until the update consumer and end-to-end clinic-isolation checks are deployed.
