# test_datamatrix_file_router.py
"""Тесты роутера печати DataMatrix из файла без БД и сети.

Проверяем данные принтера для страницы, раскладку с разрешением принтера и
схему задания без продукта/шаблона.
"""

import asyncio
import io
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from fastapi import UploadFile

from routers.datamatrix_file import (
    FilePrintRequest,
    LabelSettings,
    _layout_for,
    _printer_payload,
    parse_datamatrix_file,
)
from schemas import PrintJobCreate
from services.datamatrix_file import layout_dpi


def _fake_printer():
    line = SimpleNamespace(name='Линия 1')
    return SimpleNamespace(
        id=uuid4(),
        name='Zebra ZD421',
        printer_type='zebra',
        ip_address='10.0.0.15',
        port_address=9100,
        line=line,
    )


def test_printer_payload_contains_ip_port_and_dpi():
    printer = _fake_printer()

    payload = _printer_payload(printer)

    assert payload['id'] == str(printer.id)
    assert payload['name'] == 'Zebra ZD421'
    assert payload['printer_type'] == 'zebra'
    assert payload['type_label']
    assert payload['line_name'] == 'Линия 1'
    assert payload['ip_address'] == '10.0.0.15'
    assert payload['port_address'] == 9100
    assert payload['dpi'] == layout_dpi('zebra')


def test_layout_for_uses_printer_dpi():
    printer = _fake_printer()

    layout = _layout_for(printer, LabelSettings(width_mm=58, height_mm=40, module_dots=6))

    assert layout.width_mm == 58
    assert layout.height_mm == 40
    assert layout.module_dots == 6
    assert layout.dpi == layout_dpi('zebra')


def test_file_print_job_schema_allows_no_product_and_template():
    job = PrintJobCreate(
        user_id=uuid4(),
        printer_id=uuid4(),
        batch_number='codes.csv',
        source_file='codes.csv',
        marking_date=date.today(),
        expiration_date=date.today(),
        first_box=1,
        last_box=3,
        boxes_count=3,
        status='pending',
    )

    assert job.product_id is None
    assert job.template_id is None
    assert job.source_file == 'codes.csv'
    assert job.boxes_count == 3


def test_parse_endpoint_accepts_more_than_20000_codes():
    count = 20001
    raw = '\n'.join(f'CODE{index:06d}' for index in range(count)).encode('utf-8')
    upload = UploadFile(io.BytesIO(raw), filename='big.txt')

    result = asyncio.run(
        parse_datamatrix_file(
            file=upload,
            current_user=SimpleNamespace(login='tester'),
        )
    )

    assert result['success'] is True
    assert result['count'] == count
    assert len(result['codes']) == count
    assert result['codes'][0] == 'CODE000000'
    assert result['codes'][-1] == 'CODE020000'


def test_file_print_request_accepts_more_than_20000_codes():
    codes = ['CODE'] * 20001
    request = FilePrintRequest(printer_id=uuid4(), codes=codes)

    assert len(request.codes) == 20001
