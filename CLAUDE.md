# CLAUDE.md

This file orients Claude Code (claude.ai/code) sessions to this repository.
Read this first; for deeper detail follow the links in §11.

**Open work lives in [待辦清單.md](./待辦清單.md)** (repo root) — check it at the
start of a session and tick items off as they are done.

## Project at a glance

AI scheduling backend for Taiwan healthcare / long-term-care facilities.
Django 5 + DRF + Google OR-Tools (CP-SAT) + Celery + Postgres + Redis,
deployed on Railway. Two phases of new feature work landed in May 2026
(commits `99ce0ca` → `ecbf089`) — see §10 below for what each PR added.

Product framing (updated 2026-07-10): the user works on **one roster** and
can (a) hand-edit it — drag/drop, manual edits, live compliance check, Excel
export; (b) press **AI auto-schedule** to let the solver fill it from
preferences (then keep editing); (c) press **generate compliant version** to
derive a minimally-changed labour-law-compliant copy to export/check. "A/B
schedule" is just how we explain (b)/(c); see "Product concept" under §
Schedule Versioning. Under the hood these are three modes of one solver:
full AI generate, AI gap-fill, and derive-legal — all metered (Phase 2).
Phase 1 added the dual-schedule (legal A vs actual B) storage model, per-cell
compliance violations, the drift objective for derive-legal, and the
team-constraint compiler. Phase 2 added the REST CRUD around consent and team
constraints, the metered billing primitives, and shift-pattern preferences.

### Frontend repo (separate)

The frontend lives in a **separate sibling repo**, not in this one:
`/Users/sam/Desktop/scheduling-frontend` (Vite + React + TypeScript +
Tailwind, package name `scheduling-app`).

Local run (both halves):

```bash
# Backend (this repo) — SQLite + Token auth, no Postgres/Redis needed for runserver
venv/bin/python manage.py runserver 8000

# Frontend (separate repo) — Vite dev server on :3000
cd /Users/sam/Desktop/scheduling-frontend && npm run dev
```

The frontend calls `/api` and Vite proxies it to `http://localhost:8000`
(see `vite.config.ts`; override with `VITE_PROXY_TARGET`). Open
http://localhost:3000. Local dev login is `admin` / `admin123` via
`POST /api/auth/login/` (Token auth, configured in
`config/settings/development.py`).

## Commands

```bash
# Install dependencies (local dev)
pip install -r requirements/development.txt

# Run database migrations
python manage.py migrate

# Start dev server
python manage.py runserver

# Start Celery worker (required for async AI scheduling)
celery -A config worker -l info

# Seed demo data
python manage.py seed_data

# Run all tests (uses SQLite in-memory, no PostgreSQL needed)
pytest

# Run a single test file
pytest tests/test_phase2_integration.py

# Run a single test class or function
pytest tests/test_phase1_compliance.py::TestPerCellViolationShape
pytest tests/test_phase2_billing_wired.py::TestGenerateBillingCapEnforcement::test_blocks_when_cap_would_be_exceeded

# Run with Docker Compose
docker-compose up -d
docker-compose exec web python manage.py migrate
docker-compose logs -f web
```

**Settings module selection:**
- Development: `config.settings.development` (default via `manage.py`)
- Testing: `config.settings.testing` (auto-selected by `pytest.ini`)
- Production: `config.settings.production`

Tests use `DJANGO_SETTINGS_MODULE=config.settings.testing` (set in `pytest.ini`), which swaps PostgreSQL for SQLite in-memory and replaces Firebase auth with Token/Session auth.

## Architecture

### App Structure

All business logic lives under `apps/`:

| App | Responsibility |
|-----|---------------|
| `accounts` | Custom User model, Firebase JWT auth, roles (admin/manager/supervisor/employee) |
| `organizations` | Organization + Branch hierarchy (all data is org-scoped) |
| `employees` | Profiles, contracts, certifications, availability/time-slots, **EmployeeTag** (PR1), **EmployeeDataConsent** (PR1), **sensitive attrs** (gender / birth_date / height / weight, PR1) |
| `shifts` | ShiftTemplate (type catalogue only since 2026-10-31; headcount lives in the per-version shift plan), ShiftRule, ShiftEmployeePriority, **TeamConstraint** (PR1 schema, PR4 compiler, PR6 REST CRUD), StaffingRequirement (deprecated 2026-10-31) |
| `schedules` | ScheduleVersion (with **`derived_from`** self FK, PR1), Schedule rows, ScheduleChange, **ScheduleVersionShiftPlan** (2026-10-31: per-day per-shift headcount, the only staffing source; service `shift_plan.py`). Endpoints: `check-compliance/` (PR2), `derive-legal/` (PR3), `shift-plan/` family, `replacement-candidates/` (2026-11-30, service `replacement.py`) |
| `attendance` | Clock-in/out, anomaly detection |
| `overtime` | OvertimeRecord, OvertimeRule, pay multiplier calculation |
| `compliance` | **Per-cell `Violation` dataclass** (PR2), `check_schedule_violations()` pure function, ComplianceCheck history, **OrgComplianceSettings** soft/hard rule config (PR11). Endpoint: `/api/compliance/settings/` |
| `ai_engine` | ORToolsProvider (single provider parameterised by mode), **team_constraint_compiler.py** (PR4), Celery task. Endpoint: `POST /api/ai/schedule/generate/` (unified) |
| `audit` | AuditLog model, middleware + signals that log all model writes |
| **`billing`** | **Phase 2 metered billing + Phase 3 alerts**. Models: BillingRateConfig, OrgBillingSettings, BillingPeriod, UsageRecord, PaymentMethod (mock), **BillingAlert** (PR12 dedupe). Pure helpers: `estimate_tokens`, `record_usage`, `would_exceed_cap`. Task: `scan_billing_thresholds` (hourly beat). Endpoints: `/api/billing/{rates,usage,settings,estimate}/` |

### Authentication

Every request must carry `Authorization: Bearer <firebase-id-token>` (Google
login) or `Authorization: Token <drf-token>` (email/password accounts —
production keeps `TokenAuthentication` after Firebase). Self-registration
(2026-10-22): `POST /api/auth/register/send-code/` emails a 6-digit code
(any mailbox; SMTP configured by `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD`
env — Gmail app password expected; without them the console backend logs
the mail and `send-code` works but nothing is delivered), then
`POST /api/auth/register/` creates a manager with no organization.
Rate limits live in `apps/accounts/registration.py`. Which account an email
belongs to (verified holders win, 2026-12-25) is decided in
`apps/accounts/identity.py`. `FirebaseAuthentication` (`apps/accounts/authentication.py`) verifies the JWT, then `get_or_create`s a local `User` whose `username` is set to `firebase_uid`. Tests bypass this entirely — they use DRF `TokenAuthentication` and create users directly.

### Permission Hierarchy

`IsAdmin > IsManager > IsSupervisor > IsEmployeeOrAbove` — defined in `apps/accounts/permissions.py`. Most write endpoints require `IsSupervisor` or `IsManager`. All endpoints filter querysets to the requesting user's `organization` (and `branch` when set) unless the user is a superuser.

**Self-action exception**: `POST/DELETE /api/employees/employees/{id}/data-consent/` enforces self-action — even superusers get 403. The endpoint sits under `IsAuthenticated` so the consenting employee can reach it.

### AI Scheduling Engine (single provider, parameterised)

`apps/ai_engine/providers/base.py` defines the `BaseScheduleProvider` interface. The active provider is resolved at runtime from `settings.AI_SCHEDULE_PROVIDER` (defaults to `ORToolsProvider`).

`ScheduleRequest` switches drive behaviour — there is **one engine**, not three:

| Field | Effect |
|---|---|
| `seed` | List of `{employee_id, date, shift_id}` — the B grid for repair/gap-fill |
| `minimize_drift_from_seed` | True ⇒ drift objective fires (PR3); changes are minimised against seed and weighted by time-decay |
| `enforce_labor_law` | True (or drift mode) ⇒ labour-law rules become hard constraints |
| `team_constraints` | List of TeamConstraint dicts compiled into CP-SAT clauses (PR4) |
| `time_decay_n` | Linear decay window for drift weighting; default 14 |

