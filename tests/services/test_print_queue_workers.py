# test_print_queue_workers.py
"""Тесты воркеров очереди печати (services/print_queue.py).

Очередь создаёт отдельный воркер на каждый принтер автоматически при
постановке задания (без перезапуска сервиса и без PRINTER_WORKERS):
  * задания на разные принтеры печатаются параллельно;
  * задания на один принтер — строго последовательно.

Тесты не требуют БД/принтера: ``_process_task``/``_get_db``/``_close_db``
подменяются.
"""

import asyncio
from uuid import uuid4

from services.print_queue import PrinterQueue, PrintTask


def _make_task(ip: str, port: int = 9100):
    return PrintTask(
        job_id=uuid4(),
        zpl_code='^XA^XZ',
        printer_ip=ip,
        printer_port=port,
        marking_date='2026-01-01',
        expiration_date='2026-02-01',
        batch_number='1',
        first_box=1,
        boxes_count=1,
    )


def _patch(queue: PrinterQueue, process):
    queue._process_task = process

    async def _get_db():
        return None, None

    async def _close_db(db, gen):
        return None

    queue._get_db = _get_db
    queue._close_db = _close_db


def test_different_printers_run_in_parallel():
    """Задания на разные принтеры стартуют одновременно (разные воркеры)."""

    async def scenario():
        queue = PrinterQueue(db_getter=lambda: None)
        queue._running = True

        started = []

        async def process(task, db):
            started.append(task.printer_ip)
            await asyncio.sleep(0.2)

        _patch(queue, process)
        await queue.enqueue(_make_task('10.0.0.1'))
        await queue.enqueue(_make_task('10.0.0.2'))

        await asyncio.sleep(0.05)
        assert set(started) == {'10.0.0.1', '10.0.0.2'}, started
        assert len(queue._workers) == 2

        await asyncio.sleep(0.3)
        await queue.stop()

    asyncio.run(scenario())


def test_same_printer_is_sequential():
    """Задания на один принтер обрабатываются строго по одному (общий воркер)."""

    async def scenario():
        queue = PrinterQueue(db_getter=lambda: None)
        queue._running = True

        events = []
        active = 0
        max_active = 0

        async def process(task, db):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            events.append(('start', str(task.job_id)))
            await asyncio.sleep(0.1)
            events.append(('end', str(task.job_id)))
            active -= 1

        _patch(queue, process)
        t1 = _make_task('10.0.0.9')
        t2 = _make_task('10.0.0.9')
        await queue.enqueue(t1)
        await queue.enqueue(t2)

        await asyncio.sleep(0.35)
        assert max_active == 1, f'одновременно выполнялось {max_active} заданий'
        assert events == [
            ('start', str(t1.job_id)),
            ('end', str(t1.job_id)),
            ('start', str(t2.job_id)),
            ('end', str(t2.job_id)),
        ]
        assert len(queue._workers) == 1

        await queue.stop()

    asyncio.run(scenario())


def test_worker_created_lazily_per_printer():
    """Воркеров ровно столько, сколько принтеров получили задания."""

    async def scenario():
        queue = PrinterQueue(db_getter=lambda: None)
        queue._running = True

        async def process(task, db):
            return None

        _patch(queue, process)
        assert queue._workers == {}

        await queue.enqueue(_make_task('10.0.0.1'))
        await queue.enqueue(_make_task('10.0.0.1'))  # тот же принтер
        await queue.enqueue(_make_task('10.0.0.2'))
        assert set(queue._workers) == {'10.0.0.1:9100', '10.0.0.2:9100'}

        await asyncio.sleep(0.05)
        await queue.stop()

    asyncio.run(scenario())


