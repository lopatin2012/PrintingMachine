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

# Run tests (pure unit tests — no DB, .env, or printer needed; ~246 tests, ~4 s)
python -m pytest
# Один файл/папка:
python -m pytest tests/services/test_datamatrix_renderer.py -v
# Ниже — без активации venv:
.venv\Scripts\python.exe -m pytest
```

## Database

- PostgreSQL + asyncpg (async driver) + psycopg2 (sync, for Alembic/fixture scripts)
- Config in `.env`: `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, `DB_NAME` (no `.env.example` — `.env` is gitignored; see README for the full env reference). `.env` is auto-loaded by `load_dotenv()` inside `database.py`, `migrate.py`, `export_fixtures.py`, `load_fixtures.py` — not at app import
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

- Tests live under `tests/`, mirroring the source packages: `tests/services/` (15 files), `tests/helpers/`, `tests/routers/`, `tests/schemas/`, `tests/auth/`, plus `tests/test_error_handlers.py`. There is **no** `tests/__init__.py` (application packages are namespace packages), and pytest has no config beyond `requirements.txt` + the root `conftest.py`.
- The root `conftest.py` only puts the repo root on `sys.path`, so `from services... import ...` / `from main import app` work regardless of how pytest is launched.
- Pure unit tests — they import app modules and need no DB, `.env`, or printer (app import is side-effect free; lifespan only runs when a server/TestClient context starts). External I/O is faked (`httpx.AsyncClient` is monkeypatched), so no network / Labelary / zplr calls.
- 27 files: `tests/test_error_handlers.py`, `tests/services/` (15: codes, datamatrix, layout/positioning, print queue incl. zebra stream / recovery / no-duplicates, task payload, uip service, zpl PIL renderer), `tests/helpers/` (build_product_zpl, placeholders, printer_availability), `tests/routers/` (datamatrix_file, codes cache/limits, public_template_selection, templates_editor_zpl_io), `tests/schemas/test_code_template_label_type.py`, `tests/auth/` (required, token_expiry). Some router tests read Jinja templates/static JS directly from disk (e.g. `test_templates_editor_zpl_io.py`).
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
- **Linting:** `ruff` is configured minimally (`.ruff.toml`: only `E9,F63,F7,F82` — syntax/undefined names); no formatter, mypy, flake8, or black. Install dev deps with `pip install -r requirements-dev.txt`, then `ruff check .`. Don't enable broader rule sets without a separate cleanup.
- **CI:** `.github/workflows/ci.yml` (GitHub Actions) runs ruff + pytest against a clean Postgres 16 service, then verifies migrations: `python migrate.py` on an empty DB must end at `alembic current` `(head)`, and the latest migration must survive `alembic downgrade -1` + `alembic upgrade head`. Raw `alembic upgrade head` from an empty DB does NOT work (early revisions assume pre-existing tables such as `workshop_users`); CI deliberately uses `migrate.py`. No Docker setup for the app itself.

## Gotchas

