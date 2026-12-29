"""Коды DataMatrix: печать должна использовать ту же выдачу, что ушла в .txt.

Регрессия: сервис кодов выдаёт НОВЫЕ коды на каждый запрос. Пока .txt
скачивался одним запросом, а печать делала второй — на этикетках оказывались
коды, которых нет в файле. Теперь выдача запоминается и передаётся в форму
печати токеном (``codes_token``).
"""

import time
from pathlib import Path

import pytest

from routers import print_job as pj

PRINT_JOBS_HTML = Path(__file__).resolve().parents[2] / 'templates' / 'print_jobs.html'

CODES = ['046017510257772150J=p:\x1d93ynMO', '04601751025777215BHQnC\x1d93eQlA']
PARAMS = dict(
    user_id='u-1',
    product_id='p-1',
    template_id='t-1',
    first_box=1,
    amount=len(CODES),
)


@pytest.fixture(autouse=True)
def _clean_cache():
    pj._CODES_CACHE.clear()
    yield
    pj._CODES_CACHE.clear()


def read_print_jobs_html() -> str:
    return PRINT_JOBS_HTML.read_text(encoding='utf-8')


def test_stored_codes_are_returned_for_print():
    token = pj.store_codes_for_print(
        CODES,
        user_id='u-1',
        product_id='p-1',
        template_id='t-1',
        first_box=1,
    )
    assert pj.take_codes_for_print(token, **PARAMS) == CODES


def test_token_is_one_time():
    token = pj.store_codes_for_print(
        CODES,
        user_id='u-1',
        product_id='p-1',
        template_id='t-1',
        first_box=1,
    )
    assert pj.take_codes_for_print(token, **PARAMS) == CODES
    # Повторно те же коды не выдаются: печать запросит новые у сервиса.
    assert pj.take_codes_for_print(token, **PARAMS) is None


@pytest.mark.parametrize(
    'override',
    [
        {'user_id': 'u-2'},
        {'product_id': 'p-2'},
        {'template_id': 't-2'},
        {'first_box': 5},
        {'amount': 3},  # количество кодов не совпадает с печатью
    ],
)
def test_mismatched_print_params_ignore_token(override):
    token = pj.store_codes_for_print(
        CODES,
        user_id='u-1',
        product_id='p-1',
        template_id='t-1',
        first_box=1,
    )
    params = {**PARAMS, **override}
    assert pj.take_codes_for_print(token, **params) is None


def test_unknown_or_empty_token_ignored():
    assert pj.take_codes_for_print('', **PARAMS) is None
    assert pj.take_codes_for_print(None, **PARAMS) is None
    assert pj.take_codes_for_print('nope', **PARAMS) is None


def test_expired_token_ignored(monkeypatch):
    token = pj.store_codes_for_print(
        CODES,
        user_id='u-1',
        product_id='p-1',
        template_id='t-1',
        first_box=1,
    )
    later = time.monotonic() + pj.CODES_TOKEN_TTL + 1
    monkeypatch.setattr(pj.time, 'monotonic', lambda: later)
    assert pj.take_codes_for_print(token, **PARAMS) is None


def test_form_passes_codes_token_to_print():
    html = read_print_jobs_html()
    # Токен уезжает в форме запуска печати...
    assert 'name="codes_token"' in html
    assert "getElementById('codesToken')" in html
    # ...и берётся из заголовка ответа выгрузки кодов.
    assert "resp.headers.get('X-Codes-Token')" in html
