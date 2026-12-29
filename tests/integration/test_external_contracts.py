# tests/integration/test_external_contracts.py
"""Опциональные контрактные тесты реальных внешних сервисов.

Запускаются только осознанно (в CI пропускаются), потому что обращаются к
реальным сервисам и могут расходовать коды:

    RUN_CONTRACT_TESTS=1 \
    CODES_SERVICE_URL=https://... CODES_SERVICE_TOKEN=... \
    CONTRACT_CODES_UUID=<uuid продукта во внешнем сервисе> \
    UIP_SERVICE_URL=http://... UIP_SERVICE_TOKEN=... \
    CONTRACT_UIP_NUMBER=<32-значный УИП> \
    python -m pytest tests/integration/test_external_contracts.py -v
"""

import asyncio
import os

import pytest

from services.datamatrix_service import fetch_datamatrix_codes_by_uuid
from services.uip_service import get_uip_state

pytestmark = pytest.mark.skipif(
    os.getenv('RUN_CONTRACT_TESTS', '').strip() != '1',
    reason='Контрактные тесты требуют RUN_CONTRACT_TESTS=1 и настроенные сервисы',
)


def test_codes_service_issues_codes_contract():
    """Сервис кодов по UUID продукта отвечает списком строк."""
    external_uuid = os.getenv('CONTRACT_CODES_UUID', '').strip()
    if not external_uuid:
        pytest.skip('CONTRACT_CODES_UUID не задан')
    codes = asyncio.run(
        fetch_datamatrix_codes_by_uuid(
            external_uuid=external_uuid,
            amount_codes=1,
        )
    )
    assert isinstance(codes, list)
    for code in codes:
        assert isinstance(code, str) and code
    if codes:
        # Коды DataMatrix маркировки обычно GS1; проверяем базовый контракт
        # непустой строки без пробелов/переводов строк.
        assert codes[0] == codes[0].strip()
        assert '\n' not in codes[0] and '\r' not in codes[0]


def test_uip_service_status_contract():
    """Сервис маркировки отвечает по УИП и возвращает известное состояние."""
    number = os.getenv('CONTRACT_UIP_NUMBER', '').strip()
    if not number:
        pytest.skip('CONTRACT_UIP_NUMBER не задан')
    state = asyncio.run(get_uip_state(number))
    assert isinstance(state, dict)
    for key in ('uip', 'found', 'status', 'status_label', 'printable', 'state', 'message'):
        assert key in state
    assert state['uip'] == number
    assert state['state'] in ('ok', 'forbidden', 'not_found'), state.get('message')
    if state['found']:
        assert state['status']
        assert isinstance(state['status_label'], str)
        assert isinstance(state['printable'], bool)
