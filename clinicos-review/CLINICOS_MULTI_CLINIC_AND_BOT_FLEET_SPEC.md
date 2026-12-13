# Clinicos Multi-Clinic Platform and Bot Fleet Architecture

Status: Approved implementation direction; staged delivery. This document describes the target architecture and does not claim that multi-bot runtime is already implemented.

## 1. Product model

Clinicos is a multi-tenant SaaS platform. A platform owner manages the tenant fleet from the central Clinicos bot. A clinic owner manages only clinics to which they have an explicit membership. A clinic may have multiple doctors and, when needed, multiple clinic locations; each clinic location may connect one dedicated Telegram bot. A doctor may own or administer more than one clinic.

The existing `Default Clinic` remains in place and becomes a renameable tenant. Existing patient, appointment, lead, FAQ, follow-up, KPI, and staff data remain attached to its current clinic_id. No tenant migration may reassign or delete existing patient data implicitly.

## 2. Roles and authorization boundaries

- **Platform Owner**: identified by the configured platform-owner Telegram identity and a server-side platform role; can list and administer tenant metadata, bot connection state, subscription state, and operational health across clinics.
- **Clinic Owner**: can administer only clinics for which they hold an owner membership.
- **Doctor / Secretary / Staff**: permissions are scoped to a clinic membership and explicit role grants.
- **Patient**: belongs to a clinic context established by the bot identity and tenant routing, never by a client-supplied clinic_id.

Platform-wide access must not be implemented by treating every clinic owner as a global owner. A Platform Owner may perform controlled support actions, but access to patient-identifiable or medical data must be separately authorized, purpose-limited, and audit logged.

## 3. Tenant and bot data model

Introduce explicit platform-level records rather than overloading the existing clinic Staff row:

- `PlatformUser`: unique Telegram identity and platform role.
- `ClinicMembership`: user/staff membership, clinic_id, role, status, invitation metadata; supports one person across multiple clinics.
- `ClinicBot`: clinic_id, Telegram bot id, username, display name, encrypted token, encryption key version, webhook secret hash, status (pending/active/paused/revoked/error), last verified timestamp, last update timestamp, and non-secret diagnostics.
- `PlatformAuditLog`: actor, action, target type/id, clinic_id when relevant, timestamp, request correlation id, and redacted metadata.

The bot token must never be stored plaintext, returned by APIs, written to logs, included in exception messages, or sent to the browser after initial submission. Use authenticated encryption (Fernet or an equivalent reviewed AEAD construction) with a dedicated key supplied through Railway secrets, separate from the database. Support key rotation through a key version. Never reuse the Telegram token as an encryption key.

## 4. Safe bot connection flow

1. A clinic owner starts an authenticated connection flow from the Clinicos central bot / secure HTTPS Mini App.
2. The doctor creates their bot in Telegram BotFather and pastes the token into a password-type HTTPS form. Do not collect bot tokens through ordinary Telegram chat messages, where they become retained message content.
3. The backend validates the token using Telegram `getMe` before persisting anything. It verifies the returned bot identity and rejects a bot id already assigned to another clinic.
4. The backend encrypts the token and stores only ciphertext plus key version. The API response contains only bot username/id and connection status.
5. The bot is registered with the shared webhook gateway using a random opaque route identifier and Telegram's `secret_token` header validation. Do not put the bot token in webhook URLs.
6. A test update and outbound API check confirm the connection. The bot is marked active only after verification.
7. Revocation removes the webhook, disables delivery, marks the credential revoked, and records an audit event. Token rotation is a re-verify-and-replace operation with rollback-safe status transitions.

If the secure HTTPS input and encryption key are not configured, bot-token onboarding must remain disabled (fail closed).

## 5. Runtime architecture

