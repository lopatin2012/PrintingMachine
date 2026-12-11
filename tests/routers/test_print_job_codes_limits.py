"""Лимиты выгрузки кодов DataMatrix (PDF/TXT) и текст ошибок на фронтенде.

Регрессия: партия на 9500 коробок упиралась в ``le=5000`` у параметра
``amount`` — сервис отвечал 422, а страница печати показывала оператору
«Не удалось скачать коды DataMatrix: [object Object]» и не запускала печать
(печать DataMatrix-этикеток блокируется, если файл с кодами не скачался).
"""

from pathlib import Path

import pytest
from fastapi import HTTPException

from routers.print_job import (
    MAX_CODES_PDF_DOWNLOAD,
    MAX_CODES_TXT_DOWNLOAD,
    ensure_codes_amount,
)

PRINT_JOBS_HTML = (
    Path(__file__).resolve().parents[2] / 'templates' / 'print_jobs.html'
)


def read_print_jobs_html() -> str:
    return PRINT_JOBS_HTML.read_text(encoding='utf-8')


def test_txt_limit_allows_large_batches():
    # Именно этот размер партии не давал скачать коды (2026-12: 9500 коробок).
    assert MAX_CODES_TXT_DOWNLOAD >= 9500
    ensure_codes_amount(9500, limit=MAX_CODES_TXT_DOWNLOAD, kind='TXT')


def test_pdf_limit_is_not_below_old_behaviour():
    # PDF строится постранично в памяти, но лимит не должен стать строже,
    # чем был (раньше было 5000).
    assert MAX_CODES_PDF_DOWNLOAD >= 5000
    ensure_codes_amount(5000, limit=MAX_CODES_PDF_DOWNLOAD, kind='PDF')


def test_amount_over_limit_returns_russian_400():
    with pytest.raises(HTTPException) as exc:
        ensure_codes_amount(
            MAX_CODES_TXT_DOWNLOAD + 1,
            limit=MAX_CODES_TXT_DOWNLOAD,
            kind='TXT',
        )
    assert exc.value.status_code == 400
    assert 'не более' in exc.value.detail
    # Объект в detail не попадает — иначе фронтенд показал бы [object Object].
    assert isinstance(exc.value.detail, str)


def test_amount_over_limit_includes_hint():
    with pytest.raises(HTTPException) as exc:
        ensure_codes_amount(
            MAX_CODES_PDF_DOWNLOAD + 1,
            limit=MAX_CODES_PDF_DOWNLOAD,
            kind='PDF',
            hint='Выгружайте TXT',
        )
    assert 'PDF' in exc.value.detail
    assert 'Выгружайте TXT' in exc.value.detail


def test_frontend_parses_error_detail_objects():
    html = read_print_jobs_html()
    # Есть разбор detail (строка/массив ошибок валидации/объект)...
    assert 'function detailToMessage(detail, fallback)' in html
    # ...и им пользуются обе выгрузки кодов.
    assert html.count('msg = detailToMessage(data && data.detail, msg);') == 2
    # Старое «сырое» присваивание, дававшее [object Object], не вернулось.
    assert 'if (data && data.detail) msg = data.detail;' not in html


def test_print_blocks_when_codes_not_downloaded():
    # Печать DataMatrix-этикеток не запускается без файла с кодами.
    html = read_print_jobs_html()
    assert 'const codesDownloaded = await downloadCodesTxt();' in html
    assert 'if (!codesDownloaded) {' in html
