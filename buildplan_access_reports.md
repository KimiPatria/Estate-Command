# Build plan: role-based access, report page fix, report templates in the chat

Status: Parts A and B BUILT 2026-11-18, Part C BUILT 2026-11-19 (build log below). Part D (written commentary) is **postponed** until Pak Ismail confirms (user, 2026-11-19). Estate Command (`/command`, `gis_router.py`) is out of scope, except that its routes get an admin-only gate (Part B.4).

## Build log

**Part C: saved reports in the chat (built 2026-11-19).**
- `chat_reports.py` is the whole of it, in the conversation layer. `chat_router` calls `chat_reports.route()` before the intent router, and `offer()` after the router says "data". **No model call** on any report path.
- **Matching deviates from C.1:** no Chroma collection. Published templates (name, description, example questions) are embedded in memory with `retrieval._embed` and rebuilt when the (id, version) list changes. That rules out the two-server Chroma collision and needs no rebuild-on-publish hook.
  - The score per text is 0.55 × cosine + 0.45 × word overlap. The embedding model is English-only (bge-small-en), so the overlap is what carries the Indonesian example questions: "absensi karyawan bulan lalu" ranked Harvest above Attendance on cosine alone.
  - Thresholds, measured on the 12 seeds and the 238 distinct questions in `query_history.db`:
    - STRONG 0.85: a card without the user asking for a report.
    - NEAR 0.75: ask back on a data question. 0.70 offered Workforce summary for "how many employees are men and women?".
    - ASKED 0.55: the message says report / laporan / rekap.
    - MARGIN 0.08: closer than that, a pick list.
  - At these thresholds none of the 238 stored real questions and none of the 42 existing golden questions are captured or offered.
- Routes:
  - `report`: a card, a pick list, the list, or a result.
  - `report_offer`: the ask-back, with two buttons: "Run the saved report “X”" / "Write a new query". A card shown without the user asking also offers "Write a new query"; it answers the original question through the normal pipeline.
  - "What reports are there?" / "daftar laporan" lists them. A report request with no fitting template ("a report of fertiliser usage") goes to the normal pipeline, not the list.
- The card shows period chips (from the latest data), date inputs and the account's estates as chips. A period or estate written in the message ("… bulan lalu") is set on the card already.
  - Run is a structured `ChatRequest.action` (`run_template`). The page shows it as a message, e.g. "Run “Harvest by division” · May 2026 · K3".
  - Runs use `reports.run_template`: bound period, account scope, published templates of the selected database only. The answer is one line (name · period · estates · rows) plus Excel and CSV links to `/chat/report-export`. Chat users can't open `/report`, so the chat has its own export, which shares `reports.export_file` with the report page.
  - The table opens first; the chart comes from `chat_charts` heuristics, with no model call.
- Follow-ups on a result run it again, with no model call: "same for K3", "change to March", "last 3 months", "bulan lalu", "year to date", "for 2025", "all estates". The estate and period carry over. "Chart that" charts it. A longer message naming data ("total harvest in K3 by month in 2025") is a new question.
- Stored turns keep `meta.template` (id, version, period, estates) and `meta.report` (the card), so a reopened chat shows the cards and results again.
- Golden: `tpl_001`–`tpl_006` pass 6/6. `run_golden_chat.py` now signs in (a throwaway admin in a temp account store), which Part B had broken. `expect_route` accepts `"!report"`.
- Tests:
  - `test_chat_templates.py` (38): matching, routing, offer buttons, periods, re-runs, chat end to end with fake SQL, scope, drafts, the other database, period-less templates, export.
  - `command_static/test/chat_reports.mjs` (15, browser): card, run, Excel, re-run, chart, list, reopen.
  - The chat suites pass (513).
- Part D's summary of a result is not built (postponed).

