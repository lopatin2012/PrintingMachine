# services/uip_service.py
"""Клиент сервиса проверки УИП («Система управления маркировкой»).

Перед печатью шаблонов с плейсхолдером {UIP} сервис проверяет, что УИП
(GTIN единицы + дата производства ГГММДД + артикул, добитый нулями до
32 знаков) зарегистрирован в «Системе управления маркировкой» и находится
в допустимом статусе.

Протокол (без авторизации, проверено на 172.16.16.27):

    GET {UIP_SERVICE_URL}/uip/api/v1/status_parties/{number}/

    200 — УИП найден: {"number", "status", "status_display",
                       "is_active": true, "detail": null}
    404 — УИП нет либо он недействующий; в теле — те же поля с
          "is_active": false и человекочитаемым "detail"/"status_display".

Переменные окружения:
    UIP_SERVICE_URL     — базовый адрес сервиса (по умолчанию
                          http://172.16.16.27)
    UIP_SERVICE_TOKEN   — Bearer-токен, если сервис его требует (не задан —
                          заголовок Authorization не отправляется)
    UIP_SERVICE_TIMEOUT — таймаут запроса в секундах (по умолчанию 10)
"""

import logging
import os
import time
from datetime import date

import httpx

from helpers.printers import UIP_TARGET_LENGTH

logger = logging.getLogger(__name__)

# Базовый адрес сервиса маркировки и путь проверки статуса УИП.
UIP_SERVICE_URL = os.getenv(
    'UIP_SERVICE_URL', 'http://172.16.16.27',
).strip().rstrip('/')
UIP_SERVICE_TOKEN = os.getenv('UIP_SERVICE_TOKEN', '').strip()
UIP_SERVICE_TIMEOUT = float(os.getenv('UIP_SERVICE_TIMEOUT', '10'))
# Кеш статуса для бейджа в интерфейсе: статус меняется редко, а запрос к
# внешнему сервису занимает 1–2 секунды. 0 отключает кеш.
UIP_STATE_CACHE_TTL = float(os.getenv('UIP_STATE_CACHE_TTL', '30'))
_state_cache: dict[str, tuple[float, dict]] = {}

UIP_STATUS_PATH = '/uip/api/v1/status_parties/{number}/'

# Запрещать ли печать, если УИП находится в статусе «Черновик».
# По умолчанию запрет выключен (черновик можно печатать). Чтобы вернуть
# запрет, задайте UIP_BLOCK_DRAFT=1 в окружении.
UIP_BLOCK_DRAFT = os.getenv('UIP_BLOCK_DRAFT', '0').strip().lower() in (
    '1', 'true', 'yes', 'on',
)
FORBIDDEN_UIP_STATUSES = (
    frozenset({'draft'}) if UIP_BLOCK_DRAFT else frozenset()
)

# Русские подписи статусов (как в app_report.models.PartyStatusChoices).
UIP_STATUS_LABELS = {
    'draft': 'Черновик',
    'reserved_cz': 'Зарезервирован',
    'reserved_local': 'Перезарезервирован',
    'registered': 'Зарегистрирован',
    'closed': 'Закрыт',
    'deleted': 'Удалён',
    'archived': 'В архиве',
}


class UIPServiceError(Exception):
    """Ошибка проверки УИП: сервис недоступен, УИП не найден или запрещён."""


def uip_status_label(status: str | None) -> str:
    """Русская подпись статуса УИП (неизвестный статус — как есть)."""
    if not status:
        return 'неизвестен'
    return UIP_STATUS_LABELS.get(status, status)


