# DataMatrix: рендер, коды, УИП, шаблоны и печать из файла

## Растеризация `^BX` → `^GF`

DataMatrix **не кодируется принтером/движками**: поле `^BX` заменяется готовым
растром `^GF`, который строит собственный ECC200-рендерер
`services/datamatrix_renderer.py`.

* В предпросмотре: `replace_datamatrix_with_graphics()` вызывается в
  `services/preview_renderer.py`.
* При печати: `services/print_queue.py:rasterize_datamatrix()` →
  `replace_datamatrix_with_graphics()` перед отправкой на принтер. Так Zebra не
  получает `^BX` с escape/GS-символами и не печатает пустые стикеры.
* Если DataMatrix-полей нет или символ не закодирован — ZPL возвращается без
  изменений (ошибка рендера не должна срывать печать).

### GS1 / FNC1

* GS1-строка (AI `01` + GTIN14 или явный ZPL-escape `\1`) кодируется как GS1
  Data Matrix с ведущим FNC1 через `pystrich` (чистый Python порт Zint):
  `libdmtx 0.7.4` из `pylibdmtx` не умеет FNC1. Триггер —
  `services/datamatrix_renderer.py:is_gs1_data`.
* Ведущий FNC1 добавляется **ровно один раз**: ведущие GS (`\x1d`) и
  ZPL-escape (`\1`/`_1`) в начале кода нормализуются перед кодированием.
* Печать DataMatrix из файла: внутренний GS (`\x1d`) остаётся буквальным
  GS-байтом без второго FNC1 (`internal_fnc1=False` в
  `services/datamatrix_file.py`).
* `{UIP}` в предпросмотре и печати: только один ведущий FNC1, оба внутренних GS
  остаются буквальными GS-байтами (`mark_uip=True` → `UIP_DM_MARKER` →
  `internal_fnc1=False`).
* Поле `{datamatrix}` и остальные DataMatrix в шаблонах кодируют внутренние
  разделители как FNC1.
* Коды из сервиса кодов печатаются как есть, **без срезания AI `01`**: строка
  `01`+GTIN14+… становится GS1 Data Matrix с ведущим FNC1, поэтому `.txt` и
  этикетка содержат один и тот же код (`.txt` содержит `\x1d` там, где в
  символе FNC1).

## Коды DataMatrix из внешнего сервиса (живой путь)

Шаблон с флагом `is_print_gtin_unit` («Печатать DataMatrix-коды из внешнего
сервиса») печатает по одному коду на коробку в плейсхолдер `{datamatrix}`
(индекс коробки — `task.datamatrix_codes[i]`).

* Источник — `services/datamatrix_service.py:fetch_datamatrix_codes_by_uuid()`:
  `GET {CODES_SERVICE_URL}/codes/api/get_codes_for_printer_by_product_uuid/`
  с параметрами `uuid_product` (из `Product.external_uuid`) и `amount_codes`
  (при необходимости `issued=1`); токен — `CODES_SERVICE_TOKEN`
  (по умолчанию падает на `DATAMATRIX_SERVICE_TOKEN`).
* Если у продукта нет `external_uuid`, либо сервис вернул 0 / меньше кодов, чем
  коробок, либо недоступен — задание **не создаётся/отменяется** с понятной
  ошибкой (пустые DataMatrix не печатаются).
* **Сервис выдаёт НОВЫЕ коды на каждый запрос.** Поэтому `.txt`/`.pdf` и печать
  не должны запрашивать их дважды:
  * `GET /api/printing/codes/txt` сохраняет выданные коды в БД
    (`issued_print_codes`, `services/issued_codes.py:store_codes_for_print`) и
    возвращает токен в заголовке `X-Codes-Token`;
  * страница печати передаёт его полем `codes_token`;
  * `POST /printing/start` забирает коды по токену (`take_codes_for_print`,
    однократно, TTL `CODES_TOKEN_TTL` = 30 мин; при несовпадении продукта,
    шаблона, первой коробки или количества коды запрашиваются заново).
  * Выдача переживает рестарт сервиса (хранится в PostgreSQL). Неиспользованные
    записи старше **15 дней** (`CODES_RETENTION_DAYS`) удаляются при старте
    сервиса и при каждой новой выдаче.
* Коды входят в `PrintTask.datamatrix_codes` и сохраняются в
  `print_jobs.task_payload`, поэтому после рестарта сервиса задание
  продолжается с теми же кодами по тем же номерам коробок.

**Устаревшее:** `fetch_datamatrix_codes()` (POST на `DATAMATRIX_SERVICE_URL`)
остался в коде, но живой путь печати его **не вызывает**. Переменные
`DATAMATRIX_SERVICE_URL/TOKEN/TIMEOUT` нужны только для него.