- Keep the existing central Clinicos bot as the Platform Owner control plane.
- Add a dedicated multi-bot webhook gateway / worker for tenant bots. The gateway resolves the opaque route to one active ClinicBot record, validates Telegram's webhook secret header, and dispatches the update with the associated immutable clinic_id.
- All patient-facing domain services receive a trusted tenant context from the verified bot registry. They must not infer tenant identity from message text, username, or client-supplied identifiers.
- Use one shared database and shared Gemini-only AI orchestration layer. Each clinic has independent data, persona, approved knowledge, services, staff, and configuration.
- Use a queue/outbox or durable update receipt table for idempotent update processing. Deduplicate Telegram update_id per bot identity.
- Do not run multiple polling processes for the same bot token. The central bot and tenant bot fleet must have explicit, separate ownership of their Telegram identities.
- Webhook registration, token decryption, and outgoing Telegram API calls must be isolated in a small integration boundary. No token may enter generic logs or telemetry.

## 6. Central control plane

The central bot's **Clinics** menu should provide:
- Search/list clinics with status, owner, bot connection state, and summary counts.
- Select a clinic and open its management submenu.
- Read-only overview: patients, leads, appointments, follow-ups, pending FAQ, weekly KPIs, revenue records, bot health, and recent operational errors.
- Controlled actions: edit clinic profile, manage memberships, pause/resume bot, rotate/revoke bot token, and adjust enabled modules / subscription.
- All cross-tenant actions must validate Platform Owner authorization server-side and append an audit record.

A Platform Owner's central view must not impersonate a clinic staff member silently. Any delegated action must carry an explicit actor, target clinic, reason, and audit record.

## 7. Data isolation requirements

- Every tenant-owned query and mutation must be clinic-scoped.
- Add database constraints and indexes for tenant-scoped uniqueness where applicable.
- Prevent a Telegram bot identity from being attached to more than one clinic.
- Do not merge patients across clinics, even when phone numbers match.
- Cross-tenant reports must aggregate only explicitly approved, non-identifying metrics unless an audited support purpose authorizes more.
- Test cross-tenant access denial for every new Platform Admin endpoint and service.

## 8. Delivery plan

### Stage A — platform identity and registry foundation
- Add PlatformUser, ClinicMembership, ClinicBot, PlatformAuditLog models and forward migration.
- Keep existing Staff rows and Default Clinic compatible; add backfill / migration rules that do not alter patient ownership.
- Add token encryption/decryption service with key-version support and tests.
- Add Telegram getMe validation service with strict timeout, response validation, duplicate bot-id prevention, and redacted errors.
- Do not activate multi-bot delivery yet.

### Stage B — central clinic management
- Add Platform Owner-only clinic list/search/select and clinic overview.
- Add tenant-scoped service methods for dashboard summaries.
- Add audit logs for platform-level actions.
- Add tests for Platform Owner authorization and tenant isolation.

### Stage C — secure bot onboarding
- Add HTTPS Mini App form for bot token submission; token field must be password-type and never persisted in browser storage.
- Add authenticated API endpoint; only verified clinic owners / Platform Owner may connect a bot.
- Add verify, connect, pause, rotate, and revoke workflows.
- Do not accept bot tokens through normal chat text.

### Stage D — tenant bot runtime
- Implement shared webhook gateway and update routing by registered bot identity.
- Add per-bot secret validation, update deduplication, retry/outbox, health monitoring, and graceful revocation.
- Adapt existing patient handlers to accept a trusted bot/clinic context without global BOT_TOKEN assumptions.
- Verify one clinic's bot cannot access another clinic's records.

### Stage E — rollout
- Deploy only to isolated staging first.
- Use a separate staging bot token and test clinics with synthetic data.
- Run migrations and regression tests in staging; no production migration/deploy until a separately reviewed release and explicit user approval.

## 9. Non-goals and safety constraints

- BotFather bot creation cannot be automated by Clinicos; the doctor must create the bot and provide its token.
- No alternate AI provider is introduced. Google Gemini remains the sole runtime provider.
- No production migration or deployment is implied by this specification.
- Never ask a user to paste a live bot token into ChatGPT.
- Never expose token plaintext to the Platform Owner's dashboard; show bot username, bot id, status, and last verification only.
