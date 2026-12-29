# test_uip_service.py
"""Тесты клиента сервиса проверки УИП (services/uip_service.py).

Проверяем сборку номера УИП, разбор ответов сервиса маркировки и
разрешённые/запрещённые статусы — без реальной сети (httpx.AsyncClient
подменяется фейком).
"""

import asyncio
from datetime import date

import pytest

from services import uip_service as svc
from services.uip_service import (
    UIPServiceError,
    build_uip,
    check_uip_status,
    ensure_uip_active,
    get_uip_state,
)

GTIN_UNIT = '04601751014733'
ARTICLE = '90934'
MARKING_DATE = date(2026, 12, 13)
UIP = '04601751014733261213909340000000'


class _FakeResponse:
    def __init__(self, payload=None, status_code=200, raise_exc=None):
        self._payload = payload
        self.status_code = status_code
        self._raise_exc = raise_exc

    def json(self):
        if self._raise_exc is not None:
            raise self._raise_exc
        return self._payload


class _FakeClient:
    """Фейковый AsyncClient с записью последнего GET."""

    last_get = None
    response = None
    raise_exc = None

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, headers=None):
        _FakeClient.last_get = {'url': url, 'headers': headers}
        if _FakeClient.raise_exc is not None:
            raise _FakeClient.raise_exc
        return _FakeClient.response


@pytest.fixture(autouse=True)
def _patch_client(monkeypatch):
    _FakeClient.last_get = None
    _FakeClient.response = None
    _FakeClient.raise_exc = None
    monkeypatch.setattr(svc.httpx, 'AsyncClient', _FakeClient)
    monkeypatch.setattr(svc, 'UIP_SERVICE_TOKEN', '')
    svc._state_cache.clear()
    yield


def _run(coro):
    return asyncio.run(coro)


# ─── build_uip ───────────────────────────────────────────────────────────────


def test_build_uip_matches_service_format():
    assert build_uip(GTIN_UNIT, MARKING_DATE, ARTICLE) == UIP
    assert len(UIP) == 32


def test_build_uip_pads_short_article_with_zeros():
    uip = build_uip(GTIN_UNIT, MARKING_DATE, '1')
    assert uip == '046017510147332612131' + '0' * 11
    assert len(uip) == 32


def test_build_uip_truncates_overlong_parts():
    uip = build_uip(GTIN_UNIT, MARKING_DATE, '9' * 30)
    assert len(uip) == 32
    assert uip.startswith('04601751014733261213')


def test_build_uip_accepts_string_date():
    assert build_uip(GTIN_UNIT, '261213', ARTICLE) == UIP


def test_build_uip_requires_gtin_unit():
    with pytest.raises(UIPServiceError, match='GTIN единицы'):
        build_uip('   ', MARKING_DATE, ARTICLE)


def test_build_uip_requires_article():
    with pytest.raises(UIPServiceError, match='артикул'):
        build_uip(GTIN_UNIT, MARKING_DATE, '  ')


# ─── check_uip_status ────────────────────────────────────────────────────────


def test_check_returns_service_payload():
    payload = {
        'number': UIP,
        'status': 'registered',
        'status_display': 'Зарегистрирован',
        'is_active': True,
        'detail': None,
    }
    _FakeClient.response = _FakeResponse(payload)

    data = _run(check_uip_status(UIP))

    assert data == payload
    assert _FakeClient.last_get['url'].endswith(f'/uip/api/v1/status_parties/{UIP}/')
    assert 'Authorization' not in _FakeClient.last_get['headers']


def test_check_sends_token_when_configured(monkeypatch):
    monkeypatch.setattr(svc, 'UIP_SERVICE_TOKEN', 'secret')
    _FakeClient.response = _FakeResponse({'status': 'registered'})

    _run(check_uip_status(UIP))

    assert _FakeClient.last_get['headers']['Authorization'] == 'Bearer secret'


def test_check_not_found_uses_detail():
    _FakeClient.response = _FakeResponse(
        {'number': UIP, 'is_active': False, 'detail': 'УИП не найден в системе'},
        status_code=404,
    )
    with pytest.raises(UIPServiceError, match='не найден в системе'):
        _run(check_uip_status(UIP))


def test_check_inactive_draft_allowed_by_default():
    """Черновик (404) не мешает печати, пока UIP_BLOCK_DRAFT выключен."""
    payload = {
        'number': UIP,
        'status': 'draft',
        'status_display': 'Черновик',
        'is_active': False,
        'detail': 'УИП находится в статусе черновика',
    }
    _FakeClient.response = _FakeResponse(payload, status_code=404)

    assert _run(check_uip_status(UIP)) == payload


def test_check_inactive_draft_reports_status_when_block_enabled(monkeypatch):
    monkeypatch.setattr(svc, 'UIP_BLOCK_DRAFT', True)
    _FakeClient.response = _FakeResponse(
        {
            'number': UIP,
            'status': 'draft',
            'status_display': 'Черновик',
            'is_active': False,
            'detail': 'УИП находится в статусе черновика',
        },
        status_code=404,
    )
    with pytest.raises(UIPServiceError, match='Черновик'):
        _run(check_uip_status(UIP))


def test_check_http_error_without_json():
    _FakeClient.response = _FakeResponse(raise_exc=ValueError('not json'), status_code=500)
    with pytest.raises(UIPServiceError, match='HTTP 500'):
        _run(check_uip_status(UIP))


def test_check_service_unreachable():
    _FakeClient.raise_exc = svc.httpx.ConnectError('connection refused')
    with pytest.raises(UIPServiceError, match='недоступен'):
        _run(check_uip_status(UIP))