def test_requeued_task_stays_cancellable():
    """Задание после повтора остаётся в отслеживании и его можно отменить."""

    async def scenario():
        queue = PrinterQueue(db_getter=lambda: None)
        queue._running = True

        task = _make_task('10.0.0.1')
        task.max_retries = 3
        attempts = []
        second_started = asyncio.Event()
        release = asyncio.Event()
        failed_dispatches = []

        async def process(t, db):
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError('сбой')
            second_started.set()
            await release.wait()

        _patch(queue, process)

        async def fake_clear(*args, **kwargs):
            return True

        queue._cancel_printer_queue = fake_clear

        async def fake_mark_failed(*args, **kwargs):
            failed_dispatches.append(args)

        queue._mark_job_failed = fake_mark_failed

        async def fake_mark_cancelled_isolated(*args, **kwargs):
            return None

        queue._mark_job_cancelled_isolated = fake_mark_cancelled_isolated

        await queue.enqueue(task)
        await asyncio.wait_for(second_started.wait(), timeout=2.0)

        assert str(task.job_id) in queue._active_tasks
        assert await queue.cancel_task(task.job_id) is True
        assert queue._is_cancelled(task)

        release.set()
        await asyncio.sleep(0.05)
        assert failed_dispatches == []
        await queue.stop()

    asyncio.run(scenario())


def test_cancel_queued_task_does_not_clear_printer_queue():
    """Отмена ждущего задания не шлёт очистку очереди на принтер."""

    async def scenario():
        queue = PrinterQueue(db_getter=lambda: None)
        queue._running = True

        t1 = _make_task('10.0.0.1')
        t2 = _make_task('10.0.0.1')
        started = asyncio.Event()
        release = asyncio.Event()

        async def process(task, db):
            if task is t1:
                started.set()
                await release.wait()

        _patch(queue, process)

        cleared = []

        async def fake_clear(ip, port, printer_type='zebra'):
            cleared.append((ip, port))
            return True

        queue._cancel_printer_queue = fake_clear

        await queue.enqueue(t1)
        await queue.enqueue(t2)
        await asyncio.wait_for(started.wait(), timeout=2.0)

        assert await queue.cancel_task(t2.job_id) is True
        assert t2.cancelled and not t1.cancelled
        assert cleared == []

        assert await queue.cancel_task(t1.job_id) is True
        assert cleared == [('10.0.0.1', 9100)]

        release.set()
        await asyncio.sleep(0.05)
        await queue.stop()

    asyncio.run(scenario())


def test_process_task_honors_cancelled_before_processing():
    """Отменённое задание из очереди не переводится в processing."""
    from types import SimpleNamespace

    job = SimpleNamespace(
        id=uuid4(),
        status='pending',
        printed_count=0,
        error_message=None,
    )

    class FakeDB:
        def __init__(self):
            self.statuses_on_commit = []

        async def get(self, model, job_id):
            return job

        async def commit(self):
            self.statuses_on_commit.append(job.status)

    db = FakeDB()
    queue = PrinterQueue(db_getter=lambda: None)
    task = _make_task('10.0.0.1')
    task.cancelled = True

    asyncio.run(queue._process_task(task, db))

    assert job.status == 'cancelled'
    assert job.error_message == 'Остановлено оператором'
    assert db.statuses_on_commit == ['cancelled']


def test_wait_for_formats_consumption_stops_when_printer_unreachable(monkeypatch):
    """Бесконечное ожидание статуса недоступного принтера ограничено."""
    import services.print_queue as pq

    monkeypatch.setattr(pq, 'MAX_UNREACHABLE_WAITS', 2)
    monkeypatch.setattr(pq, 'BUFFER_CHECK_INTERVAL', 0)

    async def scenario():
        queue = PrinterQueue(db_getter=lambda: None)
        task = _make_task('10.0.0.1')

        async def query_status(*args, **kwargs):
            return {'ok': False, 'error': 'Timeout'}

        queue._query_status = query_status

        try:
            await queue._wait_for_formats_consumption(task, 0)
        except ConnectionError as e:
            assert 'статус принтера' in str(e)
        else:
            raise AssertionError('ожидалась ошибка ConnectionError')

    asyncio.run(scenario())


if __name__ == '__main__':
    import pytest

    pytest.main([__file__, '-v'])