The view maps frontend buttons:
- **Full generate** → no seed
- **AI gap-fill** → partial seed + minimize_drift_from_seed
- **Derive A** → full seed + minimize_drift_from_seed + enforce_labor_law

Soft objective weights (high → low): fairness 10, team-constraint soft slack 15-per-unit, max_extra_shifts overcap 20, required-hours under 5 / over 2, employee shift preferences 5–0, preferred time slots 3, drift `drift_weight × time_weight` (default `drift_weight=10`), **shift pattern preference 2** (PR9, tie-breaker only). **2026-10-31**: rest-quota overcap 8/day (monthly pay only), holiday-work penalty prefer 0 / allow 3 / avoid 6 per holiday day (forbid is hard), consenting employee's 6th weekly day 2 (non-consenting stays hard ≤5). Holidays reach the solver via `constraints['holidays']`; `apply_rest_quota=False` turns the quota off (derive-legal does).

For async generation (`run_async: true`), the view delegates to the `generate_schedule_task` Celery task and returns `202 Accepted` with a `task_id`. The task carries a `_billing` side-channel so it records UsageRecord after solving; the cap check still happens synchronously in the view.

### Compliance Engine (per-cell)

`apps/compliance/engine.py` exposes two entry points (PR2):

- `check_schedule_violations(version, rules=None) → List[Violation]` — pure function, no DB writes. Used by `POST /api/schedules/versions/{id}/check-compliance/`.
- `ComplianceEngine.check_schedule_compliance(version, rules=None) → ComplianceCheck` — persists a row for audit.

Each `Violation` is pinned to a single trigger cell `(employee_pk, schedule_date, shift_template_id)` with the rest of the offending window in `related_dates`. Trigger-cell selection per rule:

| Rule | Trigger cell |
|---|---|
| `min_rest_hours` | the *next* shift (started too early) |
| `max_consecutive_days` | the first day past the limit (`max_days + 1` th) |
| `max_weekly_hours` | the last shift of the offending ISO week |
| `max_daily_hours` | the last shift of the offending day |

Cross-midnight rest intervals are calculated with `datetime.combine()` + subtraction. `min_rest_hours` is `float` so fractional caps (9.75 h) work. Legacy keys (`type`, `rest_hours`, …) coexist with the new per-cell keys on `ComplianceCheck.violations` for backward compatibility.

### Product concept: one working roster + two AI actions (updated 2026-07-10)

**"A/B schedule" is just explanatory language, not two roster entities the user juggles.** In product terms there is **one working roster** the user edits, plus three capabilities on top of it:

1. **Manual scheduling** — drag-and-drop, hand edits, live per-cell compliance check, Excel export. Always available; this is the roster the user actually works on.
2. **AI auto-schedule** (button; backend = `full generate` / gap-fill) — let the solver fill the roster using preference/priority settings. After it runs, the user can still drag/edit/compliance-check freely. This is "the B roster, plus a let-AI-do-it button".
3. **Generate compliant version** (button; backend = `derive-legal` drift mode) — from the *current* roster, force-produce a **minimally-changed labour-law-compliant** roster to export/compare in Excel. This is the "A" idea: same roster, one press → a compliant sibling.

So A and B are not two independently-maintained versions; they are the same roster seen through "edit it / AI-fill it / derive a compliant copy". The **Excel export** is expected on both the working roster and the derived compliant version.

### Schedule Versioning (backend mechanics)

The concept above is still backed by `ScheduleVersion`, which has a `version_type` (`legal` / `actual`) and a status workflow (`draft → published → approved → archived`):

- `actual` — the working roster the user edits (may violate labour law). Source of truth. (the "B" idea)
- `legal` — a compliant roster derived from an `actual` one (`ScheduleVersion.derived_from` self FK, PR1). (the "A" idea — the derive-legal output)

The three solver modes in the request table above map to the three product actions; the dual `version_type` is how a derived compliant copy is stored/compared against its source, not a mode the user must think in.