def build_uip(
    gtin_unit: str,
    marking_date: date | str,
    article: str,
) -> str:
    """Собирает номер УИП: GTIN единицы + дата ГГММДД + артикул.

    Результат всегда ровно UIP_TARGET_LENGTH (32) знака: лишние символы
    отбрасываются, недостающие добиваются нулями справа — так же, как УИП
    хранится в сервисе маркировки.
    """
    gtin = (gtin_unit or '').strip()
    article = (article or '').strip()

    if not gtin:
        raise UIPServiceError(
            'Не задан GTIN единицы продукции — невозможно сформировать УИП.',
        )
    if not article:
        raise UIPServiceError(
            'Не задан артикул продукта — невозможно сформировать УИП.',
        )

    if isinstance(marking_date, str):
        date_part = marking_date.strip()
    else:
        date_part = marking_date.strftime('%y%m%d')

    return (gtin + date_part + article)[:UIP_TARGET_LENGTH].ljust(
        UIP_TARGET_LENGTH, '0',
    )


async def _fetch_status(number: str) -> tuple[int, object]:
    """Делает GET к сервису маркировки и возвращает (HTTP-код, JSON).

    Бросает UIPServiceError только при сетевой ошибке; HTTP-коды и тело
    разбирает вызывающий код (проверке печати и бейджу в интерфейсе нужны
    разные реакции на 404).
    """
    url = f'{UIP_SERVICE_URL}{UIP_STATUS_PATH.format(number=number)}'
    headers = {'Accept': 'application/json'}
    if UIP_SERVICE_TOKEN:
        headers['Authorization'] = f'Bearer {UIP_SERVICE_TOKEN}'

    try:
        async with httpx.AsyncClient(timeout=UIP_SERVICE_TIMEOUT) as client:
            response = await client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        logger.warning('Сервис проверки УИП недоступен (%s): %s', url, exc)
        raise UIPServiceError(
            f'Сервис проверки УИП недоступен ({UIP_SERVICE_URL}): {exc}',
        ) from exc

    try:
        data = response.json()
    except ValueError:
        data = None

    return response.status_code, data


async def check_uip_status(uip: str) -> dict:
    """Запрашивает у сервиса маркировки сведения о УИП.

    Возвращает JSON-ответ сервиса для действующего УИП. Для отсутствующего
    или недействующего УИП, а также при недоступности сервиса бросает
    UIPServiceError с понятным пользователю сообщением.
    """
    number = (uip or '').strip()
    if not number:
        raise UIPServiceError('Не задан номер УИП для проверки.')

    status_code, data = await _fetch_status(number)

    if status_code == 404:
        status = data.get('status') if isinstance(data, dict) else None
        if status == 'draft' and not UIP_BLOCK_DRAFT:
            logger.warning(
                'УИП %s не активен (черновик), но печать разрешена: '
                'UIP_BLOCK_DRAFT=0', number,
            )
            return data
        raise UIPServiceError(_not_found_message(number, data))

    if status_code >= 400:
        detail = data.get('detail') if isinstance(data, dict) else None
        message = f'Ошибка сервиса проверки УИП: HTTP {status_code}'
        if detail:
            message = f'{message} — {detail}'
        raise UIPServiceError(message)

    if not isinstance(data, dict):
        raise UIPServiceError(
            f'Сервис проверки УИП вернул неожиданный ответ для УИП {number}.',
        )

    return data


async def get_uip_state(uip: str) -> dict:
    """Возвращает состояние УИП для показа в интерфейсе (без исключений).

    Результат кешируется на UIP_STATE_CACHE_TTL секунд (по умолчанию 30):
    бейдж и подсказка не дёргают внешний сервис при каждом изменении даты.
    Сетевые ошибки не кешируются.

    Ключи результата:
        uip          — номер УИП;
        found        — найден ли УИП в сервисе;
        status       — код статуса (registered, draft, ...);
        status_label — русская подпись статуса;
        printable    — разрешена ли печать (по умолчанию черновик разрешён;
                       запрет включается через UIP_BLOCK_DRAFT);
        state        — ok / forbidden / not_found / error;
        message      — пояснение для подсказки.
    """
    number = (uip or '').strip()
    if not number:
        return await _get_uip_state_uncached(number)

    if UIP_STATE_CACHE_TTL > 0:
        cached = _state_cache.get(number)
        if cached and cached[0] > time.monotonic():
            return dict(cached[1])

    state = await _get_uip_state_uncached(number)

    if UIP_STATE_CACHE_TTL > 0 and state.get('state') != 'error':
        _state_cache[number] = (time.monotonic() + UIP_STATE_CACHE_TTL, state)
        if len(_state_cache) > 256:
            now = time.monotonic()
            for key in [k for k, (expires, _) in _state_cache.items() if expires <= now]:
                _state_cache.pop(key, None)

    return state


