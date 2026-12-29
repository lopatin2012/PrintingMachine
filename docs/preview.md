# Предпросмотр этикеток (ZPL → PNG)

Основной код — `services/preview_renderer.py`, маршруты — `routers/template.py`.

## Цепочка рендера

`render_preview_png()` пробует движки по очереди и возвращает `(png_bytes, engine)`;
имя движка отдаётся в HTTP-заголовке `X-Render-Engine`:

1. **`labelary`** — внешний HTTP-сервис Labelary (даёт эталонный вид этикетки).
   Ограничен `LABELARY_TIMEOUT` (по умолчанию 10 с).
2. **`zplr`** — локальный Node-бридж `zplr_preview_server.mjs` (пакеты `zplr` и
   `skia-canvas` из `package.json` в корне). Геометрия и штрихкоды как у Labelary,
   кириллица — шрифтом `RobotoCondensed-Bold.ttf`.
   **Опционален**: без `node` и `npm i` в корне шаг молча пропускается.
3. **`pil`** — гарантированный офлайн-фолбэк `render_zpl_to_png()`
   (`services/zpl_pil_renderer.py`): Pillow + `python-barcode` (Code128/GS1-128),
   `pylibdmtx` (DataMatrix), текст с кириллицей, `^GB`. **Не рисует `^GF`**, не
   понимает `^CI28`/`^A@` и неизвестные команды; неподдерживаемые штрихкоды
   заменяет заглушкой.

Маршруты:

* `POST /templates/preview/render` — основной (UI): подстановка плейсхолдеров,
  цепочка Labelary → zplr → PIL;
* `POST /templates/preview` — предпросмотр сырого ZPL той же цепочкой;
* `POST /templates/preview/render_local` — **устаревший** маршрут через
  `render_zpl_preview()` (`services/zpl_renderer.py`: zebrash → zebrafy → PIL).

## Что важно не сломать

* `bin/zebrash-renderer` — **не исполняемый файл** (Go-архив `.a`), путь zebrash
  в `services/zpl_renderer.py` — мёртвый код; не пытаться «починить» его.
* Кириллица в ZPL при печати преобразуется в HEX (`_XX`) в
  `helpers/printers.py:replace_cyrillic_in_zpl()`; предпросмотр конвертацию
  **не** делает и рендерит UTF-8 как есть.
* `substitute_placeholders()` (`helpers/printers.py`) — общая для предпросмотра
  и печати.
* Перед рендером превью и печатью DataMatrix-поля `^BX` заменяются растром
  `^GF` (`services/datamatrix_renderer.py`), см. `docs/datamatrix.md`.
* Готовые превью кешируются в памяти (`lru_cache`, `PREVIEW_CACHE_SIZE`,
  по умолчанию 32). В редакторе шаблонов запросы дебаунсятся (250 мс) и
  отменяются через `AbortController`.

## Переменные окружения

Читаются в `config.py`: `LABELARY_TIMEOUT`, `PREVIEW_CACHE_SIZE`,
`ZPLR_TEXT_SCALE`, `ZPLR_FONT`, `ZEBRASH_BINARY`.