- **Cyrillic in ZPL:** Converted to HEX (`_XX`) by `helpers/printers.py:replace_cyrillic_in_zpl()`, applied **only at print time** (in `services/print_queue.py`). `substitute_placeholders()` (same helpers file) does placeholder substitution and is shared by preview + printing. Preview rendering does NOT apply the cyrillic conversion — it renders raw UTF-8.
- **Preview rendering:** `/templates/preview/render` (what the UI actually calls) and `/templates/preview` render PNG through a chain in `services/preview_renderer.py` (`render_preview_png()`, response header `X-Render-Engine`): **1) Labelary** (external HTTP, the look you want), **2) local `zplr`** via a Node bridge `zplr_preview_server.mjs` (geometry/barcodes like Labelary, Cyrillic via `RobotoCondensed-Bold.ttf` — **optional**: needs `node` + `npm i` for `zplr`, `skia-canvas`; skips silently if absent), **3) PIL** `render_zpl_to_png()` as guaranteed fallback. `/templates/preview/render_local` is the **legacy** route through `render_zpl_preview()` (`services/zpl_renderer.py`, tries zebrash → zebrafy → PIL). **`bin/zebrash-renderer` is NOT runnable** (a Go package archive `.a`, not an executable; running it fails) — the zebrash path is dead code, don't try to fix/run it.
- **PIL renderer (`services/zpl_pil_renderer.py`) is the offline bottom line:** covers Code128/GS1-128 via `python-barcode`, DataMatrix via `pylibdmtx`, text w/ Cyrillic (Arial), `^GB`; it does NOT draw `^GF` raster images, ignores unknown commands, and degrades unsupported barcodes to a labeled placeholder box. `^GF`/`^CI28`/`^A@` are handled by zplr/Labelary, not PIL.
- **DataMatrix is rasterized, not encoded by the printer/engines:** before preview (Labelary/zplr) the chain replaces `^BX` fields with `^GF` graphics generated by `services/datamatrix_renderer.py` (own ECC200 renderer). **При печати делается то же самое** (`services/print_queue.py:rasterize_datamatrix` → `replace_datamatrix_with_graphics`): `^BX` → `^GF` before sending to the printer, so Zebra doesn't encode the symbol (avoids empty `^BX` labels from escape chars / GS1 separators). **GS1-DataMatrix:** GS1 element strings (AI `01`+GTIN14, or an explicit ZPL escape `\1`) are encoded as GS1 Data Matrix (FNC1) via `pystrich` (pure Python Zint port) — libdmtx 0.7.4 bundled with `pylibdmtx` cannot do FNC1; the GS1 trigger is `services/datamatrix_renderer.py:is_gs1_data`. Ведущий FNC1 добавляется ровно один раз: ведущие GS (`\x1d`) и ZPL-escape (`\1`/`_1`) в начале кода нормализуются перед кодированием. Для печати DataMatrix из файла внутренний GS (`\x1d`) остаётся буквальным GS-байтом в данных без замены на второй FNC1 (`internal_fnc1=False` в `services/datamatrix_file.py`). Для `{UIP}` в предпросмотре и печати тоже только один ведущий FNC1, а оба внутренних GS остаются буквальными GS-байтами (`mark_uip=True` → `UIP_DM_MARKER` → `internal_fnc1=False` в `replace_datamatrix_with_graphics`); поле `{datamatrix}` и остальные DataMatrix в шаблонах по-прежнему кодируют внутренние разделители как FNC1. **Коды из сервиса кодов печатаются как есть** (без срезания AI «01»): строка `01`+GTIN14+… кодируется как GS1 Data Matrix с ведущим FNC1, поэтому и в `.txt`, и на этикетке один и тот же код (`.txt` содержит `\x1d` там, где в символе FNC1).
- **Template `label_type` selects the ZPL template:** `unit` = потребительская упаковка, `group` (default) = групповая упаковка/набор. A product can have one active template per type.
- **`{UIP}` (uppercase) + check in the marking service:** `{UIP}` is the *content* of a group-pack DataMatrix field (`^BX...^FD{UIP}^FS`) = GS1 element string `01<GTIN group>11<ГГММДД>10<article + 7 zeros><GS>21<box><GS>90<GTIN unit>` (GS = 0x1D; в `{UIP}`-DataMatrix при предпросмотре/печати только ведущий FNC1, а оба GS остаются данными; the leading `01` makes `is_gs1_data` treat it as GS1 DataMatrix, unlike the old 32-char `{uip_*}` UIP), substituted in `helpers/printers.py:substitute_placeholders`; `^BX` is then rasterized as usual. If the template contains `{UIP}`, `POST /printing/start` first builds the 32-char UIP (`gtin_unit + yymmdd + article`, zero-padded) and calls `services/uip_service.py:ensure_uip_active` → `GET {UIP_SERVICE_URL}/uip/api/v1/status_parties/{number}/` (default `http://172.16.16.27`); `draft` is allowed by default (`UIP_BLOCK_DRAFT=0`); set `UIP_BLOCK_DRAFT=1` to forbid it again (then allowed statuses are all except `draft`, i.e. `closed`/`deleted`/`archived` etc. are fine); if the UIP is missing or the service is down the job is not created and `/printing?error=...` is shown. Preview does not check. TXT/PDF export for `{UIP}` templates builds codes locally (`helpers/printers.py:build_uip_codes`, query params `marking_date`/`first_box`) and does not require `Product.external_uuid`; other templates still fetch external codes by UUID. Для шаблонов с `{UIP}` бейдж статуса в заголовке предпросмотра на `/printing` обновляется через `GET /api/printing/uip-status` (`services/uip_service.py:get_uip_state`; отвечает 200 всегда: ok/forbidden/not_found/error), при наведении на бейдж — тёмная подсказка с расшифровкой 32 цифр (GTIN 14 / дата 6 / партия 12) и статусом; кнопка «Напечатать» блокируется для `draft` только при `UIP_BLOCK_DRAFT=1` (бэкенд проверяет повторно). Шаблоны без `{UIP}` сервис маркировки не опрашивают вовсе.
- **Public ZPL endpoints (no auth):** `GET /api/printing/zpl?gtin=...` (template `group` by group GTIN) and `GET /api/printing/zpl-unit?gtin_unit=...` (template `unit` by unit GTIN) return substituted ZPL for external integration; product data comes from the DB, batch/marking_date/first_box are query params. `expiration_date` (YYYY-MM-DD) переопределяет расчётный срок годности (по умолчанию `marking_date + products.date_expiration`) — нужен терминалу, чтобы печатать «Годен до» из задания набора. Оба метода принимают `template_id` (приоритет над `printer_id`); без него берётся самый новый активный шаблон нужного назначения.
- **Public template list:** `GET /api/printing/templates-for-gtin?gtin=...&label_type=group|unit` (без авторизации) возвращает активные шаблоны продукта: `id`, `name`, `printer_name`, `created_at`, `has_datamatrix_s` (есть ли DataMatrix для набора: `{datamatrix_s}` или поле `^BXN`/`^BXR` — терминал заменит образец кода на реальный КИН). Нужен терминалу для выбора шаблона набора; старый `/api/printing/templates` остаётся авторизованным и принимает `product_id`.
- **DataMatrix printing from a file (NiceLabel-like):** `GET /datamatrix-print` (auth) — upload TXT/CSV, pick an accessible printer, set label size/module and X/Y offset, preview locally, print test labels, then print the rest. Parsing/layout/ZPL/preview live in `services/datamatrix_file.py`; each label is built as raster `^GFA` (no `^BX`), and the queue preflights every code (encodable + fits the label) before printing, so no blank stickers. Test codes are excluded from the full print client-side (`sent`/`testCodes` sets in `static/js/datamatrix_file_print.js`); after the full print all codes are marked sent to avoid duplicates. Количество кодов в файле и размер файла не ограничиваются (принимается файл с любым количеством кодов). Printer, label size, module and X/Y offsets are remembered in `localStorage` (`datamatrix_file_print_settings_v1`) and restored on the next visit. Блок «Принтер и этикетка» свёрнут по умолчанию (`<details>`), в его заголовке показываются текущие принтер, размер, модуль и смещение; список первых кодов тоже свёрнут. `PrintJob.product_id`/`template_id` are nullable for these jobs and `source_file` stores the file name (`alembic/versions/e5f6a7b8c9d0_...`). Router: `routers/datamatrix_file.py` (`/api/datamatrix/parse|preview|print`).
- **Print queue:** a queue worker is created automatically per printer (`ip:port`) when its first job is enqueued — separate `asyncio.Queue` + worker per printer; jobs on the same printer are sequential, across printers parallel. `PRINTER_WORKERS` no longer exists; printers can be added without restarting the service (`services/print_queue.py:PrinterQueue`).
- **Batch sending:** Labels are sent in batches of `batch_size` for all driver types (TSC and ZPL); at most `buffer_limit` labels are kept "ahead" of actual printing — TSC gates by mileage (`~!@`), ZPL by formats-in-buffer (`~HS eee`). Zebra (`ZebraDriver`, `persistent_batch_send=True`) uses one persistent TCP connection per job and sends `~HS` on that same connection as an ordered barrier after finished partial formats (see `tests/services/test_print_queue_zebra_stream.py`); TSC opens a new connection per batch.
- **DataMatrix layout overlay:** template preview/render responses include header `X-DM-Layout` (JSON from `routers/template.py:build_dm_layout_header`) used by the frontend to draw DataMatrix frames/coordinates; template flag `disable_dm_positioning` suppresses it (`None`).
- **Progress persistence (at-most-once, reserve per batch):** before sending a batch, `_print_boxes` reserves progress ahead with ONE commit per batch: `printed_count = min(i + batch_size, boxes_count)` (`_reserve_progress`); continuous drivers reserve one label. Resume/reconnect starts from that saved counter, so after a network drop/partial format/restart the rest of the reserved batch is skipped (up to `batch_size` labels) and **never reprinted** — no duplicate DataMatrix labels, while keeping DB load at one commit per batch. Don't move the commit after `send_zpl_safely` or drop the reservation: that reintroduces duplicates on crash.
- **Performance:** ORM collections in `models.py` are intentionally **lazy** (only scalars are `selectin`) — eager-load with `selectinload(...)` in the query when a Jinja template iterates a collection (`Product.code_templates` in products/printing, `Workshop.lines` in workshop-users, `Role.users` in roles). Don't restore `lazy='selectin'` on collections: loading `User` used to pull the whole print-job graph (~300 ms per request). Other speed measures: `lru_cache` for previews (`PREVIEW_CACHE_SIZE`, `LABELARY_TIMEOUT`) and for the default-admin password check in `main.py:home`, `UIP_STATE_CACHE_TTL` cache for the UI status badge (`ensure_uip_active` is never cached), `GZipMiddleware`, and preview debounce/abort in `templates.html`.
- **Alembic revision names:** use ASCII-only in `-m "..."` on Windows — Cyrillic mangles the generated filename (see the garbled `1805bce1d329_убрано...` revision in `alembic/versions/`); all newer revisions are ASCII.
- **Timezones:** all ORM timestamp columns use the `MoscowDateTime` TypeDecorator (`datetime_types.py`) — the DB stores UTC, reads come back converted to Europe/Moscow (naive values are assumed UTC). Don't compare ORM timestamps against naive `datetime.now()`; reuse the decorator for new timestamp columns.
- **Queue recovery after restart:** tasks still live in an in-memory `asyncio.Queue` inside `PrinterQueue`, but job parameters (`PrintTask`) are persisted in `print_jobs.task_payload` (zlib-compressed JSON via `services/print_task_payload.py`, column added in migration `f1a2b3c4d5e6`). On startup `PrinterQueue.recover_pending()` re-enqueues `pending`/`processing` jobs from that payload and resumes from saved `printed_count`; because progress is reserved ahead per batch before sending, the interrupted batch tail is skipped forward without duplicates. Payload is cleared on completed/failed/cancelled; old jobs with missing/corrupt payload are marked `failed`. External DataMatrix codes and file-print codes are part of `task_payload`.
- **Printer command references:** Zebra ZPL and TSC datasheets are committed as PDFs under `static/documents/` — check them before changing driver commands in `helpers/printers.py` / `helpers/printer_drivers.py`.
- **Access control:** a user's reachable printers are derived from `WorkshopUser` bindings (workshop/line); the special workshop literally named `Все цеха` grants access to all printers (matched by name in `routers/print_job.py`).
- **Expiration date:** computed automatically as `marking_date + product.date_expiration` — don't set manually.
- **Template `^XZ`:** appended automatically if missing from the ZPL template.
- **UIP (DataMatrix):** Always 32 chars: GTIN(14) + date(6) + article + serial(12); `uip_include_batch` flag on the template controls batch vs zeros.
- **External DataMatrix codes (live path):** template flag `is_print_gtin_unit` — before printing, codes are fetched by the product's external UUID (`Product.external_uuid`) via `services/datamatrix_service.py:fetch_datamatrix_codes_by_uuid()` → GET `CODES_SERVICE_URL` (default `http://127.0.0.1:8000`) + `/codes/api/get_codes_for_printer_by_product_uuid/` with `uuid_product`/`amount_codes`. One code per label is substituted into `{datamatrix}` (the queue cycles `task.datamatrix_codes[i]`). If the product has no `external_uuid`, or the service returns no/fewer codes than boxes, the job is cancelled with a warning (no blank DataMatrix printed). **Сервис выдаёт НОВЫЕ коды на каждый запрос**, поэтому .txt и печать не должны запрашивать их дважды: `GET /api/printing/codes/txt` кладёт выданные коды в память процесса (`routers/print_job.py:store_codes_for_print`) и отдаёт токен в заголовке `X-Codes-Token`, страница печати возвращает его полем `codes_token`, а `POST /printing/start` берёт коды по токену (`take_codes_for_print`, однократно, TTL `CODES_TOKEN_TTL` = 30 мин; при несовпадении продукта/шаблона/первой коробки/количества коды запрашиваются заново). Без этого на этикетках печатались коды, которых нет в скачанном .txt.
- **Error handlers:** global 404/500 handlers in `main.py` pass through `HTTPException.detail` verbatim (unless it's the FastAPI default); routes rely on this to show human-readable Russian error reasons to the operator.
- **README is stale here:** it documents the legacy `fetch_datamatrix_codes()` (POST to `DATAMATRIX_SERVICE_URL`) — that function still exists but is **not called** by the live printing path. Trust the code / this section over the README's DataMatrix chapter.
