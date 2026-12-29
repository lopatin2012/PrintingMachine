"""Токен выдачи кодов DataMatrix: HTML-форма печати.

Коды из .txt и печать используют одну выдачу (токен в скрытом поле
``codes_token``). Серверная часть перенесена в БД и тестируется интеграционно
в ``tests/integration/test_issued_codes.py``.
"""

from pathlib import Path

PRINT_JOBS_HTML = Path(__file__).resolve().parents[2] / 'templates' / 'print_jobs.html'


def read_print_jobs_html() -> str:
    return PRINT_JOBS_HTML.read_text(encoding='utf-8')


def test_form_passes_codes_token_to_print():
    html = read_print_jobs_html()
    assert 'name="codes_token"' in html
    assert "getElementById('codesToken')" in html
    assert "resp.headers.get('X-Codes-Token')" in html
