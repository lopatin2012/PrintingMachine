# test_print_queue_recovery.py
"""Тесты восстановления очереди печати после перезапуска сервиса."""

import asyncio
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from services.print_queue import PrinterQueue, PrintTask
from services.print_task_payload import serialize_task_payload


class _Scalars:
    def __init__(self, jobs):
        self._jobs = jobs

    def all(self):
        return list(self._jobs)


class _Result:
    def __init__(self, jobs):
        self._jobs = jobs

    def scalars(self):
        return _Scalars(self._jobs)


class _RecoveryDB:
    def __init__(self, jobs):
        self.jobs = jobs
        self.committed = False

    async def execute(self, statement):
        return _Result(self.jobs)

    async def commit(self):
        self.committed = True


def _task(job_id):
    return PrintTask(
        job_id=job_id,
        zpl_code='^XA^XZ',
        printer_ip='10.0.0.15',
        printer_port=9100,
        marking_date=date(2026, 12, 29),
        expiration_date=date(2027, 1, 8),
        batch_number='42',
        first_box=1,
        boxes_count=5,
        datamatrix_codes=['C1', 'C2', 'C3', 'C4', 'C5'],
        max_retries=3,
    )


def _job(status='processing', payload=None, printed_count=0):
    return SimpleNamespace(
        id=uuid4(),
        status=status,
        task_payload=payload,
        error_message=None,
        printed_count=printed_count,
    )


def _patch_db(queue, db):
    async def _get_db():
        return db, None

    async def _close_db(db_arg, gen):
        return None

    queue._get_db = _get_db
    queue._close_db = _close_db


def test_recover_pending_restores_jobs_and_progress():
    job_pending = _job(status='pending', printed_count=0)
    job_processing = _job(status='processing', printed_count=3)
    job_pending.task_payload = serialize_task_payload(_task(job_pending.id))
    job_processing.task_payload = serialize_task_payload(_task(job_processing.id))
    job_pending.created_at = 1
    job_processing.created_at = 2
    db = _RecoveryDB([job_pending, job_processing])

    queue = PrinterQueue(lambda: None)
    _patch_db(queue, db)
    enqueued = []

    async def fake_enqueue(task):
        enqueued.append(task)

    queue.enqueue = fake_enqueue

    count = asyncio.run(queue.recover_pending())

    assert count == 2
    assert db.committed is True
    assert [t.job_id for t in enqueued] == [job_pending.id, job_processing.id]
    assert enqueued[0].printed_count == 0
    assert enqueued[1].printed_count == 3
    assert enqueued[1].datamatrix_codes == ['C1', 'C2', 'C3', 'C4', 'C5']
    assert enqueued[1].first_box == 1
    assert enqueued[1].boxes_count == 5


def test_recover_pending_marks_jobs_without_payload_failed():
    job = _job(status='pending', payload=None)
    db = _RecoveryDB([job])
    queue = PrinterQueue(lambda: None)
    _patch_db(queue, db)
    enqueued = []

    async def fake_enqueue(task):
        enqueued.append(task)

    queue.enqueue = fake_enqueue

    count = asyncio.run(queue.recover_pending())

    assert count == 0
    assert enqueued == []
    assert job.status == 'failed'
    assert 'нет сохранённых параметров' in job.error_message


def test_recover_pending_marks_corrupted_payload_failed():
    job = _job(status='processing', payload=b'broken')
    db = _RecoveryDB([job])
    queue = PrinterQueue(lambda: None)
    _patch_db(queue, db)
    enqueued = []

    async def fake_enqueue(task):
        enqueued.append(task)

    queue.enqueue = fake_enqueue

    count = asyncio.run(queue.recover_pending())

    assert count == 0
    assert enqueued == []
    assert job.status == 'failed'
    assert job.error_message.startswith('Не удалось восстановить задание')
