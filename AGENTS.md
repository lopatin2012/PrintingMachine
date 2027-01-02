# AGENTS.md

## Quick Start

```bash
# Activate venv, install deps
.venv\Scripts\activate
pip install -r requirements.txt

# Run dev server (auto-applies DB migrations, then creates roles + admin on startup)
uvicorn main:app --reload
# Swagger UI at http://localhost:8000/api/docs
# Windows-сервер: `run.bat` в корне — сам обновляет зависимости (pip install -r requirements.txt), UTF-8 в логах, не закрывает окно при падении. Хост/порт берёт из `.env` (`SERVICE_HOST`/`SERVICE_PORT` — как в main.py, по умолчанию 0.0.0.0:8111)

# Run tests (unit tests need no DB/.env/printer; integration tests run if PostgreSQL is reachable and are skipped otherwise; ~266 tests, ~30 s)
python -m pytest
# Один файл/папка:
python -m pytest tests/services/test_datamatrix_renderer.py -v
# Ниже — без активации venv:
.venv\Scripts\python.exe -m pytest
```

## Database

- PostgreSQL + asyncpg (async driver) + psycopg2 (sync, for Alembic/fixture scripts)
- Config in `.env`: `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, `DB_NAME` (no `.env.example` — `.env` is gitignored; see README for the full env reference). **All env vars are read in `config.py`** (single source: explicit `load_dotenv` of repo `.env`, typed helpers `env_int/env_float/env_bool/env_list` raising `ConfigError` on invalid values); other modules import constants from `config`, **don't call `os.getenv` directly**. Runtime-overridable printer DPI is read via `config.printer_dpi()`; `migrate.py`/fixture scripts also import `config` for DB settings
- Admin user created on startup from `ADMIN_LOGIN`/`ADMIN_PASSWORD`/`ADMIN_EMAIL` (defaults `admin`/`admin`)
- The service will not start without a reachable PostgreSQL: migrations run inside `lifespan` (before any request is served) and fail startup
- Migrations run automatically at service startup (subprocess `python migrate.py` in `main.py:lifespan`), then `database.py:init_db()` creates roles + admin
- Manual commands: `python -m alembic revision --autogenerate -m "..."` (create), `python -m alembic upgrade head` (apply). For a robust apply against any DB state use `python migrate.py`
- `migrate.py` covers 3 cases: (1) empty DB → builds the full schema via `init_db()` and stamps `head`; (2) DB with tables but no `alembic_version` (dump-restore) → detects the matching revision from schema markers, stamps it, then applies the rest; (3) normal DB → plain `alembic upgrade head`

## Architecture

Single-package FastAPI app — no monorepo, no separate packages.

| Directory | Purpose |
|---|---|
| `routers/` | HTTP route handlers |
| `crud/` | DB CRUD operations (per entity) |
| `services/` | Async print queue (`print_queue.py`), preview chain (`preview_renderer.py`), local ZPL→PNG renderer (`zpl_pil_renderer.py`), own DataMatrix renderer (`datamatrix_renderer.py`), external codes client (`datamatrix_service.py`), DataMatrix→PDF/TXT exports (`codes_pdf.py`, `codes_text.py`), legacy `zpl_renderer.py` |
| `helpers/` | `printers.py` (placeholder substitution, cyrillic→HEX, TCP send), `printer_drivers.py` (per-type driver registry), `responses.py`, `pagination.py` |
| `templates/` | Jinja2 HTML templates |
| `static/` | CSS/JS assets + Zebra/TSC datasheet PDFs under `static/documents/` |
| `alembic/versions/` | DB migration scripts |

**Key files:**
- `main.py` — FastAPI app, lifespan (migrations + queue + DB init), CORS, HTTPS redirect
- `security.py` — JWT auth, `get_current_user`/`get_current_admin` dependencies
- `auth_utils.py` — Argon2 password hashing (passlib)
- `database.py` — SQLAlchemy async engine, session factory, `init_db()`
- `datetime_types.py` — `MoscowDateTime` TypeDecorator for all ORM timestamps
- `models.py` — ORM models (Workshop > Line > Printer, Product, CodeTemplate, PrintJob, User, …)
- `services/print_queue.py` — Async print queue (per-printer workers, retries, cancellation, resume)
- `helpers/printers.py` — `substitute_placeholders()`, `replace_cyrillic_in_zpl()`, TCP send/status helpers (shared by queue + preview)
- `helpers/printer_drivers.py` — printer-type registry (status/clear/restart, batch send, mileage gate, buffer control)

## Tests

- Tests live under `tests/`, mirroring the source packages: `tests/services/` (16 files), `tests/helpers/`, `tests/routers/`, `tests/schemas/`, `tests/auth/`, `tests/integration/`, `tests/js/`, plus `tests/test_error_handlers.py`. There is **no** `tests/__init__.py` (application packages are namespace packages), and pytest has no config beyond `requirements.txt` + the root `conftest.py`. Frontend tests run via `npm test` (`node --test`), not pytest.
- The root `conftest.py` only puts the repo root on `sys.path`, so `from services... import ...` / `from main import app` work regardless of how pytest is launched.
- Unit tests — they import app modules and need no DB, `.env`, or printer (app import is side-effect free; lifespan only runs when a server/TestClient context starts). External I/O is faked (`httpx.AsyncClient` is monkeypatched), so no network / Labelary / zplr calls. Исключение — интеграционный smoke-тест в `tests/integration/` (требует PostgreSQL, иначе skip).
- 35 files: `tests/test_config.py`, `tests/test_error_handlers.py`, `tests/test_home_ui.py` (рендер рабочего стола/сайдбара по ролям), `tests/services/` (16: codes, issued codes serialization, datamatrix, layout/positioning, print queue incl. zebra stream / recovery / no-duplicates, task payload, uip service, zpl PIL renderer), `tests/helpers/` (build_product_zpl, placeholders, printer_availability), `tests/routers/` (datamatrix_file, codes cache/limits, public_template_selection, templates_editor_zpl_io), `tests/schemas/test_code_template_label_type.py`, `tests/auth/` (required, token_expiry), `tests/integration/` (`test_print_cycle_smoke.py`, `test_print_scenarios.py`, `test_http_print_flow.py`, `test_issued_codes_db.py`, `test_external_contracts.py` + `conftest.py`/`fakes.py`). Some router tests read Jinja templates/static JS directly from disk (e.g. `test_templates_editor_zpl_io.py`).
- **Integration tests** (`tests/integration/`): each test creates a temporary Postgres database via `temp_database` (`tests/integration/conftest.py`; auto-skip if Postgres unreachable), initializes schema with `init_db()`, and uses fake TCP printers (`FakeZebraPrinter` / `FakeTscPrinter` in `fakes.py`). Covered: Zebra DataMatrix full cycle + recovery of `processing` job with `printed_count=2` (no duplicate labels); TSC batch cycle (`<ESC>!S` status + `~!@` mileage); DataMatrix print from file (raster `^GFA`, nullable product/template); cancel before printing (payload cleared, nothing sent); send failure mid-batch (reserved batch tail skipped, no duplicates, job completes); HTTP flow tests (`test_http_print_flow.py`): TXT codes + `/printing/start` reuse same `codes_token` (one external call), codes-service error creates no job, UIP badge + `UIP_BLOCK_DRAFT` block, queue waits through printer pause; issued codes DB persistence/one-time/expiry/15-day cleanup (`test_issued_codes_db.py`).
- **Frontend tests** (`tests/js/`, `npm test`): Node built-in `node:test` + custom DOM stub (`dom_stub.mjs`), no npm dependencies needed. Covers `static/js/*.js` (line/workshop modals & validation, password toggle, register validation, `datamatrix_file_print.js` settings restore/upload/test-vs-full print/reset) and JS logic extracted from templates (`templates.html` dates/DataMatrix coordinates/ZPL filename; `print_jobs.html` `detailToMessage`, UIP tooltip, `downloadCodesTxt` token/filename/error; `base.html` mobile sidebar toggle/Escape and page-transition loading indicator).
- **UI shell:** `templates/base.html` renders a role-aware sidebar (`app-shell`/`app-sidebar`, CSS in `base.css`) for authenticated pages and a single `main#mainContent` content area; `templates/home.html` has a deduplicated compact dashboard (primary print CTAs + grouped admin sections in `.admin-sections-grid`: Справочники/Производство/Доступ in 3 columns on desktop) and an actionable default-password warning link to `/users`. Compact overrides for all other pages (content cards, filters, tables, forms, modals, print/templates/file-print pages) live at the end of `base.css` (loaded after page CSS, so overrides win). Table action buttons are icon-only 34×34 `.table-btn` with `title`/`aria-label` (keep labels there for accessibility). Sidebar toggle JS lives inline in `base.html`; mobile breakpoint 900px. Keep `{% block content %}` once in base and avoid duplicating role links in home.
- **Contract tests** (`tests/integration/test_external_contracts.py`): opt-in only (`RUN_CONTRACT_TESTS=1`) against real codes/UIP services; skipped in CI. See README «Контрактные тесты внешних сервисов».
- Convention: new functionality must be covered by tests; bug fixes add a regression test. When behavior changes significantly, update the existing tests.

## Fixtures

- `fixtures/products.json`, `fixtures/code_templates.json` — справочники для переноса между БД.
- `python export_fixtures.py` — БД → JSON; `python load_fixtures.py` — JSON → БД (идемпотентный upsert: продукты по артикулу, шаблоны по id; шаблоны с незнакомым продуктом/принтером пропускаются с предупреждением). Оба — psycopg2 + `.env`, без импорта приложения.

## Code Conventions

- **Language:** All comments, docstrings, log messages, UI text, and README are in **Russian**
- **Auth:** JWT tokens in cookies, Argon2 password hashing, 3 roles: admin/editor/user
- **DB:** SQLAlchemy 2.x async (`AsyncSession`, `async_sessionmaker`), all DB access via `get_db()` dependency
- **Naming:** Russian variable names in UI/logic, English in DB schemas; files use English names
- **Templates:** Jinja2 with custom date filters in `templates_config.py`
- **Linting/formatting:** `ruff` is configured in `.ruff.toml` with `E4,E7,E9,F,I` (pycodestyle errors, pyflakes, import sorting; `migrate.py` ignores `E402` because it inserts repo root into `sys.path` before app imports) and formatter with `quote-style = "preserve"` (line-length 120). No mypy/flake8/black. CI runs both `ruff check .` and `ruff format --check .`; locally run `ruff check --fix .` / `ruff format .` when needed. `database.py` re-exports DB_* constants with explicit `as` aliases (F401-safe) for backwards compatibility; `alembic/env.py` imports `models` explicitly for side-effect metadata registration. Install dev deps with `pip install -r requirements-dev.txt`.
- **CI:** `.github/workflows/ci.yml` (GitHub Actions, `checkout@v5`/`setup-python@v6`, concurrency-cancel for PRs, 20-min timeout) runs `ruff check .`, `ruff format --check .`, pytest against a clean Postgres 16 service, then verifies migrations: `python -m alembic upgrade head` from an empty DB must pass (the historical chain is fixed), `python migrate.py` on a reset empty DB must end at `alembic current` `(head)`, and the latest migration must survive `alembic downgrade -1` + `alembic upgrade head`. `alembic downgrade base` through the old migrations is not supported (old revisions drop unnamed FKs). No Docker setup for the app itself.
- **Проверка изменений субагентом:** перед коммитом/пушем/PR проверяй изменения с помощью субагента (`git diff HEAD` или `git diff` + `git diff --cached`, включая новые файлы) — независимое ревью на ошибки, регрессии, пропущенные тесты, проблемы безопасности и нарушения `AGENTS.md`. Найденные замечания исправляй до пуша/создания PR (при необходимости — отдельным коммитом); результат проверки кратко фиксируй в итоговом ответе или описании PR.

## Gotchas (подробности — в `docs/`)

- **Документация подсистем:** `docs/preview.md` (рендер превью), `docs/datamatrix.md` (растеризация/GS1-FNC1, коды сервиса, УИП, публичные API, печать из файла), `docs/print-queue.md` (очередь, драйверы, at-most-once резерв, восстановление), `docs/configuration.md` (все env-переменные). Сверяйтесь с ними перед изменением соответствующих модулей.
- **Cyrillic in ZPL:** converted to HEX (`_XX`) by `helpers/printers.py:replace_cyrillic_in_zpl()`, applied **only at print time** (`services/print_queue.py`); preview renders raw UTF-8. `substitute_placeholders()` (same file) is shared by preview + print.
- **Preview:** `/templates/preview/render` (UI) and `/templates/preview` use `services/preview_renderer.py`: **Labelary → local `zplr` (optional Node bridge `zplr_preview_server.mjs`, needs `npm i` for `zplr`/`skia-canvas`) → PIL** (`zpl_pil_renderer.py`, offline bottom line: no `^GF`/`^CI28`/`^A@`, unsupported barcodes become placeholder). `/templates/preview/render_local` is legacy (`zpl_renderer.py`). `bin/zebrash-renderer` is NOT runnable (Go `.a` archive; dead code — don't fix). See `docs/preview.md`.
- **DataMatrix:** `^BX` is rasterized to `^GF` by `services/datamatrix_renderer.py` for **both preview and print** (`print_queue.rasterize_datamatrix`); printer never encodes DataMatrix. GS1/FNC1 rules are subtle: single leading FNC1, internal GS behavior differs for file print / `{UIP}` / `{datamatrix}` — read `docs/datamatrix.md` before touching encoding. Codes from the code service are printed as-is (no stripping leading `01`).
- **Codes service live path:** template flag `is_print_gtin_unit`; fetch by `Product.external_uuid` via `fetch_datamatrix_codes_by_uuid()` (GET `CODES_SERVICE_URL` + `/codes/api/get_codes_for_printer_by_product_uuid/`). Service issues NEW codes per request, so `.txt`/`.pdf` and print share one issue via `X-Codes-Token`/`codes_token`: issued codes are stored in DB table `issued_print_codes` (`services/issued_codes.py:store_codes_for_print`/`take_codes_for_print`, JSON in `codes`, one-time token TTL 30 min), surviving service restart; records older than 15 days are cleaned on startup (`main.py:lifespan`) and on each new issue. Legacy `fetch_datamatrix_codes()` (POST `DATAMATRIX_SERVICE_URL`) is **not called** by the live path. See `docs/datamatrix.md`.
- **UIP (`{UIP}`) and service checks:** `{UIP}` content is GS1 string with leading `01`; 32-char UIP = GTIN unit (14) + date (6) + article/serial (12), `uip_include_batch` controls batch vs zeros. Templates with `{UIP}` call `ensure_uip_active` before job creation; `draft` allowed unless `UIP_BLOCK_DRAFT=1`; UI badge via `/api/printing/uip-status` (`UIP_STATE_CACHE_TTL`). TXT/PDF for `{UIP}` builds codes locally. Details in `docs/datamatrix.md`.
- **Public ZPL/template endpoints (no auth):** `/api/printing/zpl`, `/api/printing/zpl-unit`, `/api/printing/templates-for-gtin`; `label_type` selects template (`unit` = потребительская упаковка, `group` default = групповая/набор; one active per type). Docs in `docs/datamatrix.md`.
- **File DataMatrix print (`/datamatrix-print`):** local raster `^GFA`, preflight every code before printing, test codes excluded client-side, unlimited count, settings in `localStorage`; `PrintJob.product_id`/`template_id` nullable + `source_file`; router `routers/datamatrix_file.py` (`/api/datamatrix/parse|preview|print`). Details in `docs/datamatrix.md`.
- **DataMatrix layout overlay:** preview/render responses include `X-DM-Layout` (`routers/template.py:build_dm_layout_header`); template flag `disable_dm_positioning` suppresses it.
- **Queue / at-most-once / recovery:** worker + `asyncio.Queue` per printer (`ip:port`), sequential on one printer, parallel across printers; `PRINTER_WORKERS` gone. Progress is reserved in DB **before sending a batch** (`_reserve_progress`: `printed_count = min(i + batch_size, boxes_count)`, ONE commit per batch; continuous drivers reserve one label); on disconnect/partial format/restart the reserved batch tail is **skipped, never reprinted** (up to `batch_size` labels) — **don't move the commit after `send_zpl_safely`**. `PrintTask` params persist in `print_jobs.task_payload` (zlib JSON, `services/print_task_payload.py`, migration `f1a2b3c4d5e6`); `PrinterQueue.recover_pending()` in lifespan restores `pending`/`processing` jobs and saved `printed_count`; payload cleared on terminal status, missing/corrupt payload → `failed`. Zebra uses one persistent TCP connection per job (`~HS` on same socket); TSC new connection per batch. See `docs/print-queue.md`.
- **Configuration:** all env vars are read in `config.py` (explicit `.env` load, typed validation via `env_int/env_float/env_bool/env_list` raising `ConfigError`); other modules import constants and **must not call `os.getenv` directly**. Runtime DPI override via `config.printer_dpi()`; `migrate.py`/fixtures import `config` for DB settings. Full table in `docs/configuration.md`.
- **Performance:** ORM collections are intentionally **lazy** (only scalars `selectin`) — eager-load with `selectinload(...)` when templates iterate collections (`Product.code_templates`, `Workshop.lines`, `Role.users`); don't restore `lazy='selectin'` on collections. Caches: preview `lru_cache` (`PREVIEW_CACHE_SIZE`, `LABELARY_TIMEOUT`), admin password check, `UIP_STATE_CACHE_TTL` (status badge only; `ensure_uip_active` never cached); `GZipMiddleware`; preview debounce/abort in `templates.html`.
- **Alembic:** ASCII-only revision names in `-m "..."` on Windows (Cyrillic mangles filename; old `1805bce1d329_убрано...` is an example); new revisions ASCII.
- **Timezones:** all ORM timestamps use `MoscowDateTime` (`datetime_types.py`): DB stores UTC, reads return Europe/Moscow (naive assumed UTC); don't compare with naive `datetime.now()`; reuse decorator for new timestamp columns.
- **Printer command references:** Zebra ZPL/TSC datasheets are in `static/documents/` — check before changing commands in `helpers/printers.py` / `helpers/printer_drivers.py`.
- **Access control:** reachable printers come from `WorkshopUser` bindings (workshop/line); special workshop literally named `Все цеха` grants all printers (matched by name in `routers/print_job.py`).
- **Expiration date:** computed as `marking_date + product.date_expiration` — don't set manually. **Template `^XZ`:** appended automatically if missing.
- **Error handlers:** global 404/500 in `main.py` pass through `HTTPException.detail` verbatim (unless FastAPI default); routes rely on this for human-readable Russian errors.