**Part B: accounts, roles, estate scope (built 2026-11-18).**
- `access.py` holds everything about sign-in: `users`, `sessions` and `audit` in `access.db` (gitignored). Passwords use stdlib scrypt; the cookie `epms_session` is HttpOnly and SameSite=Lax, and Secure over https or with `ACCESS_COOKIE_SECURE=1`. Sessions end after 12 h idle or 30 days. Sign-in is rate-limited (5 failures per name+address, 20 per address, in 15 min). There is a CLI: `python -m access create-admin|create-user|set-password|list`.
- Roles map to permissions: `chat`, `forecast`, `forecast.team`, `report.build`, `admin`. **Admins always have every estate**, because the forecasting team's pages are not scoped.
- `AccessMiddleware` (pure ASGI) checks `access.RULES` before any route runs. A page request from a signed-out visitor gets a 303 to `/login?next=`; an API call gets 401. A signed-in account without the permission gets a 403, as an HTML page or as JSON. A path no rule matches is admin-only. `test_every_route_has_an_explicit_rule` walks all ~190 routes, including FastAPI 0.139's wrapped routers. Calls to chat, report runs, forecast data, admin and auth are written to the `audit` table.
- `access_router.py` serves `/login`, `/logout`, `/auth/login|logout`, `/me`, `/admin/users` and its API. `access_static/` holds the login page, the user admin page, `access.css` and `session.js`. `session.js` is on every page: it hides links the account can't open and adds the account control (name, role, estates, Users for admins, Sign out); in the chat that control sits at the bottom of the sidebar.
- Estate scope is one list of codes per account (BA, K3, EA, EB, EC, P1, P2), and each subsystem filters by code.
  - Chat on live: `_scope` keeps only the account's engines.
  - Chat on staging: **`sql_scope.restrict_staging` rewrites the SQL with sqlglot**, so every estate-keyed table is read as `(SELECT * FROM dbo.X WHERE <key> IN (...)) AS alias`. Tables it doesn't know, other schemas and SQL it can't parse are refused for scoped accounts. This replaced the planned lint, because it can't be bypassed by the model. Keys: OPH by WERKS; FDN, BLK, DIV and EST by ESTNR; ATD, EMP, MEM, GWO and OVT by PRFNR. OVT moved to PRFNR after checking: 469 OVT rows have no WERKS, but every row has PRFNR.
  - It was checked on 64 real staging queries (golden references plus the stored examples). With every estate allowed, the results were identical in all 64. Limited to EC, 178 estate values came back and none was another estate.
  - The chat refuses a named estate outside the account ("Your account doesn't include BA"), offers only the account's estates in the clarify question, and marks a database with none of them as unavailable in `/chat/databases`.
- The forecast route in the chat needs the `forecast` permission. `forecast_router.scoped_payload` refuses another estate (403). For a scoped account it replaces the group view with the account's first estate (`scope.group_allowed = false`, `served_estate`) and drops other estates' tiles. The outlook page hides the "All estates" chip then, and the server no longer embeds the K3 payload in the page for scoped accounts. `chat_forecast.scope` reports denied estates in its NOTES.
- Chat sessions have an `owner`. Accounts list and open only their own chats; admins can open any chat and list their own plus the ones from before accounts. Sending a message into someone else's session returns 404.
- CORS is closed: no origin unless one is listed in `ACCESS_ALLOWED_ORIGINS`.
- For the dev server and its browser tests, `ACCESS_DEV_AUTOLOGIN=<username>` signs in local requests that have no session as that user. **Never set it behind a proxy on the same host.**
- Tests: `test_access.py` (69: rules, role matrix, middleware, sign-in, expiry, rate limit, user admin, last-admin guard, chat ownership, SQL rewrite, chat/forecast scope). `conftest.py` points the account store at a temp file, and `access_testing.sign_in` signs a TestClient in. `test_navigation.py` now signs in.