The `approve` action uses an atomic `filter(status='draft').update(...)` to prevent race-condition double-approvals. The `compare` endpoint diffs two versions by `(employee_id, schedule_date, shift_template_id)` — the **cell-identity triple** used throughout the system.

### Data consent boundary (PDPA)

`Employee.sensitive_attributes_for_solver()` is the **single trust boundary** for sensitive employee data. `SENSITIVE_FIELDS = (gender, birth_date, height_cm, weight_kg)`. Without an active `EmployeeDataConsent` row, the method returns all-None — the team-constraint compiler then cannot match those fields against the employee. Non-sensitive attrs (tags, certifications, shift_pattern_preference) bypass the gate.

The view layer wraps this in `_employee_attributes_for_solver(emp)`. Every solver path goes through that helper. New code touching sensitive fields for solver purposes must route through it.

### Metered Billing (Phase 2)

`apps/billing/` is the unique Phase 2 app. Models:

- `BillingRateConfig` — admin-tunable flat-fee per `billing_mode`. History preserved by `effective_from`; latest row wins.
- `OrgBillingSettings` — per-org `monthly_cap_tokens`, `alert_threshold_pct`, `is_billing_enabled` kill switch.
- `BillingPeriod` — org × YYYY-MM with denormalised `total_tokens` (bumped under `select_for_update`).
- `UsageRecord` — one row per AI call. Pre-debit: created even on INFEASIBLE / error.
- `PaymentMethod` — mock today; Stripe schema fields ready for Phase 3.

Per-call flow on `/api/ai/schedule/generate/` and `/api/schedules/versions/{B}/derive-legal/`:

1. Classify billing_mode (`generate` / `fill_gaps` / `derive_legal`).
2. If `consume_token`, pre-flight `would_exceed_cap()` → 402 if blocked (or if `is_billing_enabled=false`).
3. Run solver.
4. If `consume_token`, `record_usage()` → atomic period total bump + UsageRecord row. Response carries `metadata.billing.tokens_charged` and `period_usage_after`.

Pricing per migration `0002_seed_default_rates`: generate=10, fill_gaps=5, derive_legal=3 (admin-editable).

### Audit Logging

`AuditLogMiddleware` sets the current request in thread-local storage. `apps/audit/signals.py` listens to `post_save`/`post_delete` on all models and writes `AuditLog` rows. Failures are logged via `logger.error(...)` (not silently swallowed). Audit is disabled in the test settings via `AUDIT_DISABLED = True`. UsageRecord (billing app) is an independent audit-grade trail of every AI call.

## Key Conventions

- **Decimal arithmetic**: All monetary and hour calculations stay in `Decimal` — never cast to `float` for intermediate arithmetic.
- **Atomic updates**: Use `queryset.filter(...).update(...)` instead of read-then-save for status transitions to avoid race conditions.
- **Data isolation**: All querysets in non-superuser contexts must filter by `request.user.organization`. Missing filter = security bug. Use the helpers in `apps/accounts/permissions.py`, never a hand-rolled `if user.organization:` (that pattern leaked everything to organization-less accounts): `scope_to_user_org(queryset, user, lookup)` in `get_queryset()`, and `OwnOrgWriteMixin` (+ `org_bound_fields`) or `check_same_org(user, field=obj)` on create/update so foreign keys cannot point into another organization. `tests/test_org_isolation_audit.py` walks every GET route automatically; add new create endpoints to its `_cross_org_posts()`.
- **Cell identity**: Use the `(employee_id, schedule_date, shift_template_id)` triple, not `Schedule.id`. Phase 1 endpoints all key off this.
- **Consent gate**: Sensitive employee attrs enter the solver only via `_employee_attributes_for_solver`. Don't read `Employee.gender / birth_date / height_cm / weight_kg` directly in solver-feeding code.
- **Pre-debit billing**: Failed AI calls still incur a charge. `consume_token=false` exists for dry runs.
- **Time zone**: `Asia/Taipei` (UTC+8). Always use `django.utils.timezone` utilities, not bare `datetime.now()`.
- **Commit messages**: English (convention adopted 2026-05-24).
- **Frontend integration docs**: When changing any API contract, update the relevant `docs/PHASE_{N}_FRONTEND_GUIDE.md`.

