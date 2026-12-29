# test_task_payload.py
"""Тесты сериализации PrintTask для восстановления очереди после рестарта."""

from datetime import date
from uuid import uuid4

import pytest

from services.datamatrix_file import LabelLayout
from services.print_queue import PrintTask
from services.print_task_payload import (
    TaskPayloadError,
    deserialize_task_payload,
    serialize_task_payload,
)


def _template_task():
    return PrintTask(
        job_id=uuid4(),
        zpl_code='^XA^FO10,10^FD{datamatrix}^FS^XZ',
        printer_ip='10.0.0.15',
        printer_port=9100,
        marking_date=date(2026, 12, 29),
        expiration_date=date(2027, 1, 8),
        batch_number='1234',
        first_box=5,
        boxes_count=3,
        gtin='04601751029232',
        gtin_unit='04601751029249',
        article='AB12',
        printer_type='zebra',
        buffer_limit=30,
        batch_size=4,
        uip_include_batch=False,
        datamatrix_codes=['CODE1', 'CODE2', 'CODE3'],
        max_retries=3,
    )


def test_template_task_roundtrip():
    task = _template_task()

    restored = deserialize_task_payload(serialize_task_payload(task))

    assert restored.job_id == task.job_id
    assert restored.zpl_code == task.zpl_code
    assert restored.printer_ip == task.printer_ip
    assert restored.printer_port == task.printer_port
    assert restored.marking_date == task.marking_date
    assert restored.expiration_date == task.expiration_date
    assert restored.batch_number == task.batch_number
    assert restored.first_box == task.first_box
    assert restored.boxes_count == task.boxes_count
    assert restored.gtin == task.gtin
    assert restored.gtin_unit == task.gtin_unit
    assert restored.article == task.article
    assert restored.printer_type == task.printer_type
    assert restored.buffer_limit == task.buffer_limit
    assert restored.batch_size == task.batch_size
    assert restored.uip_include_batch is False
    assert restored.datamatrix_codes == task.datamatrix_codes
    assert restored.max_retries == task.max_retries


def test_file_task_roundtrip_with_layout():
    layout = LabelLayout(
        width_mm=58.0,
        height_mm=40.0,
        module_dots=6,
        offset_x_mm=1.5,
        offset_y_mm=-2.0,
        dpi=203,
    )
    task = PrintTask(
        job_id=uuid4(),
        zpl_code='^XA^XZ',
        printer_ip='10.0.0.20',
        printer_port=9100,
        marking_date=date(2026, 12, 1),
        expiration_date=date(2026, 12, 1),
        batch_number='codes.csv',
        first_box=1,
        boxes_count=2,
        file_codes=['AAA', 'BBB'],
        label_layout=layout,
    )

    restored = deserialize_task_payload(serialize_task_payload(task))

    assert restored.file_codes == ['AAA', 'BBB']
    assert restored.datamatrix_codes == []
    assert restored.label_layout == layout
    assert restored.boxes_count == 2


def test_corrupted_payload_raises_task_payload_error():
    with pytest.raises(TaskPayloadError):
        deserialize_task_payload(b'not-a-zlib-stream')


def test_payload_roundtrip_keeps_internal_progress_defaults():
    task = _template_task()
    task.printed_count = 7

    restored = deserialize_task_payload(serialize_task_payload(task))

    # printed_count не входит в payload — он восстанавливается из БД.
    assert restored.printed_count == 0