def test_check_requires_number():
    with pytest.raises(UIPServiceError):
        _run(check_uip_status('   '))
    assert _FakeClient.last_get is None


# ─── get_uip_state (бейдж в интерфейсе) ────────────────────────────────────


def test_state_ok_for_registered():
    _FakeClient.response = _FakeResponse(
        {
            'number': UIP,
            'status': 'registered',
            'status_display': 'Зарегистрирован',
            'is_active': True,
            'detail': None,
        }
    )

    state = _run(get_uip_state(UIP))

    assert state['state'] == 'ok'
    assert state['found'] is True
    assert state['printable'] is True
    assert state['status_label'] == 'Зарегистрирован'
    assert UIP in state['message']


def test_state_ok_for_draft_in_404_when_block_disabled():
    _FakeClient.response = _FakeResponse(
        {
            'number': UIP,
            'status': 'draft',
            'status_display': 'Черновик',
            'is_active': False,
            'detail': 'УИП находится в статусе черновика',
        },
        status_code=404,
    )

    state = _run(get_uip_state(UIP))

    assert state['state'] == 'ok'
    assert state['printable'] is True
    assert state['status'] == 'draft'
    assert state['status_label'] == 'Черновик'


def test_state_forbidden_for_draft_in_404_when_block_enabled(monkeypatch):
    monkeypatch.setattr(svc, 'UIP_BLOCK_DRAFT', True)
    _FakeClient.response = _FakeResponse(
        {
            'number': UIP,
            'status': 'draft',
            'status_display': 'Черновик',
            'is_active': False,
            'detail': 'УИП находится в статусе черновика',
        },
        status_code=404,
    )

    state = _run(get_uip_state(UIP))

    assert state['state'] == 'forbidden'
    assert state['printable'] is False
    assert state['status'] == 'draft'


def test_state_not_found_without_status():
    _FakeClient.response = _FakeResponse(
        {'number': UIP, 'is_active': False, 'detail': 'УИП не найден в системе'},
        status_code=404,
    )

    state = _run(get_uip_state(UIP))

    assert state['state'] == 'not_found'
    assert state['found'] is False
    assert state['printable'] is False
    assert 'не найден' in state['message']


def test_state_ok_for_draft_when_block_disabled():
    """По умолчанию запрет черновика выключен: печать разрешена."""
    _FakeClient.response = _FakeResponse({'status': 'draft'})

    state = _run(get_uip_state(UIP))

    assert state['state'] == 'ok'
    assert state['printable'] is True
    assert state['status_label'] == 'Черновик'


def test_state_forbidden_for_draft_when_block_enabled(monkeypatch):
    monkeypatch.setattr(svc, 'FORBIDDEN_UIP_STATUSES', frozenset({'draft'}))
    _FakeClient.response = _FakeResponse({'status': 'draft'})

    state = _run(get_uip_state(UIP))

    assert state['state'] == 'forbidden'
    assert state['printable'] is False


def test_state_error_when_service_unreachable():
    _FakeClient.raise_exc = svc.httpx.ConnectError('connection refused')

    state = _run(get_uip_state(UIP))

    assert state['state'] == 'error'
    assert state['printable'] is False
    assert 'недоступен' in state['message']


def test_state_error_for_empty_number():
    state = _run(get_uip_state('   '))

    assert state['state'] == 'error'
    assert _FakeClient.last_get is None


# ─── ensure_uip_active ───────────────────────────────────────────────────────


@pytest.mark.parametrize('status', sorted(set(svc.UIP_STATUS_LABELS) - svc.FORBIDDEN_UIP_STATUSES))
def test_ensure_allows_statuses_not_forbidden(status):
    _FakeClient.response = _FakeResponse({'status': status})
    data = _run(
        ensure_uip_active(
            gtin_unit=GTIN_UNIT,
            marking_date=MARKING_DATE,
            article=ARTICLE,
        )
    )
    assert data['status'] == status
    assert _FakeClient.last_get['url'].endswith(f'/status_parties/{UIP}/')


def test_ensure_allows_draft_by_default():
    """Пока запрет черновика отключён, задание печати не блокируется."""
    _FakeClient.response = _FakeResponse({'status': 'draft'})
    data = _run(
        ensure_uip_active(
            gtin_unit=GTIN_UNIT,
            marking_date=MARKING_DATE,
            article=ARTICLE,
        )
    )
    assert data['status'] == 'draft'


def test_ensure_allows_inactive_draft_by_default():
    """404 с черновиком — печать разрешена, пока запрет выключен."""
    _FakeClient.response = _FakeResponse(
        {'status': 'draft', 'status_display': 'Черновик', 'is_active': False},
        status_code=404,
    )
    data = _run(
        ensure_uip_active(
            gtin_unit=GTIN_UNIT,
            marking_date=MARKING_DATE,
            article=ARTICLE,
        )
    )
    assert data['status'] == 'draft'


def test_ensure_rejects_draft_when_block_enabled(monkeypatch):
    monkeypatch.setattr(svc, 'FORBIDDEN_UIP_STATUSES', frozenset({'draft'}))
    _FakeClient.response = _FakeResponse({'status': 'draft'})
    with pytest.raises(UIPServiceError, match='Черновик'):
        _run(
            ensure_uip_active(
                gtin_unit=GTIN_UNIT,
                marking_date=MARKING_DATE,
                article=ARTICLE,
            )
        )


def test_ensure_uses_built_uip():
    _FakeClient.response = _FakeResponse({'status': 'registered'})
    _run(
        ensure_uip_active(
            gtin_unit=f'  {GTIN_UNIT}  ',
            marking_date=MARKING_DATE,
            article=f' {ARTICLE} ',
        )
    )
    assert UIP in _FakeClient.last_get['url']


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