## Phase 1 / Phase 2 commit map

Quick reference for "which commit introduced X":

| Commit | What it did |
|---|---|
| `99ce0ca` | PR1: Schema — sensitive employee attrs, EmployeeTag, EmployeeDataConsent, TeamConstraint, ScheduleVersion.derived_from |
| `6960079` | PR2: Per-cell `Violation`, `/check-compliance/` endpoint |
| `3b21f3e` | PR3: Drift mode + labour-law hard constraints + `/derive-legal/` endpoint |
| `df951a3` | PR4: Team-constraint compiler + unified `/generate/` API + consent invariant landed |
| `c3948fc` | PR5: Phase 1 frontend guide |
| `4eb4524` | PR6: REST CRUD for EmployeeDataConsent + TeamConstraint |
| `edec68e` | PR7: Metered billing schema + estimate/usage/settings API |
| `b43a48b` | PR8: Wire metered billing into generate + derive-legal (cap + post-debit) |
| `23676e6` | PR9: shift_pattern_preference soft constraints (alternating / consecutive) |
| `f6bee07` | PR10: Phase 2 frontend guide |
| `ecbf089` | Integration / cross-PR boundary test suite (9 cases) |
| `4b9848d` | docs: ARCHITECTURE.md + BUSINESS_FLOWS.md + refreshed CLAUDE.md |
| `7e73b42` | PR11 (Phase 3): soft vs hard labour-law rule severity + OrgComplianceSettings |
| `f1933ce` | PR12 (Phase 3): monthly usage threshold alerts (Celery beat, console email) |
| 2026-12-25 | **Employee credentials optional** (PM 2026-12-21: username `1` already taken by another org; deployed 2026-12-26, merged to `main`): on employee create `user.username` / `password` / `email` may be omitted — the backend generates an internal `emp-<12 consonants>` username (`generate_internal_username()`, no digits so number searches cannot hit it; `?search=` skips it) and sets an unusable password; on update a missing/blank `username` means unchanged; email uniqueness is case-insensitive and only checked when the value changes. `update_profile` makes `username` / `email` read-only (email drives Google auto-binding and was unverified); `UserSerializer` checks email uniqueness. Step D (`email_verified`, verified-only Google binding, DB unique constraint) is planned, not built. `tests/test_employee_account_optional.py`, `docs/FRONTEND_TODO_2026-12-25_EMPLOYEE_ACCOUNT.md` |
| 2026-12-25 (2) | **Verified emails win** (step D of the same plan; deployed 2026-12-26 as Railway `d066e805`, merged to `main`): `User.email_verified` (migration accounts.0004 with backfill; set by email-code registration and Google provisioning/binding, cleared when the employee form or `/api/auth/users/` changes the email, admin-only otherwise). Rule lives in `apps/accounts/identity.py`: Google login binds only a verified, unbound holder; an unverified holder gives the email up when the owner registers or signs in with Google; `register` / `send-code` answer 409 only for verified holders. Unique index `uniq_user_email_ci` on `lower(email)`, blank excluded (accounts.0005 — **skips the index and warns instead of failing when existing data has duplicates**, because production migrates at boot; `manage.py ensure_email_unique` adds it later). `manage.py email_identity_report` is the read-only check (production: no duplicates, index present). A username set on someone's behalf (employee form, `/api/auth/users/`) may not contain `@` — self-registered accounts use the email as username. `tests/test_email_identity.py`; the doc is now the web developer handoff, with a verified reference patch in `docs/patches/` |
| 2026-11-30 (2) | **Tenant isolation hardening** (found while fixing the organization-less-account leak): 8 list endpoints used `if user.organization:` and showed every org's rows to a freshly self-registered manager; `PATCH /auth/users/update_profile/` accepted `organization` (any account could join any org); ~12 create endpoints accepted foreign-org FKs; AI `generate` trusted `organization_id`; `user_id` on employee create could adopt (then delete) another org's account. Fixed with `scope_to_user_org` / `OwnOrgWriteMixin` / `check_same_org`; profile `organization`/`branch`/`is_active` read-only; branch writes need manager; managers cannot grant `admin` or `is_staff`. `tests/test_org_isolation_audit.py`, `docs/FRONTEND_TODO_2026-11-30_ORG_ISOLATION.md`. Not fixed: Certification and LaborLawRule are global catalogues any manager can edit |
| 2026-11-30 | **Replacement candidates** (PM 2026-11-29「換班推薦人選」): `GET /api/schedules/versions/{id}/replacement-candidates/` (`?schedule=` to swap a cell's employee, or `?date=&shift_template=` to add one) ranks who can take a shift — pure read, no tokens. Service `apps/schedules/replacement.py`; labour-law verdict comes from the compliance engine re-run with unsaved hypothetical rows (`violations_for_schedules()` split out of `check_schedule_violations()`), plus certs / leave / blocked slots / time overlap / other signed-off versions. Team constraints are **not** evaluated. `docs/FRONTEND_TODO_2026-11-30_REPLACEMENT_CANDIDATES.md` |
| 2026-11-28 | **Org isolation for attendance / anomalies / overtime** (was: any supervisor could read, edit and delete other orgs' rows): `scope_to_user_org()` + `is_supervisor_or_above()` in `apps/accounts/permissions.py` (an org-less account sees nothing — never "no filter"); `AttendanceViewSet`, `AnomalyRecordViewSet`, `OvertimeRuleViewSet` scoped, cross-org FK references on write ⇒ 400; `POST /api/overtime/records/calculate/` is org-scoped (404) and idempotent (repeat call ⇒ 200 with the existing records, no duplicate). `docs/FRONTEND_TODO_2026-11-28.md` |
| 2026-11-23 | **Employee create defaults `organization` to the caller's org** when the field is omitted (frontend form labels it 選填; caller without an org ⇒ 400 on `organization`); `GET …/availability/` with no config returns a **body-less 204** (it used to carry JSON, which broke OkHttp and the Vite proxy). Frontend `da70d57` (hire-date field) verified; follow-ups in `docs/FRONTEND_TODO_2026-11-23.md` |
| 2026-11-16 | **Employee list in natural order of employee number** (PM: `1, 10, 11, 2` → `1, 2, 3, 10, 11`): `apps/employees/ordering.py` (`natural_key`, `sort_employees_naturally`); `EmployeeViewSet.list` sorts in Python before paginating unless `?ordering=` is given; rest-quota employees use the same order. `docs/FRONTEND_TODO_2026-11-16.md` |
| 2026-11-10 | **Employee number unique per organization** (was globally unique — a new org could not reuse `1`): `Employee.employee_id` drops `unique=True`, constraint `uniq_employee_id_per_org` (migration employees.0006), serializer checks it in `validate()` with the error on `employee_id`; `hire_date` before 1950-01-01 ⇒ 400 (ROC year typed into a date input arrives as year 0110). Production SMTP configured the same day (sender `smartscheduling.noreply@gmail.com`, Railway env). `docs/FRONTEND_TODO_2026-11-10.md` |
| 2026-10-31 (2) | **Per-version daily shift plan** (`ScheduleVersionShiftPlan`, `ScheduleVersion.shift_plan_template`, migration schedules.0007 with one-time backfill from org rules + `min_staff_count`): shift templates no longer carry headcount (API drops `min_staff_count`); the plan is the only headcount source for OR-Tools / LLM / derive-legal / coverage (`constraints['staffing_mode']='explicit'`: unplanned (date, shift) ⇒ not scheduled); no plan ⇒ `400 shift_plan_required`; endpoints `/api/schedules/versions/{id}/shift-plan/` (+ `day/`, `apply-template/`, `copy-from/`), service `apps/schedules/shift_plan.py`; period auto-extension fills new days from the weekday template; `StaffingRequirement` deprecated (endpoints kept, no longer read). `docs/FRONTEND_TODO_2026-10-31_SHIFT_PLAN.md` |
| 2026-10-31 | **Rest-day consent + holiday preference + period rest quota**: `EmployeeAvailability.rest_day_work_ok` / `holiday_work` (forbid/allow/prefer/avoid); solver §36 split into 例假 hard (≤6) + 休息日 (6th day only for consenting employees, soft cost 2); holidays fed to solver/LLM/derive-legal; `apps/ai_engine/rest_quota.py` (monthly-pay work-day cap = days − weekly rest − holidays, soft 8); `GET /api/ai/schedule/rest-quota/`; compliance `holiday_work_refused` hard; `docs/FRONTEND_TODO_2026-10-31.md` |
| 2026-10-26 | Manager-created/edited attendance recomputes `actual_hours` + anomalies (`AttendanceViewSet._recompute`); staffing-requirement `organization` defaults to the caller's org for superusers too; `manage.py send_test_email` for SMTP verification; `docs/FRONTEND_TODO_2026-10-26.md` (holiday `makeup` = 補假日, not 補班日) |
| 2026-10-22 | 一例一休 into solver/LLM/compliance (`weekly_rest_days`), **StaffingRequirement** (`apps/shifts/staffing.py`, `/api/shifts/staffing-requirements/`, `coverage` in check-compliance), **email-code self registration** (`apps/accounts/registration.py`, `/api/auth/register/…`, SMTP via env), built-in TW national holidays 2026–2027 (`apps/compliance/tw_holidays.py`, `/api/compliance/holidays/calendar/`) |

Total test count: **720 passing + 1 SQLite-skipped** (2026-12-26).

Phase boundaries: Phase 1 = PR1-5, Phase 2 = PR6-10 + integration tests,
Phase 3 = PR11-13. Stripe payment + labour-law RAG are deferred to Phase 4
(see [docs/BUSINESS_FLOWS.md](./docs/BUSINESS_FLOWS.md) §9).

## Where to read next

Three docs sit alongside this file:

| Doc | Audience | Read when |
|---|---|---|
| [docs/SYSTEM_MAP.md](./docs/SYSTEM_MAP.md) (中文, Mermaid) | Everyone | **Start here for the big picture** — one-page map of frontend / Android / backend / DB / AI, the Railway launch chain, tech stack with versions and LOC share |
| [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) | Engineers, ops | You need the system topology, layered constraints, billing pipeline detail, or the deployment story |
| [docs/BUSINESS_FLOWS.md](./docs/BUSINESS_FLOWS.md) (中文) | PM, sales, customer IT | You need the "why" — what does the customer actually do, what are the business rules, how does the consent / billing flow look from a user's perspective |
| [docs/FEATURE_STATUS.md](./docs/FEATURE_STATUS.md) (中文) | New maintainers, PM, handoff | Feature maturity map: primary vs secondary vs **scaffolding-only (mock/hook for Phase 4)** vs not-built. Read this before demoing so you don't mistake a mock (PaymentMethod, console email) for a finished feature |
| [docs/FRONTEND_API.md](./docs/FRONTEND_API.md) | Frontend engineers | **Flat API reference** — auth, conventions, every endpoint's request/response shape. No architecture. Start here for "what do I call and what comes back" |
| [docs/PHASE_1_FRONTEND_GUIDE.md](./docs/PHASE_1_FRONTEND_GUIDE.md), [PHASE_2](./docs/PHASE_2_FRONTEND_GUIDE.md) & [PHASE_3](./docs/PHASE_3_FRONTEND_GUIDE.md) | Frontend engineers | Per-phase context + UX recommendations behind the API |
| [docs/adr/ADR-0001-deployment-platform.md](./docs/adr/ADR-0001-deployment-platform.md) | Anyone touching deploy | Why Railway, what the trade-offs are |
| [docs/deployment-plan.md](./docs/deployment-plan.md) | Anyone deploying | Step-by-step deploy sequence with security/observability checklists |

Plus the [memory directory](/Users/sam/.claude/projects/-Users-sam-Desktop-scheduling-api/memory/) carries Claude-specific project notes (decisions, conventions, why-we-did-it-this-way) across sessions.
