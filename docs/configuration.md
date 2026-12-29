# Конфигурация и переменные окружения

Все переменные окружения читаются в **`config.py`** — единой точке:

* `.env` из корня проекта загружается явно (`load_dotenv`), переменные
  окружения процесса имеют приоритет (важно для CI/прода);
* типы и диапазоны валидируются (`env_str`, `env_int`, `env_float`,
  `env_bool`, `env_list`); некорректное значение поднимает `ConfigError` ещё
  при импорте;
* остальные модули (`database.py`, `security.py`, `main.py`, сервисы,
  `migrate.py`, фикстуры, `alembic/env.py`) импортируют константы из
  `config.py` и **не вызывают `os.getenv` напрямую**;
* `.env` в `.gitignore`, `.env.example` нет; ниже — полный справочник.

## База данных и администратор

| Переменная | По умолчанию | Описание |
|---|---|---|
| `DB_USER` | `postgres` | Пользователь PostgreSQL |
| `DB_PASSWORD` | `` | Пароль |
| `DB_HOST` | `localhost` | Хост |
| `DB_PORT` | `5432` | Порт (1–65535) |
| `DB_NAME` | `database` | Имя БД |
| `DATABASE_URL` | собирается из `DB_*` | Полный async-URL; для Alembic `+asyncpg` заменяется на `+psycopg2` |
| `ADMIN_LOGIN` | `admin` | Логин администратора, создаваемого при старте |
| `ADMIN_PASSWORD` | `admin` | Пароль администратора |
| `ADMIN_EMAIL` | `admin@example.ru` | Email администратора |

## Приложение и безопасность

| Переменная | По умолчанию | Описание |
|---|---|---|
| `DEBUG` | `True` | Режим отладки; вне DEBUG включается HTTPS-редирект |
| `SERVICE_HOST` | `0.0.0.0` | Хост запуска `python main.py` / `run.bat` |
| `SERVICE_PORT` | `8000` (в `run.bat` — `8111`) | Порт |
| `ALLOWED_ORIGINS` | пусто | Домены CORS через запятую; пусто — только same-origin; `*` допустим только без credentials |
| `SECRET_KEY` | встроенный dev-ключ | Ключ подписи JWT — **сменить в проде** |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `0` | Время жизни сессии в минутах; `0` — бессрочный токен (без `exp`) |

## Предпросмотр

| Переменная | По умолчанию | Описание |
|---|---|---|
| `LABELARY_TIMEOUT` | `10` | Таймаут внешнего Labelary, сек |
| `PREVIEW_CACHE_SIZE` | `32` | Размер `lru_cache` готовых превью |
| `ZPLR_TEXT_SCALE` | `0.66` | Масштаб текста локального zplr |
| `ZPLR_FONT` | `static/fonts/RobotoCondensed-Bold.ttf` | Шрифт zplr |
| `ZEBRASH_BINARY` | `bin/zebrash-renderer` | Путь для legacy `zpl_renderer.py` (бинарник нерабочий, см. `docs/preview.md`) |

## Сервис кодов DataMatrix и УИП

| Переменная | По умолчанию | Описание |
|---|---|---|
| `CODES_SERVICE_URL` | `http://127.0.0.1:8000` | Базовый URL сервиса кодов по UUID продукта |
| `CODES_SERVICE_TOKEN` | = `DATAMATRIX_SERVICE_TOKEN` | Bearer-токен сервиса кодов |
| `CODES_SERVICE_TIMEOUT` | `10` | Таймаут, сек |
| `DATAMATRIX_SERVICE_URL` | пусто | Только для legacy `fetch_datamatrix_codes()` (живой путь не использует) |
| `DATAMATRIX_SERVICE_TOKEN` | пусто | Токен legacy-сервиса / fallback для `CODES_SERVICE_TOKEN` |
| `DATAMATRIX_SERVICE_TIMEOUT` | `10` | Таймаут legacy-сервиса |
| `UIP_SERVICE_URL` | `http://172.16.16.27` | Сервис проверки УИП |
| `UIP_SERVICE_TOKEN` | пусто | Bearer-токен сервиса УИП |
| `UIP_SERVICE_TIMEOUT` | `10` | Таймаут, сек |
| `UIP_STATE_CACHE_TTL` | `30` | Кеш статуса для бейджа, сек; `0` отключает |
| `UIP_BLOCK_DRAFT` | `0` | `1` — запрещать печать УИП в статусе `draft` |

## Очередь печати и принтеры

| Переменная | По умолчанию | Описание |
|---|---|---|
| `TSC_SEND_TIMEOUT` | `15.0` | Таймаут отправки одной этикетки, сек |
| `TSC_MILEAGE_TIMEOUT` | `2.0` | Таймаут запроса пробега `~!@`, сек |
| `TSC_MILEAGE_POLL` | `0.5` | Интервал опроса пробега, сек |
| `TSC_CLEAR_SETTLE` | `1.0` | Пауза после очистки очереди TSC, сек |
| `ZEBRA_DPI` / `TSC_DPI` / `PRINTER_DPI` | `203` | DPI принтера для расчётов (PDF, длина этикетки); читаются в момент вызова через `config.printer_dpi()` |
| `TSC_MILEAGE_PER_LABEL` | не задано | Явная длина этикетки TSC в дюймах (переопределяет расчёт из `^LL`) |

## Проверка конфигурации

```bash
# посмотреть значения после загрузки .env
python -c "import config; print(config.DB_HOST, config.DB_NAME)"
```

Некорректные значения (например, `SERVICE_PORT=abc`, `UIP_BLOCK_DRAFT=maybe`,
отрицательный таймаут) приведут к `ConfigError` при импорте `config`.
