# config.py
"""Единая конфигурация приложения.

Все переменные окружения читаются здесь, в одном месте, с явной загрузкой
``.env`` из корня проекта и проверкой типов/диапазонов. Остальные модули
импортируют готовые константы/функции, а не вызывают ``os.getenv`` напрямую.
"""

import math
import os
from pathlib import Path

from dotenv import load_dotenv


# Корень проекта (config.py лежит в корне проекта).
CONFIG_BASE_DIR = Path(__file__).resolve().parent

# Явная загрузка .env. Переменные, уже заданные в окружении (CI/прод), имеют
# приоритет (load_dotenv по умолчанию не перезаписывает существующие).
_ENV_FILE = CONFIG_BASE_DIR / '.env'
if _ENV_FILE.exists():
    load_dotenv(dotenv_path=_ENV_FILE)


class ConfigError(ValueError):
    """Некорректное значение переменной окружения."""


def env_str(name: str, default: str = '', *, strip: bool = True) -> str:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip() if strip else raw


def env_int(
    name: str,
    default: int,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as e:
        raise ConfigError(f'{name} должно быть целым числом, получено {raw!r}') from e
    if min_value is not None and value < min_value:
        raise ConfigError(f'{name} должно быть >= {min_value}, получено {value}')
    if max_value is not None and value > max_value:
        raise ConfigError(f'{name} должно быть <= {max_value}, получено {value}')
    return value


def env_float(
    name: str,
    default: float,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError as e:
        raise ConfigError(f'{name} должно быть числом, получено {raw!r}') from e
    if not math.isfinite(value):
        raise ConfigError(f'{name} должно быть конечным числом, получено {raw!r}')
    if min_value is not None and value < min_value:
        raise ConfigError(f'{name} должно быть >= {min_value}, получено {value}')
    if max_value is not None and value > max_value:
        raise ConfigError(f'{name} должно быть <= {max_value}, получено {value}')
    return value


_TRUE_VALUES = ('1', 'true', 'yes', 'on')
_FALSE_VALUES = ('0', 'false', 'no', 'off')


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    raise ConfigError(
        f'{name} должно быть логическим (1/0, true/false, yes/no, on/off), '
        f'получено {raw!r}'
    )


def env_list(name: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    raw = os.getenv(name)
    if raw is None:
        return tuple(default)
    return tuple(item.strip() for item in raw.split(',') if item.strip())


# ── База данных ─────────────────────────────────────────────────────────────
DB_USER = env_str('DB_USER', 'postgres')
DB_PASSWORD = env_str('DB_PASSWORD', '', strip=False)
DB_HOST = env_str('DB_HOST', 'localhost')
DB_PORT = env_int('DB_PORT', 5432, min_value=1, max_value=65535)
DB_NAME = env_str('DB_NAME', 'database')

DATABASE_URL = env_str('DATABASE_URL', '') or (
    f'postgresql+asyncpg://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}'
)

# Администратор, создаваемый при старте.
ADMIN_LOGIN = env_str('ADMIN_LOGIN', 'admin')
ADMIN_PASSWORD = env_str('ADMIN_PASSWORD', 'admin', strip=False)
ADMIN_EMAIL = env_str('ADMIN_EMAIL', 'admin@example.ru')

# ── Сервис / веб ────────────────────────────────────────────────────────────
IS_DEBUG = env_bool('DEBUG', True)
SERVICE_HOST = env_str('SERVICE_HOST', '0.0.0.0')
SERVICE_PORT = env_int('SERVICE_PORT', 8000, min_value=1, max_value=65535)
ALLOWED_ORIGINS = env_list('ALLOWED_ORIGINS')

SECRET_KEY = env_str('SECRET_KEY', '90d0574d11647998cfe986d20553fa00')
ACCESS_TOKEN_EXPIRE_MINUTES = env_int(
    'ACCESS_TOKEN_EXPIRE_MINUTES', 0, min_value=0,
)

# ── Рендер превью ───────────────────────────────────────────────────────────
LABELARY_TIMEOUT = env_float('LABELARY_TIMEOUT', 10.0, min_value=0.0)
PREVIEW_CACHE_SIZE = env_int('PREVIEW_CACHE_SIZE', 32, min_value=0)
ZPLR_TEXT_SCALE = env_float('ZPLR_TEXT_SCALE', 0.66, min_value=0.01)
ZPLR_FONT = env_str(
    'ZPLR_FONT',
    str(CONFIG_BASE_DIR / 'static' / 'fonts' / 'RobotoCondensed-Bold.ttf'),
)

# Путь к бинарнику zebrash (опциональный локальный движок рендера превью).
ZEBRASH_BINARY = env_str(
    'ZEBRASH_BINARY',
    str(CONFIG_BASE_DIR / 'bin' / 'zebrash-renderer'),
)

ZPL_RENDER_DEFAULTS = {
    'width_mm': 101.6,  # 4dm
    'height_mm': 152.4,  # 6dm
    'dpmm': 8,  # 203 DPI
    'timeout_sec': 10,
}

# ── Внешние сервисы: УИП и коды DataMatrix ──────────────────────────────────
UIP_SERVICE_URL = env_str('UIP_SERVICE_URL', 'http://172.16.16.27').rstrip('/')
UIP_SERVICE_TOKEN = env_str('UIP_SERVICE_TOKEN', '')
UIP_SERVICE_TIMEOUT = env_float('UIP_SERVICE_TIMEOUT', 10.0, min_value=0.0)
UIP_STATE_CACHE_TTL = env_float('UIP_STATE_CACHE_TTL', 30.0, min_value=0.0)
UIP_BLOCK_DRAFT = env_bool('UIP_BLOCK_DRAFT', False)

DATAMATRIX_SERVICE_URL = env_str('DATAMATRIX_SERVICE_URL', '').rstrip('/')
DATAMATRIX_SERVICE_TOKEN = env_str('DATAMATRIX_SERVICE_TOKEN', '')
DATAMATRIX_SERVICE_TIMEOUT = env_float(
    'DATAMATRIX_SERVICE_TIMEOUT', 10.0, min_value=0.0,
)
CODES_SERVICE_URL = env_str(
    'CODES_SERVICE_URL', 'http://127.0.0.1:8000',
).rstrip('/')
CODES_SERVICE_TOKEN = env_str('CODES_SERVICE_TOKEN', DATAMATRIX_SERVICE_TOKEN)
CODES_SERVICE_TIMEOUT = env_float('CODES_SERVICE_TIMEOUT', 10.0, min_value=0.0)

# ── Очередь печати / принтеры ───────────────────────────────────────────────
TSC_SEND_TIMEOUT = env_float('TSC_SEND_TIMEOUT', 15.0, min_value=0.1)
TSC_MILEAGE_TIMEOUT = env_float('TSC_MILEAGE_TIMEOUT', 2.0, min_value=0.1)
TSC_MILEAGE_POLL = env_float('TSC_MILEAGE_POLL', 0.5, min_value=0.01)
TSC_CLEAR_SETTLE = env_float('TSC_CLEAR_SETTLE', 1.0, min_value=0.0)

DEFAULT_PRINTER_DPI = 203


def printer_dpi(printer_type: str = 'zebra', default: int = DEFAULT_PRINTER_DPI) -> int:
    """DPI принтера из env (ZEBRA_DPI/TSC_DPI или общий PRINTER_DPI).

    Читается в момент вызова: значение могут менять тесты/окружение без
    перезагрузки модулей. Некорректное значение — фолбэк на default.
    """
    env_name = 'TSC_DPI' if (printer_type or '').strip().lower() == 'tsc' else 'ZEBRA_DPI'
    raw = os.getenv(env_name)
    if raw is None or not raw.strip():
        raw = os.getenv('PRINTER_DPI')
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def tsc_mileage_per_label():
    """Переопределение длины этикетки TSC в дюймах (None — не задано)."""
    raw = os.getenv('TSC_MILEAGE_PER_LABEL')
    if raw is None or not raw.strip():
        return None
    try:
        return float(raw.strip())
    except ValueError as e:
        raise ConfigError(
            f'TSC_MILEAGE_PER_LABEL должно быть числом, получено {raw!r}'
        ) from e