**Part A: report page (built 2026-11-18).**
- `reports.py` is the template store (`reports.db`, gitignored; one row per version). Templates bind `CAST(:date_from AS DATE)`, `:date_to` and `:date_to_next`; there is no string substitution, and a date that isn't exactly `YYYY-MM-DD` is refused. **Deviation:** a template may also have no period (block inventory, employee directory). A half period is an error.
- Periods are resolved against the latest data (staging: `MAX(BUDAT)`; live: the latest `oph_created_date` of the account's estates), never against today: latest full month, last 3 full months, year to date.
- Building: `/report/generate` uses the chat's `generate_and_run` for a concrete sample period with literal dates, then `reports.parametrize` swaps exactly those dates for the parameters and lists any other date literal it kept. This replaced the planned "write bound parameters" prompt, because the chat path runs and checks the query as it is.
- Publish gate: a safe read-only query that uses both ends of the period (or none), the schema check and the source's lint, runs on two periods (latest month and last 3 months), and the same columns both times.
- Runs are limited to the account's estates and narrowed to the estates picked: on live by engines, on staging by the same SQL rewrite. Capped at 5,000 rows. Export as CSV (with BOM) or Excel (openpyxl).
- `report_router.py` was rewritten. `/run-saved` (SQL from the browser), `/preset`, `/normalize-template`, `/migrate-templates` and `/run-template` are gone.
- `report_static/report.html` was rebuilt on the chat theme (`theme.css` and `theme.js`, Database chip) with three tabs: Build, Templates, Run.
- `report_seed.py --publish` seeds 12 templates: 6 live and 6 staging, all passing the gate. Problems found in the old presets:
  - The block inventory summed text `BHA` from SAP's ZEPMS table.
  - `m_block` keeps history: BA has 255 rows for 251 current blocks.
  - "active" meant `employee_status = 'A'`, which neither live database has, so it was always 0.
  - `t_abw` is empty on both live databases, so that preset was dropped.
  - Live job types are codes (HV, FW, ...), so the "harvesters" count was always 0; it was dropped rather than guessed.
- `migrate_old_templates.py --apply` turns the 8 non-scratch old templates into **drafts** (the two "temp" rows are skipped, and the old table is left as it is). All 8 break a data rule (`oph_approved_date` for harvest dates; one also has no deleted-row guard and a leftover `{{YEAR}}`), and the finding is written into each draft's description. The publish gate blocks them until they are fixed.
- The chat's SQL writer caps answers with `TOP 100` / `LIMIT 100`. The builder removes that cap, and says so, unless the question asks for a ranking ("top 10 blocks").
- Browser check: `command_static/test/access_reports.mjs` (25 checks: sign-in, user admin, templates, live and staging runs, Excel, Build, and an EC-only forecast viewer and a K3-only chat user). Run it as `ADMIN_PASSWORD=... node test/access_reports.mjs http://127.0.0.1:8001 [shots] [--build]`, against a server without `ACCESS_DEV_AUTOLOGIN`. It passed on 2026-11-18.
- Known and unrelated: `test_forecast_bands.py::test_staging_ec_band_is_measured_on_the_current_regime` pins EC's band to 14.5/22.9/28.5, and the current forecast run gives 10.3/11.4/13.5. The rest of the suite passes (802).
- Tests: `test_report_templates.py` (27: parametrize, binding, checks, versions, periods, scoped runs, publish gate, HTTP API with CSV/Excel, the removed endpoints, the migration, and the seeds on both real databases).

Meeting notes, in short:
1. Role-based access. Admin sees everything. Most users get the chat only. Report admins only build templates. The forecast view is for C-level, estate managers and GMs.
2. Report admins build reports on the report page and save them as templates: SQL with interchangeable dates. The chat can call a template, so a user asking for that report picks it and chooses the dates. Reports are lists (tables), not prose. Whether they need written text is for **Pak Ismail** to decide. One idea is a Claude-style report writer that queries the database, but it uses a lot of tokens.
3. Fix the report page. It has not been maintained for months.

Decisions made 2026-11-18:
- Sign-in uses **app accounts**: username and password stored in the app, with an admin page to manage them. SSO can replace this later behind the same interface.
- The **forecast role** gets the chat plus the plain-language `/forecast` outlook. The analyst page, compare, model health and the lab stay admin-only.
- **Each user has a list of allowed estates.** Chat SQL, forecasts and templates run only on those estates. C-level and GMs get all estates.
- Ordinary users reach **templates only through the chat**. The report page is for report admins and admins.

Build order: Part A (fix the report page) → Part B (accounts and roles) → Part C (templates in the chat) → Part D (written reports, waiting on Pak Ismail). Part A comes first because it was asked for directly, and the new template format it brings in is what Part C runs. Part C needs Part B's estate scope.

---

## What is broken today (checked 2026-11-18 against the running server)

| # | Finding | Where |
|---|---|---|
| 1 | Free-text "Generate" fails. "total bunches per block last month" returns the generic "cannot find the required data" message. The page still uses the old pipeline (`retrieve_tables` → `llm.call_llm` → `extract_sql`), without the chat's `generate_and_run` (schema check, lint, retry) or its default period, so "last month" (October 2026) finds no data. *Corrected 2026-11-18: this plan first said the cause was Groq. It isn't: `LLM_PROVIDER=bedrock`, so `call_llm` already goes to Nova; `/health`'s "unavailable" is about the unused Groq model toggle.* | `report_router.py` `/generate` |
| 2 | Saving a template runs `call_normalization_llm`, an extra LLM pass that rewrites the SQL into placeholders after the fact. | `/normalize-template`, `/migrate-templates` |
| 3 | The "Block Inventory by Maturity State" preset errors on BA and K3 (`sum(character varying)`). `BHA` is stored as text. | `_PRESETS["general"]` |
| 4 | Every date-range preset returns 0 rows. They use "the last N days up to today", but the data ends months before today. The chat solved this with a default period based on the latest data. | `/preset` |
| 5 | Live estates only. There is no database chip and no staging support, which breaks the dual-source rule. | `config.engine` / `ESTATES` used directly |
| 6 | Dates are put into template SQL by string replacement (`sql.replace("{{DATE_FROM}}", req.date_from)`), and `date_from` is not checked. That is an injection risk. | `/run-template` |
| 7 | `/report/run-saved` runs any SQL the browser sends; the only check is that it is a SELECT. Once roles exist this is a hole. | `/run-saved` |
| 8 | The template store holds 10 rows from May to July 2026, including "temp", "temp 2", near-duplicates and full questions used as names. No row has an owner, description, database, parameter list or status. | `query_history.db` `saved_templates` |
| 9 | The page is the old 62 KB single file with its own styling, not the chat's look (`theme.css`). | `report_static/report.html` |
| 10 | There is no login anywhere. Chat sessions (`chat_sessions`) have no owner, so every user would see everyone's history. CORS is `*`. | `dashboard_server.py`, `chat_history.py` |

---

## Part A: rebuild the report page (report builder)

Audience: report admins and admins. The output is published templates.

### A.1 One way to make SQL

- `/report/generate` calls the chat's `generate_and_run`, with the same schema check, lint, retry and `data_sources` switch. The Groq `call_llm` path and `call_normalization_llm` are removed from the report code.
- The SQL prompt for report building tells the model to write **bound parameters**: `:date_from`, `:date_to`, and optionally `:granularity`. A second "normalize" LLM pass is then not needed.
- If the model hard-codes dates anyway, a code step (no LLM) rewrites literal date bounds on the detected date column into `:date_from` / `:date_to`. The admin confirms the change in the UI.
- The page has the database chip (Live estates / Staging), like the chat and forecast pages. A template belongs to one database, because the tables differ between them.

### A.2 Template format (new table `report_templates`, in a new `reports.db`)

| Field | Notes |
|---|---|
| `id`, `version` | Editing a template makes a new version. Old versions are kept for runs that point at them. |
| `name` | Short, unique per database. |
| `description` | One or two sentences on what the report answers. The chat matches questions against it. |
| `example_questions` | 2 to 5 phrasings in English and Indonesian ("produksi per blok bulan lalu"). Also used for matching. |
| `source` | `live` or `staging`. |
| `sql` | Uses bound parameters only. |
| `params` | JSON: `date_from`/`date_to` (required), `granularity` (optional: day, week or month), `estates` (always supplied from the user's scope, never typed in). |
| `columns` | Display labels and units for each output column. |
| `default_period` | `latest_month`, `latest_3_months` or `ytd`, resolved against the latest data date, never against today. |
| `status` | `draft` or `published`. Only published templates reach the chat. |
| `owner`, `created_at`, `updated_at`, `published_at` | |

- Runs bind parameters (`text(sql)` with `params`). There is no string substitution anywhere.
- Granularity is the one value that cannot be bound inside `DATE_TRUNC`. It is checked against `{day, week, month}` and then placed into the SQL as a literal.
- Publishing is blocked until three checks pass:
  1. The SQL validates.
  2. The SQL has `:date_from` and `:date_to`.
  3. It runs without error on two different periods, and both runs return the same columns.

### A.3 Page layout (chat theme, `theme.css` copy plus the drift test)

Three tabs:
1. **Build.** Write a question → see the SQL (editable, re-validated on change) → preview table → name, description, example questions, column labels → Save draft / Publish.
2. **Templates.** A list filtered by database and status. Each template can be renamed, edited (which makes a new version), unpublished, deleted (soft delete) or duplicated to the other database (the SQL is regenerated, not copied).
3. **Run.** Pick a template, a period (quick chips: Latest month, Last 3 months, YTD, Custom) and estates (limited to the user's scope). The result is a table with CSV and Excel export and print.

The panel copy follows the house rule: a short label, a question subtitle, then the data, with no method prose.

### A.4 Presets and old templates

- The three hardcoded presets become seeded templates on both databases. The `BHA` cast is fixed (`NULLIF(b."BHA",'')::numeric`), and the staging versions are rewritten for the staging tables. `/report/preset` and `_PRESETS` are deleted.
- The 10 old rows: a one-off script `migrate_old_templates.py` lists them, deletes "temp" and "temp 2", re-runs the rest through A.1 into drafts, and leaves them for a report admin to review. Nothing is auto-published.
- `/report/run-saved` (raw SQL from the browser) and `/report/migrate-templates` (localStorage leftovers) are removed.

### A.5 Tests

- `test_report_templates.py`:
  - Parameter binding, including an injection string in `date_from` that is rejected.
  - Granularity allow-list.
  - The publish gate.
  - Versioning.
  - Default period resolved against the latest data date.
  - Preset seeds run on both databases.
- `report_page.mjs` (browser): build → save → publish → run → export, on both databases.

Size: about 3 days.

---

## Part B: accounts, roles, estate scope

### B.1 Roles

| Role | Who | Pages |
|---|---|---|
| `admin` | the team | everything: chat, report builder, all forecast pages, model health, lab, evals, dashboard, user admin, `/command` |
| `report_admin` | report builders | report builder and chat (assumed, see open questions) |
| `forecast_viewer` | C-level, GMs, estate managers | chat and `/forecast` (outlook) |
| `chat_user` | most users | chat |

Permissions are named (`chat`, `report.build`, `forecast.outlook`, `forecast.analyst`, `admin.users`, …) and roles map to sets of them. Adding a role later changes one table.

### B.2 Storage and sign-in (`access.py`, new `access.db`)

- `users`: `id`, `username`, `display_name`, `password_hash`, `role`, `estates` (a JSON list per source, or `"*"`), `active`, `created_at`, `last_login`.
- Password hashing uses stdlib `hashlib.scrypt` with a per-user salt, so no new dependency.
- `sessions`: a random token whose hash is stored. The cookie is HttpOnly and `SameSite=Lax`, and `Secure` when served over https. Sessions expire after 12 hours idle.
- Login attempts are rate-limited per username and IP.
- `/login` and `/logout` pages. `/admin/users` (admin only) can create users, set a role and estates, reset a password and deactivate a user.
- First admin: `python -m access create-admin <username>`.
- `access.py` is the only place that knows how sign-in works, so SSO (Entra ID) can replace it later without touching the routes.

### B.3 Enforcement

- One route-to-permission map in `access.py`. A FastAPI dependency `require("perm")` applies it.
  - Page routes redirect to `/login?next=…` when signed out, and show a 403 page when signed in without the permission.
  - API routes return 401 or 403 JSON.
- **Completeness test:** every route in `app.routes` must appear in the map or on an explicit public list (`/login`, `/health`, static assets). A new route that nobody classified fails the test. There are about 114 API routes plus the pages today.
- Static mounts stay public. They hold only HTML, JS and CSS; the data comes from gated APIs. The page routes are what get gated.
- `/me` returns the username, role, permissions, estates and sources. Every page's nav shows only the links the user is allowed. The chat sidebar's Report and Forecast links are hidden when not allowed.
- Chat sessions get an `owner` column. Users see and open only their own sessions; admins can open any. Existing sessions are assigned to the first admin.
- CORS is narrowed from `*` to the app's own origin.
- Every chat question, template run and forecast read is logged with the user id.

### B.4 Estate scope

- **Chat, live databases:** `_resolve_scope` / `_scope` intersect with the user's estates. A named estate outside the scope gets a plain reply ("You don't have access to EB") and no SQL runs. Live estates are separate engines, so the scope is a choice of engines and cannot be bypassed.
- **Chat, staging:** every estate is in one database, and the scope is a `WHERE` the model has to write. For a restricted user:
  1. The scope is stated in the prompt.
  2. A lint rule rejects SQL in which a scoped fact table has no estate predicate limited to the allowed codes. The query is retried once, and then refused.
  3. The result rows' estate column is checked after the run.
  
  This is the riskiest item in the plan. If the lint can't be made reliable, the fallback is per-estate views or a per-user SQL Server login with row-level security, which needs the DB owner.
- **Forecast:** the estate picker lists only allowed estates. `page_payload` returns 403 for other estates. The staging group view is hidden for users who don't have every estate. `chat_forecast` uses the same check.
- **Templates:** `estates` is always the user's scope, intersected with any estates the user picked.
- `/command` and `gis_router` get an admin-only gate at the route level. Nothing inside them changes.

### B.5 Tests

- `test_access.py`:
  - Route-map completeness.
  - A role × route matrix of expected statuses.
  - Login, logout, expiry and rate limit.
  - Session ownership.
  - Estate scope on chat (live and staging), forecast and templates.
- Golden chat: run the existing set as an admin, which should be unchanged, and add scoped cases (`acc_001`…) for an estate-manager account on both databases.
- Existing browser suites log in first (a test admin seeded by the test setup).

Size: about 4 days, of which the staging scope lint is about 1.

---

## Part C: templates in the chat

The aim, from the meeting: a user asks for a report, the chat offers the saved template, the user picks dates, and the result shows up with no SQL generation at all. This sits in the conversation layer, not in the model pipeline (the same rule as ask-back and the follow-up buttons).

### C.1 Matching, not one tool per template

Each template is **not** handed to the model as a separate tool. That would make the prompt grow with every template and break the prompt cache. Instead:

- A Chroma collection `report_templates_<source>` holds the name, description and example questions of each published template. It is rebuilt on publish. The collection name is distinct per server, because of the known Chroma collision.
- `chat_intent.py` gets a seventh route, `report`, detected in code first:
  - The message says "report", "laporan", "template" or "rekap".
  - Or a template matches above a high similarity threshold.
- A good but not exact match on the data route becomes an ask-back: "There's a saved report **Production per block**. Run that, or should I write a new query?" with two buttons.

### C.2 The flow

1. **Match.** One template → a card with the name, description, a period picker (chips for Latest month, Last 3 months, YTD, Custom with two date inputs; the default is the template's `default_period`) and a Run button. Several templates → a short pick list. "What reports are there?" → the list of published templates for the current database.
2. **Run.** Parameters are bound, the run is scoped to the user's estates, and it uses the chat's normal executor. The result is drawn as a table with the chart button and CSV export. **No LLM call** is needed to run it.
3. **Answer text.** By default only a one-line header: the template name, period and estates. A short summary of the result (using the existing `_derived_facts` and `audit_figures`) waits on Part D's decision.
4. **Follow-ups.** "Same for EB", "change to March" and "chart that" re-run the template with new parameters and no model call. Other follow-ups carry the result into context as usual.

The turn is stored with `meta.template = {id, version, params, estates}`, so a session reopens with the same report.

### C.3 Tests

- `test_chat_templates.py`:
  - Matching thresholds.
  - Route edge cases: "laporan produksi bulan lalu" goes to the template; "what was production last month" stays on data unless a template matches strongly.
  - Parameter carry on follow-ups.
  - Scope.
- Golden cases `tpl_001`… with `expect_route: report` on both databases. Check through the chat CDP driver.

Size: about 3 days.

---

## Part D: written reports (waiting on Pak Ismail)

Nothing here is built until Pak Ismail answers. Parts A to C deliver reports as lists and tables, which is what the meeting said reports are today.

Options, from cheapest to most expensive (all on Nova; tokens to be measured in a trial):

| Option | What it is | Token cost per report |
|---|---|---|
| D1: lists only | Parts A to C as built. | 0 to run |
| D2: template plus short summary | The template's result goes through `_derived_facts`, then one Nova Lite call writes 3 to 5 sentences, checked by `audit_figures`. A multi-section template (several SQL sections) gets one summary for the whole report. | low: one call of about 2 to 4k input tokens |
| D3: open report writer | The "Claude-style" idea: an agent plans sections, writes and runs several queries, and composes a document. | high: several SQL generations plus composition, roughly 10× to 30× D2, with slower answers and more room for wrong figures |

Recommendation: if Pak Ismail wants text, build **D2** first. It keeps the figures fixed by the template, so the prose can't invent numbers. Try D3 only if D2 isn't enough, and run a capped trial with a cost measurement first, as was done for the research agent.

Questions for Pak Ismail:
1. Do report readers want written commentary, or only the tables?
2. If commentary: a short summary, or a full narrative (comparisons with last month or budget, reasons, actions)?
3. Which 3 to 5 reports matter most? These become the first seeded templates.
4. Are there fixed formats the reports must match (current Excel or PDF layouts, letterhead, Indonesian only)?
5. Who receives them, and how often? Scheduled email or export may matter more than chat.

---

## Open questions and assumptions

These were not decided in the meeting. Each has a default the build will use unless changed.

1. **Report admins also get the chat.** Assumed yes: they need it to test templates in the chat. The meeting said they "only build templates", which could mean no chat.
2. **Database chip (Live / Staging):** assumed every role can switch, with the estate scope applied per source. The alternative is to fix each user to one source.
3. **The dashboard (`/dashboard`) and evals:** admin-only.
4. **Hosting:** the cookie `Secure` flag and the login only protect properly over https. This depends on where the app is deployed (see `infra_architecture_context.md`).
5. **Template approval:** assumed a report admin can publish directly. If an admin should approve first, `status` gains a `review` step.

## Total size

About 10 working days for Parts A to C, plus Part D after Pak Ismail answers (D2 is about 2 days).