async def _get_uip_state_uncached(number: str) -> dict:
    """Запрос состояния УИП без кеша (см. :func:`get_uip_state`)."""
    state = {
        'uip': number,
        'found': False,
        'status': None,
        'status_label': None,
        'printable': False,
        'state': 'error',
        'message': '',
    }
    if not number:
        state['message'] = 'Не задан номер УИП для проверки.'
        return state

    try:
        status_code, data = await _fetch_status(number)
    except UIPServiceError as exc:
        state['message'] = str(exc)
        return state

    status = data.get('status') if isinstance(data, dict) else None
    status_display = data.get('status_display') if isinstance(data, dict) else None
    state['status'] = status
    if status:
        state['status_label'] = status_display or uip_status_label(status)
    else:
        state['status_label'] = status_display

    if status_code == 404:
        if status == 'draft' and not UIP_BLOCK_DRAFT:
            # Черновик не активен в сервисе, но запрет печати отключён:
            # показываем статус, однако не блокируем печать.
            state['printable'] = True
            state['state'] = 'ok'
            state['message'] = (
                f'УИП {number} в сервисе маркировки в статусе '
                f'«{state["status_label"]}» (не активен) — печать разрешена.'
            )
            return state
        state['message'] = _not_found_message(number, data)
        state['state'] = 'forbidden' if status else 'not_found'
        return state

    if status_code >= 400:
        detail = data.get('detail') if isinstance(data, dict) else None
        message = f'Ошибка сервиса проверки УИП: HTTP {status_code}'
        if detail:
            message = f'{message} — {detail}'
        state['message'] = message
        return state

    if not isinstance(data, dict):
        state['message'] = (
            f'Сервис проверки УИП вернул неожиданный ответ для УИП {number}.'
        )
        return state

    state['found'] = True
    state['printable'] = status not in FORBIDDEN_UIP_STATUSES
    if state['printable']:
        state['state'] = 'ok'
        state['message'] = (
            f'УИП {number} подтверждён сервисом маркировки '
            f'(статус «{state["status_label"]}»).'
        )
    else:
        state['state'] = 'forbidden'
        state['message'] = (
            f'УИП {number} в сервисе маркировки в статусе '
            f'«{state["status_label"]}» — печать запрещена. '
            'Допустимы все статусы, кроме черновика.'
        )
    return state


def _not_found_message(number: str, data) -> str:
    """Сообщение для 404: УИП не найден или находится в недопустимом статусе."""
    status_display = None
    detail = None
    if isinstance(data, dict):
        status_display = data.get('status_display')
        detail = data.get('detail')

    if status_display:
        message = f'УИП {number} нельзя печатать: статус «{status_display}»'
        if detail:
            message = f'{message} ({detail})'
        return message

    return detail or f'УИП {number} не найден в сервисе маркировки.'


async def ensure_uip_active(
    *,
    gtin_unit: str,
    marking_date: date | str,
    article: str,
) -> dict:
    """Проверяет, что УИП продукта существует и находится в допустимом статусе.

    Возвращает ответ сервиса при успехе; иначе бросает UIPServiceError.
    """
    uip = build_uip(gtin_unit, marking_date, article)
    data = await check_uip_status(uip)

    status = data.get('status')
    if status in FORBIDDEN_UIP_STATUSES:
        raise UIPServiceError(
            f'УИП {uip} в сервисе маркировки в статусе '
            f'«{uip_status_label(status)}» — печать запрещена. '
            'Допустимы все статусы, кроме черновика.',
        )

    logger.info(
        'УИП %s подтверждён сервисом маркировки (статус %s)',
        uip, uip_status_label(status),
    )
    return data
