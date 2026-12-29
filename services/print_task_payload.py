# services/print_task_payload.py
"""Сериализация PrintTask для восстановления очереди печати после рестарта.

Задание печати хранит в памяти PrintTask (ZPL/коды/раскладка/принтер), а в БД
для него сохраняется сжатый JSON с этими параметрами. При старте сервиса
очередь поднимает из БД задания в статусах pending/processing и продолжает
печать с сохранённого ``printed_count``. После завершения/ошибки/отмены
payload очищается, чтобы не занимать БД.
"""

import json
import zlib
from dataclasses import asdict
from datetime import date, datetime
from typing import TYPE_CHECKING
from uuid import UUID

from services.datamatrix_file import LabelLayout

if TYPE_CHECKING:
    from services.print_queue import PrintTask


PAYLOAD_VERSION = 1


class TaskPayloadError(ValueError):
    """Некорректный или повреждённый payload задания."""


def _encode_temporal(value):
    """Сохранить date/datetime с типом (строки оставляем как есть)."""
    if isinstance(value, datetime):
        return {'__datetime__': value.isoformat()}
    if isinstance(value, date):
        return {'__date__': value.isoformat()}
    return value


def _decode_temporal(value):
    if isinstance(value, dict):
        if '__date__' in value:
            return date.fromisoformat(value['__date__'])
        if '__datetime__' in value:
            return datetime.fromisoformat(value['__datetime__'])
    return value


def serialize_task_payload(task: 'PrintTask') -> bytes:
    """Сериализовать PrintTask в сжатый JSON (bytes для колонки LargeBinary)."""
    payload = {
        'version': PAYLOAD_VERSION,
        'job_id': str(task.job_id),
        'zpl_code': task.zpl_code,
        'printer_ip': task.printer_ip,
        'printer_port': task.printer_port,
        'marking_date': _encode_temporal(task.marking_date),
        'expiration_date': _encode_temporal(task.expiration_date),
        'batch_number': task.batch_number,
        'first_box': task.first_box,
        'boxes_count': task.boxes_count,
        'gtin': task.gtin,
        'gtin_unit': task.gtin_unit,
        'article': task.article,
        'printer_type': task.printer_type,
        'buffer_limit': task.buffer_limit,
        'batch_size': task.batch_size,
        'uip_include_batch': task.uip_include_batch,
        'datamatrix_codes': list(task.datamatrix_codes or []),
        'file_codes': list(task.file_codes or []),
        'label_layout': asdict(task.label_layout) if task.label_layout else None,
        'max_retries': task.max_retries,
    }
    raw = json.dumps(
        payload, ensure_ascii=False, separators=(',', ':'),
    ).encode('utf-8')
    return zlib.compress(raw, level=6)


def deserialize_task_payload(data) -> 'PrintTask':
    """Восстановить PrintTask из payload. Ошибки — TaskPayloadError."""
    from services.print_queue import PrintTask

    try:
        if isinstance(data, memoryview):
            data = data.tobytes()
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError('payload должен быть bytes')
        payload = json.loads(zlib.decompress(bytes(data)).decode('utf-8'))
        if not isinstance(payload, dict):
            raise ValueError('payload должен быть объектом')
        if payload.get('version') != PAYLOAD_VERSION:
            raise ValueError(
                f'неподдерживаемая версия payload: {payload.get("version")}'
            )

        layout_data = payload.get('label_layout')
        layout = LabelLayout(**layout_data) if layout_data else None

        task = PrintTask(
            job_id=UUID(str(payload['job_id'])),
            zpl_code=payload['zpl_code'],
            printer_ip=payload['printer_ip'],
            printer_port=int(payload['printer_port']),
            marking_date=_decode_temporal(payload['marking_date']),
            expiration_date=_decode_temporal(payload['expiration_date']),
            batch_number=payload['batch_number'],
            first_box=int(payload['first_box']),
            boxes_count=int(payload['boxes_count']),
            gtin=payload.get('gtin') or '',
            gtin_unit=payload.get('gtin_unit') or '',
            article=payload.get('article') or '',
            printer_type=payload.get('printer_type') or 'zebra',
            buffer_limit=int(payload.get('buffer_limit', 25)),
            batch_size=int(payload.get('batch_size', 5)),
            uip_include_batch=bool(payload.get('uip_include_batch', True)),
            datamatrix_codes=list(payload.get('datamatrix_codes') or []),
            file_codes=list(payload.get('file_codes') or []),
            label_layout=layout,
            max_retries=int(payload.get('max_retries', 10)),
        )
        return task
    except TaskPayloadError:
        raise
    except Exception as e:
        raise TaskPayloadError(f'не удалось разобрать payload задания: {e}') from e
