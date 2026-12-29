# test_print_queue_no_duplicates.py
"""Тесты защиты от дублей при обрыве/повторе печати.

Прогресс (printed_count) резервируется в БД ДО отправки пачки с запасом на
batch_size (один коммит на пачку). Если отправка оборвалась (сеть/partial
format/рестарт), остаток зарезервированной пачки пропускается (сдвиг вперёд),
а не отправляется повторно. Для DataMatrix это важно: дубль кода на физической
этикетке недопустим.
"""

import asyncio
import socket
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from services.print_queue import PrinterQueue, PrintTask


class _FakeSocket:
    def __init__(self):
        self.settimeout_called = None
        self.closed = False

    def settimeout(self, value):
        self.settimeout_called = value

    def close(self):
        self.closed = True


class _FakeDB:
    def __init__(self, job):
        self.job = job
        self.commits = 0

    async def get(self, model, object_id):
        return self.job

    async def commit(self):
        self.commits += 1


def _task(boxes_count=4, batch_size=2):
    return PrintTask(
        job_id=uuid4(),
        zpl_code='^XA^FO10,10^FDTEST^FS^XZ',
        printer_ip='10.0.0.15',
        printer_port=9100,
        printer_type='zebra',
        marking_date=date(2026, 12, 29),
        expiration_date=date(2027, 1, 8),
        batch_number='42',
        first_box=1,
        boxes_count=boxes_count,
        buffer_limit=25,
        batch_size=batch_size,
        max_retries=3,
    )


def test_failed_send_skips_reserved_batch_tail_and_does_not_repeat_it(monkeypatch):
    queue = PrinterQueue(lambda: None)
    task = _task(boxes_count=5, batch_size=3)
    job = SimpleNamespace(
        status='processing',
        printed_count=0,
        completed_at=None,
        task_payload=b'old',
    )
    db = _FakeDB(job)

    # Заглушки сети/статуса/гейта: проверяем только логику прогресса.
    monkeypatch.setattr(
        'services.print_queue.socket.create_connection',
        lambda *args, **kwargs: _FakeSocket(),
    )
    clear_calls = []

    async def fake_clear(*args, **kwargs):
        clear_calls.append(args)
        return {'success': True}

    monkeypatch.setattr('services.print_queue.clear_printer_queue_async', fake_clear)
    monkeypatch.setattr('services.print_queue.TSC_CLEAR_SETTLE', 0)

    async def fake_gate(*args, **kwargs):
        return None

    async def fake_status(*args, **kwargs):
        return True

    queue._wait_for_batch_gate = fake_gate
    queue._try_printer_status = fake_status

    send_calls = []
    commits_at_send = []

    def fake_send(sock, data):
        send_calls.append(data)
        commits_at_send.append(db.commits)
        if len(send_calls) == 2:
            raise socket.timeout('обрыв на второй этикетке')

    monkeypatch.setattr('services.print_queue.send_zpl_safely', fake_send)

    # Первая попытка: первая этикетка ушла, на второй — обрыв.
    try:
        asyncio.run(queue._print_boxes(task, db, '^XA^XZ', 0))
        raise AssertionError('ожидался socket.timeout')
    except socket.timeout:
        pass

    # Один коммит на пачку из 3 этикеток: прогресс сразу ушёл на 3 вперёд,
    # поэтому после обрыва на второй этикетке пропускается и третья.
    assert task.printed_count == 3
    assert job.printed_count == 3
    assert db.commits == 1
    assert commits_at_send[:2] == [1, 1]
    assert len(send_calls) == 2

    # Повтор после обрыва начинается с 4-й этикетки (индекс 3): ни одна
    # этикетка первой пачки не отправляется повторно — дублей нет.
    asyncio.run(queue._print_boxes(task, db, '^XA^XZ', task.printed_count))

    assert len(send_calls) == 4  # этикетки 0, 1(обрыв), 3, 4; 2 пропущена
    assert task.printed_count == 5
    assert job.printed_count == 5
    assert job.status == 'completed'
    assert job.task_payload is None
    # Коммиты: резерв первой пачки, резерв второй пачки, завершение задания.
    assert db.commits == 3
    # Очистка очереди принтера только при старте с нуля (первая попытка), при
    # докачке с пропуском — уже без очистки.
    assert len(clear_calls) == 1