## УИП (`{UIP}`) и сервис маркировки

* `{UIP}` (заглавными) — содержимое группового DataMatrix: GS1-строка
  `01<GTIN group>11<ГГММДД>10<артикул + 7 нулей><GS>21<коробка><GS>90<GTIN unit>`.
  Ведущий `01` делает строку GS1 DataMatrix для `is_gs1_data` (в отличие от
  старого 32-символьного `{uip_*}`).
* 32-символьный УИП = GTIN единицы (14) + дата ГГММДД (6) + артикул + серийная
  часть до 12 знаков (партия или нули; флаг шаблона `uip_include_batch`).
* Если в шаблоне есть `{UIP}`, `POST /printing/start` собирает УИП и вызывает
  `services/uip_service.py:ensure_uip_active` →
  `GET {UIP_SERVICE_URL}/uip/api/v1/status_parties/{number}/` (по умолчанию
  `http://172.16.16.27`, токен `UIP_SERVICE_TOKEN`).
  * по умолчанию `draft` разрешён (`UIP_BLOCK_DRAFT=0`); при
    `UIP_BLOCK_DRAFT=1` запрещён только `draft`, остальные статусы (`closed`,
    `deleted`, `archived`, …) разрешены;
  * УИП нет / сервис недоступен → задание не создаётся, показывается
    `/printing?error=...`; предпросмотр сервис не опрашивает.
* TXT/PDF для шаблонов с `{UIP}` собирают коды локально
  (`helpers/printers.py:build_uip_codes`, query params `marking_date`/`first_box`)
  и не требуют `Product.external_uuid`.
* Бейдж статуса УИП на `/printing` обновляется через
  `GET /api/printing/uip-status` (`services/uip_service.py:get_uip_state`;
  всегда 200: `ok`/`forbidden`/`not_found`/`error`), кеш —
  `UIP_STATE_CACHE_TTL` (30 с); `ensure_uip_active` не кешируется. Кнопка
  «Напечатать» блокируется для `draft` только при `UIP_BLOCK_DRAFT=1`.
  Шаблоны без `{UIP}` сервис маркировки не опрашивают.

## Позиционирование DataMatrix в редакторе

Ответы предпросмотра/рендера содержат заголовок `X-DM-Layout` — JSON раскладки
полей DataMatrix от `routers/template.py:build_dm_layout_header`; фронтенд
рисует по нему рамки/координаты. Флаг шаблона `disable_dm_positioning`
отключает overlay (заголовок не отдаётся).

## Печать DataMatrix из файла (NiceLabel-подобная)

`GET /datamatrix-print` (с авторизацией): загрузка TXT/CSV, выбор доступного
принтера, размер этикетки/модуль/смещения X/Y, локальный предпросмотр, печать
тестовых этикеток и остатка.

* Парсинг/раскладка/ZPL/превью — `services/datamatrix_file.py`; каждая этикетка
  строится как готовый растр `^GFA` (без `^BX`).
* Очередь предварительно проверяет каждый код (кодируется и помещается в
  этикетку) до печати — пустые стикеры не печатаются.
* Тестовые коды исключаются из полной печати на клиенте (`sent`/`testCodes` в
  `static/js/datamatrix_file_print.js`); после полной печати все коды помечаются
  отправленными.
* Количество кодов и размер файла не ограничены.
* Настройки принтера/размера/модуля/смещений хранятся в `localStorage`
  (`datamatrix_file_print_settings_v1`); блок «Принтер и этикетка» свёрнут по
  умолчанию (`<details>`).
* `PrintJob.product_id`/`template_id` для таких заданий nullable, имя файла —
  в `source_file` (миграция `e5f6a7b8c9d0`). Роутер:
  `routers/datamatrix_file.py` (`/api/datamatrix/parse|preview|print`).

## Публичные эндпоинты (без авторизации)

* `GET /api/printing/zpl?gtin=...` — шаблон `group` по групповому GTIN;
* `GET /api/printing/zpl-unit?gtin_unit=...` — шаблон `unit` по GTIN единицы;
  product data из БД, `batch_number`/`marking_date`/`first_box` — query params;
  `expiration_date=YYYY-MM-DD` переопределяет расчётный срок годности
  (`marking_date + product.date_expiration`);
* оба принимают `template_id` (приоритет над `printer_id`), без него берётся
  самый новый активный шаблон нужного назначения;
* `GET /api/printing/templates-for-gtin?gtin=...&label_type=group|unit` —
  активные шаблоны продукта (`id`, `name`, `printer_name`, `created_at`,
  `has_datamatrix_s`: есть ли `{datamatrix_s}`, `^BXN` или `^BXR` — терминал
  заменит образец на реальный КИН). Старый `/api/printing/templates` —
  авторизованный, принимает `product_id`.
