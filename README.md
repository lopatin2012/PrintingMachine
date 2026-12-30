# PrintingMachine

[![CI](https://github.com/lopatin2012/PrintingMachine/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lopatin2012/PrintingMachine/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white)

Микросервис централизованного управления промышленной печатью **групповых этикеток** (GTIN групповой упаковки) на термопринтерах Zebra/TSC, поддерживающих язык **ZPL**, построенный на FastAPI.

Проект автоматизирует процесс маркировки продукции на производственных и складских линиях: от регистрации цехов, линий и принтеров до формирования заданий на печать партии коробок со штрихкодами GS1-128, асинхронной отправки этикеток на принтеры и ведения журнала заданий.

---

## Возможности

**Производственная структура**

* иерархия «Цеха → Линии → Принтеры»;
* привязка пользователей к цехам и линиям (`WorkshopUser`), спец-цех «Все цеха» — доступ ко всем принтерам.

**Принтеры**

* регистрация по `IP:порт` (по умолчанию TCP 9100);
* поддержка произвольного числа **типов принтеров** через реестр драйверов (`helpers/printer_drivers.py`): Zebra, TSC (аппликаторы с пачечной отправкой и контролем по пробегу), ZPL-совместимые (Honeywell, Datamax, Argox и др.);
* проверка доступности и статуса принтера (команда `~HS` для ZPL / `<ESC>!S` для TSC: пауза, ошибки, бумага/риббон);
* страница **«Контроль принтеров»** (`/printers/control`): статус, активные задания, очистка очереди, перезапуск, **пауза/возобновление**, установка **контраста** и **скорости** печати (команды зависят от типа принтера и выполняются драйвером).

**Продукты и шаблоны**

* продукты: артикул (код 1С), GTIN групповой упаковки, GTIN единицы продукции, срок годности в днях;
* ZPL-шаблоны этикеток с плейсхолдерами GS1-128, привязка «продукт + принтер», **назначение шаблона** (потребительская упаковка `unit` / групповая упаковка и набор `group`), активация/деактивация;
* предпросмотр этикетки до печати.

**Печать**

* задание на печать: партия, дата маркировки, диапазон номеров коробок; срок годности вычисляется автоматически;
* DataMatrix растеризуется в `^GF` (печать не отдаёт `^BX` на кодирование принтеру); коды из внешнего сервиса запрашиваются по UUID продукта (`CODES_SERVICE_URL`, GET) и подставляются в `{datamatrix}` по одному на коробку; если кодов нет/меньше, чем коробок, — печать отменяется. Шаблоны с `{UIP}` собирают GS1-код и проверяют УИП в сервисе маркировки;
* `.txt`/`.pdf` с кодами и печать используют одну выдачу кодов (токен `X-Codes-Token`), так как сервис выдаёт новые коды на каждый запрос;
* печать DataMatrix из файла (`/datamatrix-print`): загрузка TXT/CSV, размер/модуль/смещения, локальный предпросмотр, тестовые этикетки и печать остатка;
* асинхронная очередь печати: воркер на принтер, повторные попытки, ожидание паузы, отмена, **восстановление прерванных заданий после рестарта** (`print_jobs.task_payload`);
* защита от дублей: прогресс резервируется в БД до отправки пачки (at-most-once); при обрыве/рестарте остаток пачки пропускается, а не печатается повторно;
* журнал и история заданий, счётчик прогресса;
* статусы задания: `pending → processing → completed | failed | cancelled`.

**Пользователи и безопасность**

* JWT-аутентификация (токен в cookie), пароли — Argon2;
* роли Admin / Editor / User, защита административных разделов;
* CORS через `ALLOWED_ORIGINS`, HTTPS-редирект вне режима DEBUG.

**Интерфейс**

* адаптивная оболочка (`templates/base.html`): боковое меню с контрастными группами разделов (Печать / Справочники / Производство / Доступ), компактная шапка с логотипом, описанием страницы и пользователем; на узких экранах меню выдвижное;
* единый компактный стиль всех страниц: уменьшенные отступы, компактные карточки, фильтры, таблицы, формы и модальные окна; кнопки действий в таблицах — иконки с `title`/`aria-label`;
* рабочий стол (`/`) с быстрыми действиями и сгруппированными административными разделами;
* страница печати этикеток (`/printing`): компактные карточки продуктов (выбор кликом по карточке), модалка параметров с выбором шаблона и принтера, автоматическим сроком годности и предпросмотром этикетки;
* плавные переходы между страницами: анимация появления/ухода контента, верхняя полоса прогресса и оверлей загрузки; при `prefers-reduced-motion` анимации отключаются.

---

## Скриншоты

### Страница печати этикеток

![Страница печати этикеток](docs/screenshots/printing-page.png)

### Параметры печати и предпросмотр этикетки

![Параметры печати и предпросмотр этикетки](docs/screenshots/printing-modal.png)

---

## Технологический стек

| Слой | Технологии |
|---|---|
| Backend | Python 3.12+, FastAPI, SQLAlchemy 2.x (async), Pydantic v2 |
| База данных | PostgreSQL + asyncpg, Alembic |
| Аутентификация | JWT (python-jose), passlib + Argon2 |
| Печать | ZPL, TCP Socket (порт 9100), asyncio-очередь, драйверы типов принтеров |
| Превью | Labelary API → локальный zplr (Node, опционально) → Pillow |
| DataMatrix | собственный ECC200-рендерер, `pystrich` (GS1/FNC1), `pylibdmtx` |
| Интерфейс | Jinja2, HTML/CSS/JS |
| Тесты/CI | pytest, ruff, GitHub Actions + PostgreSQL 16 |

---

## Архитектура

```mermaid
flowchart LR
    UI["Браузер<br/>Jinja2 + HTML/CSS/JS"]
    API["FastAPI<br/>routers/*"]
    DB[("PostgreSQL<br/>SQLAlchemy async + Alembic")]
    SERVICES["Сервисы<br/>очередь, превью, DataMatrix, УИП, коды"]
    QUEUE["PrinterQueue<br/>asyncio-воркеры по принтерам"]
    DRIVERS["Драйверы принтеров<br/>Zebra / TSC / Generic ZPL"]
    PREVIEW["Предпросмотр<br/>Labelary → zplr → Pillow"]
    EXTERNAL["Внешние сервисы<br/>Codes Service / УИП"]
    PRINTERS["Промышленные принтеры<br/>Zebra / TSC / ZPL-совместимые"]

    UI -->|HTTP / JWT cookie| API
    API --> SERVICES
    API --> DB
    SERVICES --> DB
    SERVICES --> QUEUE
    QUEUE --> DB
    QUEUE --> DRIVERS
    DRIVERS -->|TCP 9100| PRINTERS
    SERVICES --> PREVIEW
    SERVICES --> EXTERNAL
    API -->|PDF / TXT| UI
```

---

## Структура проекта

```text
PrintingMachine/
├── main.py                  # Точка входа: FastAPI, lifespan (миграции, очередь, init_db), CORS
├── config.py                # Единая конфигурация: .env + типизированная валидация env
├── models.py                # ORM-модели
├── schemas.py               # Pydantic-схемы
├── database.py              # Подключение к БД + init_db (роли, админ)
├── security.py              # JWT, get_current_user / get_current_admin
├── auth_utils.py            # Argon2-хеширование паролей
├── helper.py                # BASE_DIR, набор кириллических символов
├── templates_config.py      # Jinja2Templates + фильтры дат
├── init_db.py / migrate.py  # Ручная инициализация / «умная» накатка миграций
├── alembic.ini / alembic/   # Миграции БД
├── routers/                 # HTTP-маршруты
│   ├── auth.py / workshop.py / line.py / printer.py / product.py
│   ├── template.py          # ZPL-шаблоны + предпросмотр
│   ├── print_job.py         # Печать, коды, УИП, очередь, история, публичные ZPL API
│   ├── datamatrix_file.py   # Печать DataMatrix из файла (parse/preview/print)
│   └── user.py / role.py / workshop_user.py
├── crud/                    # CRUD-слои (base + по сущностям)
├── services/
│   ├── print_queue.py       # Очередь печати (воркеры, пачки, резерв прогресса, recovery)
│   ├── print_task_payload.py# Сериализация PrintTask в print_jobs.task_payload
│   ├── preview_renderer.py  # Цепочка превью Labelary → zplr → PIL
│   ├── zpl_pil_renderer.py  # Локальный PIL-рендер ZPL (офлайн-фолбэк)
│   ├── datamatrix_renderer.py # ECC200-рендерер и замена ^BX на ^GF
│   ├── datamatrix_file.py   # Разбор файла кодов, раскладка, сборка ^GFA
│   ├── datamatrix_service.py # Клиент внешнего сервиса кодов
│   ├── uip_service.py       # Проверка УИП в сервисе маркировки
│   ├── codes_pdf.py / codes_text.py # Экспорт кодов в PDF/TXT
│   └── zpl_renderer.py      # Устаревший рендер (zebrash/zebrafy) для legacy-маршрута
├── helpers/
│   ├── printer_drivers.py   # Реестр драйверов типов принтеров (Zebra/TSC/ZPL)
│   ├── printers.py          # Плейсхолдеры, статусы, TCP-отправка
│   ├── responses.py         # AJAX / redirect ответы
│   └── pagination.py        # Константы пагинации
├── templates/               # Jinja2-шаблоны страниц (base.html — оболочка, меню, переходы)
├── static/                  # CSS/JS, документация по ZPL/TSC (static/documents)
├── docs/                    # Подробные заметки по подсистемам (preview, datamatrix, queue, config)
├── tests/                   # pytest (unit + integration) и tests/js (node:test)
├── .github/workflows/ci.yml # CI: ruff, pytest, node --test, миграции на чистой БД
├── requirements.txt / requirements-dev.txt
└── package.json             # Опциональные Node-пакеты для zplr-превью
```

---

## Модель данных

```text
Workshop (цех)
 └── Line (линия)
     └── Printer (IP, порт 9100)
         ├── CodeTemplate (ZPL-шаблон)
         └── PrintJob (задание печати)

Product (артикул, GTIN групповой упаковки, GTIN единицы продукции, срок годности в днях)
 ├── CodeTemplate
 └── PrintJob

User ── Role (admin / editor / user)
User ── WorkshopUser (цех, линия, роль в цеху, активность)
User ── PrintJob
```

Ключевая сущность — **PrintJob**:

| Поле | Описание |
|---|---|
| `batch_number` | Номер партии |
| `marking_date` | Дата маркировки |
| `expiration_date` | Дата окончания срока годности |
| `first_box` / `last_box` | Диапазон номеров коробок |
| `boxes_count` | Количество коробок (`last_box - first_box + 1`) |
| `status` | `pending` / `processing` / `completed` / `failed` / `cancelled` |
| `printed_count` | Прогресс (резервируется вперёд до отправки пачки; для восстановления/at-most-once) |
| `task_payload` | Сжатый JSON с параметрами `PrintTask` для восстановления после рестарта; очищается при завершении |
| `source_file` | Имя файла для печати DataMatrix из файла (иначе `NULL`) |
| `error_message` | Сообщение об ошибке (при `failed`) |
| `completed_at` | Дата завершения |

Срок годности вычисляется автоматически: `expiration_date = marking_date + product.date_expiration`.

---

## Сценарий печати

1. Пользователь открывает страницу **«Печать этикеток»** (`/printing`) — видны продукты, для которых есть активные шаблоны на доступных пользователю принтерах.
2. Выбирает продукт, шаблон и принтер; указывает партию, дату маркировки и диапазон коробок.
3. Сервер создаёт `PrintJob` (статус `pending`), сохраняет параметры `PrintTask` в `task_payload` и помещает задание в очередь печати.
4. Воркер очереди:
   * переводит задание в `processing`;
   * проверяет статус принтера (`~HS`); при паузе — ждёт снятия (до 4 часов), при недоступности — повторяет с экспоненциальной задержкой;
   * перед отправкой пачки резервирует прогресс в БД с запасом на `batch_size` (один коммит на пачку); при обрыве/рестарте остаток пачки пропускается, а не повторяется — дублей нет;
   * для каждой коробки подставляет плейсхолдеры в ZPL-шаблон, заменяет кириллицу на HEX-представление, растеризует DataMatrix (`^BX` → `^GF`) и отправляет на принтер по TCP (пачками через постоянное/новое соединение по типу драйвера);
   * по завершении — статус `completed`, `completed_at`, `task_payload` очищается.
5. При старте сервиса `PrinterQueue.recover_pending()` поднимает из БД задания `pending`/`processing` с `task_payload` и продолжает печать с сохранённого прогресса (без дублей; остаток прерванной пачки пропускается).
6. Остановка задания: на принтер отправляется команда очистки очереди (`~JA` для Zebra), задание получает статус `cancelled`.

---

## Плейсхолдеры шаблона

Подстановка выполняется в `helpers/printers.py` (функция `substitute_placeholders`) — единая для предпросмотра и реальной печати.

| Плейсхолдер | Значение |
|---|---|
| `{gs1_128_marking_date}` | Дата маркировки, `YYMMDD` |
| `{gs1_128_expiry_date}` / `{gs1_128_expiration_date}` | Срок годности, `YYMMDD` |
| `{gs1_128_batch}` / `{gs1_128_batch_number}` | Партия = дата маркировки, `ДДММГГ` |
| `{gs1_128_current_box}` / `{current_box}` | Номер коробки, 5 знаков (`00001`) |
| `{gs1_gtin}` | GTIN как введён; `{gs1_gtin_short}` — без первого символа |
| `{gs1_gs}` | Символ-разделитель GS (ASCII 29) |
| `{marking_date_str}` / `{expiration_date_str}` | Даты в формате `ДД.ММ.ГГ` |
| `{batch_number_str}` | `партия(ДДММГГ)` |
| `{batch_number}` | Номер партии как есть |
| `{datamatrix}` | Код DataMatrix из внешнего сервиса (для шаблонов с флагом «Печатать DataMatrix-коды из внешнего сервиса») |
| `{UIP}` | Содержимое DataMatrix групповой упаковки — GS1-строка без скобок: `01` GTIN групповой упаковки, `11` дата ГГММДД, `10` артикул + 7 нулей, `21` номер коробки (5 знаков), `90` GTIN единицы продукции (см. ниже) |

Плейсхолдеры **УИП** (DataMatrix, формат GS1, Честный Знак):

| Плейсхолдер | Значение |
|---|---|
| `{uip_gtin}` | GTIN единицы продукции (14 цифр) |
| `{uip_marking_date}` | Дата производства, `ГГММДД` |
| `{uip_article}` | Артикул продукта |
| `{uip_batch}` | Серийная часть УИП: с партией — дополняется нулями до 12 знаков; без партии (`uip_include_batch=False`) — нули, а УИП добивается до 32 знаков |

Состав УИП: `{uip_gtin} + {uip_marking_date} + {uip_article} + {uip_batch}`.

Флаг **`uip_include_batch`** — свойство **шаблона печати** (чекбокс «Включать
партию в УИП» при создании/редактировании шаблона), передаётся в
`substitute_placeholders` при печати:

* `True` — партия подставляется в УИП (дополняется нулями до длины серийной части);
* `False` — вместо партии идут нули той же длины.

Серийная часть УИП всегда 12 знаков (артикул + партия/нули), поэтому УИП всегда
ровно **32 знака**: GTIN единицы (14) + дата производства (6) + артикул + серийная часть.

Плейсхолдер **`{UIP}`** (заглавными) — это не составной УИП, а содержимое поля
DataMatrix на групповой упаковке. Пишется прямо в ZPL как данные `^BX`-поля:

```zpl
^FO50,50^BXN,10,200^FD{UIP}^FS
```

Подставляется GS1-строка элементов без скобок (идентификаторы применения —
`01`, `11`, `10`, `21`, `90`):

| AI | Значение |
|---|---|
| `01` | GTIN групповой упаковки (14 цифр) |
| `11` | Дата выработки, `ГГММДД` |
| `10` | Партия = артикул + 7 нулей |
| `21` | Номер коробки, 5 знаков (`00001` для первой) |
| `90` | GTIN потребительской упаковки (14 цифр) |

После полей переменной длины `10` и `21` вставляется разделитель GS (FNC1),
поэтому при чтении сканер корректно разделяет поля. Пример:

```text
01046017510290031126101510134250000000<GS>2102314<GS>9004601751028990
```

Рендерер и печать автоматически заменяют `^BX` на `^GF` (см. раздел
«DataMatrix»), поэтому принтер получает готовый штрихкод.

**Перед печатью** шаблона с `{UIP}` сервис проверяет одноимённый УИП
(`{uip_gtin} + {uip_marking_date} + {uip_article}`, добитый нулями до 32
знаков) в сервисе маркировки: он должен существовать. По умолчанию
**черновик не блокирует** печать; чтобы запретить печать черновика, задайте
`UIP_BLOCK_DRAFT=1` (тогда допустимы все статусы, кроме «Черновик»). Если
УИП нет или сервис недоступен — задание печати не создаётся, пользователь
видит ошибку. Подробнее — раздел «Проверка УИП».

Дополнительно:

* если шаблон не заканчивается на `^XZ`, команда завершения этикетки добавляется автоматически;
* кириллические символы преобразуются в HEX-представление (`_XX`) для совместимости со шрифтами принтера.

---

## Предпросмотр этикетки

Рендер выполняется цепочкой (`services/preview_renderer.py`), в ответе —
заголовок `X-Render-Engine` (`labelary` / `zplr` / `pil`). Подробно —
[`docs/preview.md`](docs/preview.md).

* `POST /templates/preview/render` — основной предпросмотр (подстановка значений, даты в формате `YYMMDD`). Сначала **Labelary** (внешний HTTP, эталонный вид), при недоступности — локальный **zplr** (Node-бридж `zplr_preview_server.mjs`, геометрия/штрихкоды как у Labelary, кириллица шрифтом `RobotoCondensed-Bold.ttf`), в последнюю очередь — **Pillow** (`services/zpl_pil_renderer.py`);
* `POST /templates/preview` — быстрый предпросмотр сырого кода той же цепочкой;
* `POST /templates/preview/render_local` — **устаревший** маршрут через `render_zpl_preview()` (zebrash → zebrafy → PIL).

> Локальный фолбэк zplr **опционален** — требует Node.js (`node`) и зависимости
> `zplr`, `skia-canvas` (`npm i` в корне проекта). Если их нет, цепочка тихо
> переходит на Pillow. `bin/zebrash-renderer` неисполняем (Go-архив `.a`),
> путь zebrash — мёртвый код.

Готовые превью кешируются в памяти (`lru_cache`, `PREVIEW_CACHE_SIZE`, по
умолчанию 32 записи). `LABELARY_TIMEOUT` (по умолчанию 10 с) ограничивает
ожидание Labelary. В конструкторе шаблонов запросы превью дебаунсятся (250 мс)
и отменяются через `AbortController`.

Перед рендером (и перед печатью) DataMatrix-поля `^BX` заменяются растром
`^GF` собственным рендерером — см. [`docs/datamatrix.md`](docs/datamatrix.md).

---

## DataMatrix: коды из внешнего сервиса, УИП и печать из файла

Подробная документация по растеризации, GS1/FNC1, УИП, позиционированию и
публичным API — [`docs/datamatrix.md`](docs/datamatrix.md).

**Коды из внешнего сервиса (живой путь).** Если у шаблона включён флаг
**«Печатать DataMatrix-коды из внешнего сервиса»** (`is_print_gtin_unit`),
при запуске печати коды запрашиваются по UUID продукта
(`Product.external_uuid`) через `GET {CODES_SERVICE_URL}/codes/api/get_codes_for_printer_by_product_uuid/`
с параметрами `uuid_product` и `amount_codes`
(`services/datamatrix_service.py:fetch_datamatrix_codes_by_uuid`). Один код
подставляется в `{datamatrix}` на коробку. Если UUID не задан, кодов нет или
их меньше, чем коробок, — печать **отменяется** с сообщением об ошибке.
Переменные: `CODES_SERVICE_URL` (по умолчанию `http://127.0.0.1:8000`),
`CODES_SERVICE_TOKEN` (fallback на `DATAMATRIX_SERVICE_TOKEN`),
`CODES_SERVICE_TIMEOUT`.

**Важно:** сервис выдаёт **новые коды на каждый запрос**. Поэтому `.txt`/`.pdf`
и печать не запрашивают их дважды: `GET /api/printing/codes/txt` сохраняет
выданные коды в БД (`issued_print_codes`) и возвращает `X-Codes-Token`; страница
печати передаёт его как `codes_token`, а `POST /printing/start` забирает коды по
токену (однократно, TTL 30 мин). Выдача переживает рестарт сервиса;
неиспользованные записи старше 15 дней очищаются автоматически (при старте и
при новой выдаче). Коды также сохраняются в `task_payload` для восстановления
после рестарта.

**Устаревшее:** `fetch_datamatrix_codes()` (`POST` на `DATAMATRIX_SERVICE_URL`)
остался в коде, но живой путь печати его не вызывает; соответствующие
`DATAMATRIX_SERVICE_*` нужны только для него.

**Проверка УИП** для шаблонов с `{UIP}` и **печать DataMatrix из файла**
(`/datamatrix-print`) описаны в [`docs/datamatrix.md`](docs/datamatrix.md).

---

## Проверка УИП в сервисе маркировки

Если в шаблоне есть плейсхолдер `{UIP}`, при запуске печати
(`POST /printing/start`) сервис проверяет УИП в «Системе управления
маркировкой» (`services/uip_service.py`):

* номер УИП собирается как `GTIN единицы + дата производства (ГГММДД) +
  артикул` и добивается нулями справа до 32 знаков;
* запрос — `GET {UIP_SERVICE_URL}/uip/api/v1/status_parties/{number}/`
  (при необходимости — `Authorization: Bearer <UIP_SERVICE_TOKEN>`);
* печать разрешена при любом статусе; по умолчанию **черновик не запрещён**.
  Чтобы вернуть запрет, задайте `UIP_BLOCK_DRAFT=1` — тогда печать в статусе
  «Черновик» (`draft`) блокируется, как и раньше;
* если УИП не найден или сервис недоступен, задание **не создаётся** —
  пользователю показывается ошибка на странице печати (как при нехватке
  кодов DataMatrix).

Проверка выполняется только при печати; предпросмотр работает без обращения
к сервису. Выгрузка TXT/PDF для шаблонов с `{UIP}` тоже не ходит в сервис
кодов: коды собираются локально по продукту, дате маркировки и номерам
коробок (поэтому внешний UUID продукта для них не нужен).

В заголовке «Предпросмотр этикетки» на странице печати для шаблонов с `{UIP}`
показывается бейдж с текущим статусом УИП в сервисе маркировки — он обновляется
при выборе шаблона и смене даты маркировки. Запрос делает авторизованный
эндпоинт `GET /api/printing/uip-status?product_id=...&template_id=...&marking_date=YYYY-MM-DD`;
зелёный бейдж — печать разрешена, красный — УИП не найден (или черновик при
включённом `UIP_BLOCK_DRAFT=1`), жёлтый — сервис проверки недоступен. Для
шаблонов без `{UIP}` бейдж скрыт, запрос статуса не отправляется и печать не
проверяет УИП.
По умолчанию статус «Черновик» печать не блокирует; при `UIP_BLOCK_DRAFT=1`
кнопка «Напечатать» для черновика блокируется.
При наведении на бейдж показывается подсказка с расшифровкой УИП: первые
14 цифр — GTIN, следующие 6 — дата (ГГММДД), остальные 12 — партия, ниже —
статус из сервиса.

Статус для бейджа кешируется на `UIP_STATE_CACHE_TTL` секунд (по умолчанию
30) — переключение полей формы не дёргает внешний сервис каждый раз.
Проверка перед запуском печати (`ensure_uip_active`) не кешируется: решение
о печати всегда принимается по свежему статусу.

Настройки окружения:

```env
UIP_SERVICE_URL=http://172.16.16.27
# UIP_SERVICE_TOKEN=secret-token
# UIP_SERVICE_TIMEOUT=10
# Время кеширования статуса для бейджа, секунды (по умолчанию 30)
# UIP_STATE_CACHE_TTL=30
# Запрещать печать УИП в статусе «Черновик» (0 — разрешать, по умолчанию)
# UIP_BLOCK_DRAFT=0
```

---

## Очередь печати

Реализация — `services/print_queue.py`, подробно —
[`docs/print-queue.md`](docs/print-queue.md).

* воркер очереди создаётся автоматически под каждый принтер при постановке задания (`PRINTER_WORKERS` больше не нужна); задания на разные принтеры печатаются параллельно, на один — строго последовательно;
* повторы: до `max_retries` попыток (у задания печати — 3), экспоненциальная задержка; при паузе принтера — ожидание снятия до 4 часов;
* отмена: команда очистки очереди принтера (`~JA` для Zebra) + статус `cancelled`;
* **прогресс резервируется до отправки пачки**: `printed_count` одним коммитом ставится на `min(i + batch_size, boxes_count)`; при обрыве/рестарте остаток пачки пропускается и не дублируется (at-most-once). Подробности и ограничения — в `docs/print-queue.md`;
* **восстановление после рестарта**: параметры `PrintTask` хранятся в `print_jobs.task_payload` (zlib-JSON, `services/print_task_payload.py`); при старте `PrinterQueue.recover_pending()` поднимает `pending`/`processing` задания, прогресс берётся из `printed_count`, payload очищается при завершении/ошибке/отмене. Задания без/с повреждённым payload помечаются `failed`.

---

## Типы принтеров (драйверы)

Поведение печати для каждого типа принтера описывается **классом-драйвером**
(`helpers/printer_drivers.py`). Драйвер определяет:

* команды статуса, очистки очереди и перезапуска (`~HS`/`~JA`/`~JR` для ZPL,
  `<ESC>!S`/`<ESC>!.`/`<ESC>!C` для TSC);
* способ отправки: `batch_send` — пачками, каждая пачка своим TCP-подключением.
  Для TSC/PEX это требование (одно соединение одновременно); для ZPL — ограничение
  очереди: пачки по `batch_size`, «впереди» реальной печати не больше
  `buffer_limit` этикеток, поэтому медленный принтер не «заливается» очередью;
* контроль очереди: `mileage_gate` — ожидание печати по пробегу (аппликаторы TSC),
  `buffer_control` — по числу форматов (`formats`, ZPL `~HS`) или флагу
  переполнения (`full_flag`, TSC).

Встроенные драйверы:

| Ключ (`printer_type`) | Драйвер | Поведение |
|---|---|---|
| `zebra` | `ZebraDriver` | Пачки по `batch_size`, одно постоянное TCP-соединение на задание, гейт очереди по `~HS eee` |
| `tsc` | `TscDriver` | Пачки, отдельное соединение на пачку, гейт по пробегу `~!@`, статус `<ESC>!S` |
| `zpl` | `GenericZplDriver` | Как Zebra, для ZPL-совместимых принтеров (Honeywell, Datamax, Argox) |

Пример: `batch_size=5`, всего 50 этикеток — отправляем пачками по 5, следующая
пачка уходит только когда принтер напечатал этикетки прошлых пачек (в очереди
принтера остаётся не больше `buffer_limit` этикеток «впереди»).

**Как добавить новый тип принтера:**

1. Реализуйте подкласс `PrinterDriver` в `helpers/printer_drivers.py` — переопределите
   нужные команды и флаги (можно наследовать от `ZebraDriver`/`TscDriver`);
2. зарегистрируйте его: `register_driver(MyDriver())` в конце модуля.

Больше ничего менять не нужно: валидация (`schemas.py`, `routers/printer.py`),
список типов в форме добавления принтера, метки в интерфейсе и логика очереди
печати (`services/print_queue.py`) работают через реестр автоматически.

---

## API и страницы

**Служебные:** `GET /api/health`, `GET /api/info`, Swagger UI — `/api/docs`, ReDoc — `/api/redoc`, OpenAPI — `/api/openapi.json`.

**Страницы:** `/` (главная), `/printing` (печать этикеток), `/printing/history` (история), `/datamatrix-print` (DataMatrix из файла), `/workshops`, `/lines`, `/printers`, `/printers/control` (контроль принтеров), `/products`, `/templates`, `/users`, `/roles`, `/workshop-users`.

**API печати:** `POST /printing/start`, `POST /api/printing/jobs/{job_id}/stop`, `GET /api/printing/jobs/user`, `GET /api/printing/jobs/active`, `GET /api/printing/template/{product_id}`, `GET /api/printing/printers`, `GET /api/printing/templates`, `GET /api/printing/uip-status`, `GET /api/printing/codes/txt`, `GET /api/printing/codes/pdf`, `POST /api/datamatrix/parse|preview|print`.

**Публичные (без авторизации):** `GET /api/printing/zpl?gtin=...`, `GET /api/printing/zpl-unit?gtin_unit=...`, `GET /api/printing/templates-for-gtin?gtin=...&label_type=group|unit`.

**API управления принтерами:** `POST /api/printers/{id}/status`, `POST /api/printers/{id}/clear-queue`, `POST /api/printers/{id}/restart`, `POST /api/printers/{id}/pause`, `POST /api/printers/{id}/resume`, `POST /api/printers/{id}/contrast` (JSON `{"value": N}`), `POST /api/printers/{id}/speed` (JSON `{"value": N}`).

Диапазоны значений зависят от типа принтера: Zebra — контраст 0–30 (`print.darkness`), скорость 1–14 дюймов/с (`print.speed`); TSC — контраст 0–15 (`DENSITY`), скорость 1–6 (`SPEED`). Пауза/возобновление: Zebra — SGD `device.pause_print`, TSC — команды `PAUSE`/`RESUME` (TSPL2).

---

## Установка и запуск

```bash
git clone <repository-url>
cd PrintingMachine
python -m venv .venv

# Windows:
.venv\Scripts\activate
# Linux/macOS:
# source .venv/bin/activate

pip install -r requirements.txt
```

### Настройка окружения (`.env`)

Все переменные читаются в `config.py` (единая загрузка `.env` + проверка типов;
ошибка в значении — `ConfigError` при старте). Полный справочник со всеми
переменными и значениями по умолчанию — [`docs/configuration.md`](docs/configuration.md).

Минимальный пример:

```env
# База данных (PostgreSQL)
DB_USER=postgres
DB_PASSWORD=password
DB_HOST=localhost
DB_PORT=5432
DB_NAME=printing_machine
# DATABASE_URL=postgresql+asyncpg://postgres:password@localhost:5432/printing_machine

# Администратор (создаётся при первой инициализации БД)
ADMIN_LOGIN=admin
ADMIN_PASSWORD=admin
ADMIN_EMAIL=admin@example.com

# Приложение
DEBUG=True
SERVICE_HOST=0.0.0.0
SERVICE_PORT=8000
SECRET_KEY=change-me
# Время жизни сессии в минутах; 0 (по умолчанию) — бессрочная сессия (токен без exp)
# ACCESS_TOKEN_EXPIRE_MINUTES=0
# ALLOWED_ORIGINS=https://print.example.com,https://admin.example.com

# Сервис кодов DataMatrix по UUID продукта (шаблоны с is_print_gtin_unit)
# CODES_SERVICE_URL=http://127.0.0.1:8000
# CODES_SERVICE_TOKEN=secret-token
# CODES_SERVICE_TIMEOUT=10

# Сервис проверки УИП (шаблоны с {UIP})
UIP_SERVICE_URL=http://172.16.16.27
# UIP_SERVICE_TOKEN=secret-token
# UIP_SERVICE_TIMEOUT=10
# UIP_BLOCK_DRAFT=0
# UIP_STATE_CACHE_TTL=30

# Предпросмотр и рендер
# LABELARY_TIMEOUT=10
# PREVIEW_CACHE_SIZE=32
# ZPLR_TEXT_SCALE=0.66
# ZPLR_FONT=static/fonts/RobotoCondensed-Bold.ttf

# Очередь/принтеры
# TSC_SEND_TIMEOUT=15.0
# TSC_MILEAGE_TIMEOUT=2.0
# TSC_MILEAGE_POLL=0.5
# TSC_CLEAR_SETTLE=1.0
# ZEBRA_DPI=203 / TSC_DPI=203 / PRINTER_DPI=203
# TSC_MILEAGE_PER_LABEL= (дюймы на этикетку, опционально)
```

> **Важно:** перед боевым использованием смените пароль администратора по умолчанию и `SECRET_KEY`.

### База данных и миграции

* **при старте сервиса миграции применяются автоматически** (`python migrate.py` внутри `lifespan`), затем инициализируются базовые роли (`admin`, `editor`, `user`) и администратор;
* `migrate.py` — «умная» накатка, покрывает три случая:
  1. пустая БД — создаёт полную актуальную схему и помечает alembic на `head`;
  2. БД без таблицы `alembic_version` (восстановлена из дампа / создана вручную) — по маркерам схемы определяет ревизию, делает `stamp` и применяет остаток;
  3. обычная БД — просто `alembic upgrade head`.
* ручные команды (при разработке):
  ```bash
  python -m alembic revision --autogenerate -m "описание изменения"   # создать миграцию по изменениям моделей
  python -m alembic upgrade head                                       # применить миграции
  python migrate.py                                                    # «умная» накатка (см. выше)
  ```
* ручная инициализация БД: `python init_db.py`.

### Запуск

```bash
uvicorn main:app --reload
```

На Windows (сервер/рабочая станция) удобнее `run.bat` в корне проекта: он сам
находит `.venv` рядом со скриптом, **обновляет зависимости** (`pip install -r
requirements.txt` — чтобы не падать на отсутствующих библиотеках вроде
`python-barcode`), включает UTF-8 для читаемых логов и запускает uvicorn на
`0.0.0.0:8111`; при падении окно не закрывается — видно текст ошибки.

После запуска: Swagger UI — `http://localhost:8000/api/docs`.

---

## Тестирование и CI

```bash
pip install -r requirements-dev.txt   # requirements.txt + ruff
python -m pytest -q                   # unit-тесты; интеграционные требуют PostgreSQL
python -m pytest tests/services/test_datamatrix_renderer.py -v
ruff check .
ruff format --check .
npm test                              # фронтенд-тесты (Node встроенный node:test, без npm-зависимостей)
```

### Контрактные тесты внешних сервисов (опционально)

Проверяют реальные сервисы кодов DataMatrix и маркировки (УИП); в CI и по
умолчанию пропускаются, т.к. обращаются к внешним сервисам и расходуют коды:

```bash
RUN_CONTRACT_TESTS=1 \
CODES_SERVICE_URL=https://... CODES_SERVICE_TOKEN=... \
CONTRACT_CODES_UUID=<uuid продукта во внешнем сервисе> \
UIP_SERVICE_URL=http://... UIP_SERVICE_TOKEN=... \
CONTRACT_UIP_NUMBER=<32-значный УИП> \
python -m pytest tests/integration/test_external_contracts.py -v
```

* `tests/integration/` создаёт временные БД, поднимает фейковые TCP-принтеры
  Zebra/TSC и проверяет полный цикл печати DataMatrix-шаблона, восстановление
  прерванного задания, TSC-пачки, печать из файла, отмену, обрыв пачки,
  HTTP-сценарии кодов TXT/`codes_token`, ошибки сервиса кодов, статус/блокировку
  УИП и ожидание снятия паузы принтера. Если PostgreSQL недоступен — тесты
  пропускаются (skip), в CI работают против сервиса Postgres.
* Фронтенд-тесты (`tests/js/`, `npm test`) используют встроенный `node:test` и
  лёгкий DOM-стаб без внешних npm-зависимостей; покрывают модалки/валидацию
  форм, страницу печати DataMatrix из файла, логику редактора шаблонов и
  предпросмотра, страницу печати этикеток (детали ошибок, УИП, скачивание кодов),
  мобильное меню и индикатор перехода между страницами.
* CI (`.github/workflows/ci.yml`, GitHub Actions): `ruff check`,
  `ruff format --check`, pytest против PostgreSQL 16, `node --test` для
  фронтенда, затем проверка миграций на чистой БД:
  `alembic upgrade head` с пустой БД (вся историческая цепочка),
  `migrate.py` на сброшенной пустой БД (создаёт схему через `init_db()` и ставит
  `stamp head`), плюс `alembic downgrade -1` и `alembic upgrade head` для
  последней ревизии.
* `alembic downgrade base` через старые ревизии не поддерживается (в исторических
  миграциях есть `drop_constraint(None, ...)`); для отката используйте дамп/новую
  БД.

---

## Безопасность

* JWT (HS256), токен в cookie `access_token`; время жизни — `ACCESS_TOKEN_EXPIRE_MINUTES` (0 по умолчанию = бессрочный токен без `exp`);
* пароли — Argon2 (passlib);
* роли: Admin (полный доступ), Editor (шаблоны и печать), User (только печать);
* CORS: `ALLOWED_ORIGINS` — список доменов через запятую; пусто = только same-origin запросы; `*` допустим только без credentials;
* вне режима DEBUG включается редирект на HTTPS;
* при первом входе используйте стандартный пароль администратора с осторожностью (в логах выводится предупреждение).

---

## Логирование

* запуск и остановка сервиса и очереди печати;
* инициализация БД;
* события печати: создание задания, отправка этикеток, ошибки сети, повторные попытки, отмена.

---

## Лицензия

Проект распространяется под лицензией [MIT](LICENSE).
