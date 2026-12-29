# tests/integration/test_print_cycle_smoke.py
"""Интеграционный smoke-тест полного цикла печати.

Требует доступный PostgreSQL (в CI — service postgres). Создаёт временную БД
(фикстура ``temp_database``), поднимает схему через ``init_db()``, поднимает
фейковый TCP-принтер Zebra (отвечает на ~HS) и прогоняет:

1. печать DataMatrix-шаблона через очередь → реальная отправка ZPL по TCP →
   ``completed``, payload очищен, DataMatrix растеризован в ``^GFA``;
2. восстановление «прерванного» задания (``status=processing``,
   ``printed_count=2``) через ``recover_pending()``: допечатываются только
   оставшиеся этикетки (дублей нет).
"""

import asyncio
from uuid import uuid4

import pytest

from database import init_db
from services.print_queue import PrinterQueue
from services.print_task_payload import serialize_task_payload
from tests.integration.fakes import (
    FakeZebraPrinter,
    dm_codes,
    make_engine,
    make_job,
    make_session_maker,
    make_task,
    seed_print_context,
    wait_job_done,
)


def test_print_cycle_smoke_with_restart_recovery(temp_database, monkeypatch):
    # Ускоряем паузу после очистки очереди принтера.
    monkeypatch.setattr('services.print_queue.TSC_CLEAR_SETTLE', 0)

    engine = make_engine(temp_database)
    session_maker = make_session_maker(engine)
    fake = FakeZebraPrinter()

    async def scenario():
        try:
            await init_db(engine)
            async with session_maker() as session:
                seed = await seed_print_context(
                    session,
                    port=fake.port,
                    printer_type='zebra',
                )

                codes = dm_codes(3)
                job1_id = uuid4()
                task1 = make_task(
                    job1_id,
                    printer_port=fake.port,
                    codes=codes,
                    batch_number='SMOKE',
                )
                job1 = make_job(
                    seed,
                    job_id=job1_id,
                    boxes_count=3,
                    batch_number='SMOKE',
                    task_payload=serialize_task_payload(task1),
                )
                session.add(job1)

                # Задание 2: как будто прервано после 2 из 4 этикеток.
                job2_id = uuid4()
                task2 = make_task(
                    job2_id,
                    printer_port=fake.port,
                    codes=dm_codes(4),
                    batch_number='SMOKE-2',
                )
                job2 = make_job(
                    seed,
                    job_id=job2_id,
                    boxes_count=4,
                    batch_number='SMOKE-2',
                    status='processing',
                    printed_count=2,
                    task_payload=serialize_task_payload(task2),
                )
                session.add(job2)
                await session.commit()

            async def db_getter():
                async with session_maker() as session:
                    yield session

            # ── Фаза 1: обычная печать через очередь ───────────────────
            queue = PrinterQueue(db_getter=db_getter)
            await queue.start()
            await queue.enqueue(task1)
            status1, printed1, payload1 = await wait_job_done(
                session_maker,
                job1.id,
            )
            assert status1 == 'completed'
            assert printed1 == 3
            assert payload1 is None
            assert fake.labels_received() == 3
            assert b'^GFA,' in fake.raw_bytes()
            assert b'^BX' not in fake.raw_bytes()
            await queue.stop()

            # ── Фаза 2: восстановление прерванного задания ──────────────
            queue2 = PrinterQueue(db_getter=db_getter)
            await queue2.start()
            recovered = await queue2.recover_pending()
            assert recovered == 1
            status2, printed2, payload2 = await wait_job_done(
                session_maker,
                job2.id,
            )
            assert status2 == 'completed'
            assert printed2 == 4
            assert payload2 is None
            # Напечатаны только оставшиеся 2 этикетки (без повтора первых).
            assert fake.labels_received() == 3 + 2
            await queue2.stop()
        finally:
            await engine.dispose()

    try:
        asyncio.run(asyncio.wait_for(scenario(), timeout=30.0))
    finally:
        fake.stop()


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
