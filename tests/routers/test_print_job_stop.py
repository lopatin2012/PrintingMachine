# test_print_job_stop.py
"""Тесты остановки задания печати (POST /api/printing/jobs/{id}/stop).

Отмена должна сразу обновлять статус в БД, даже если задание ещё ждёт в
очереди воркера (иначе оно «висит» в интерфейсе и повторная отмена не
срабатывает).
"""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import routers.print_job as print_job_router
from routers.print_job import stop_print_job


class FakeDB:
    def __init__(self, job):
        self.job = job
        self.commits = 0

    async def get(self, model, job_id):
        return self.job

    async def commit(self):
        self.commits += 1


class FakeQueue:
    def __init__(self, found: bool):
        self.found = found
        self.cancelled = []

    async def cancel_task(self, job_id):
        self.cancelled.append(job_id)
        return self.found


def test_stop_job_updates_db_even_when_task_in_queue(monkeypatch):
    job_id = uuid4()
    user_id = uuid4()
    job = SimpleNamespace(
        id=job_id,
        user_id=user_id,
        status='pending',
        error_message=None,
    )
    db = FakeDB(job)
    fake_queue = FakeQueue(found=True)
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(printer_queue=fake_queue),
        )
    )
    user = SimpleNamespace(
        id=user_id,
        role=SimpleNamespace(is_admin=False, is_editor=False),
    )

    async def fake_get(db_session, id_):
        return job

    monkeypatch.setattr(print_job_router.print_job_crud, 'get', fake_get)

    response = asyncio.run(stop_print_job(request, job_id, db, user))
    body = response.body.decode('utf-8').replace(' ', '')

    assert fake_queue.cancelled == [job_id]
    assert job.status == 'cancelled'
    assert job.error_message == 'Остановлено оператором'
    assert db.commits == 1
    assert '"success":true' in body


def test_stop_job_updates_db_when_task_not_in_memory(monkeypatch):
    job_id = uuid4()
    user_id = uuid4()
    job = SimpleNamespace(
        id=job_id,
        user_id=user_id,
        status='processing',
        error_message=None,
    )
    db = FakeDB(job)
    fake_queue = FakeQueue(found=False)
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(printer_queue=fake_queue),
        )
    )
    user = SimpleNamespace(
        id=user_id,
        role=SimpleNamespace(is_admin=False, is_editor=False),
    )

    async def fake_get(db_session, id_):
        return job

    monkeypatch.setattr(print_job_router.print_job_crud, 'get', fake_get)

    response = asyncio.run(stop_print_job(request, job_id, db, user))
    body = response.body.decode('utf-8').replace(' ', '')

    assert job.status == 'cancelled'
    assert db.commits == 1
    assert '"success":true' in body


if __name__ == '__main__':
    import pytest

    pytest.main([__file__, '-v'])
