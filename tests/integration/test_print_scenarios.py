# tests/integration/test_print_scenarios.py
"""Расширенные интеграционные сценарии печати (реальная БД + TCP-принтеры).

Покрывают:
* полный цикл на TSC-аппликаторе (пачки, статус <ESC>!S, пробег ~!@);
* печать DataMatrix из файла (готовая раскладка/коды, nullable product/template);
* отмену задания до начала печати (payload очищается, на принтер ничего не уходит);
* обрыв отправки на Zebra: резерв прогресса пропускает остаток пачки, после
  переподключения дублей нет, задание завершается.
"""

import asyncio
import socket
from uuid import uuid4

from database import init_db
from services.datamatrix_file import LabelLayout
from services.print_queue import PrinterQueue
from services.print_task_payload import serialize_task_payload
from tests.integration.fakes import (
    FakeTscPrinter,
    FakeZebraPrinter,
    dm_codes,
    make_engine,
    make_job,
    make_session_maker,
    make_task,
    seed_print_context,
    wait_job_done,
)


async def _db_getter(session_maker):
    async with session_maker() as session:
        yield session


def test_tsc_batch_print_cycle(temp_database, monkeypatch):
    monkeypatch.setattr('services.print_queue.TSC_CLEAR_SETTLE', 0)
    engine = make_engine(temp_database)
    session_maker = make_session_maker(engine)
    fake = FakeTscPrinter()

    async def scenario():
        try:
            await init_db(engine)
            async with session_maker() as session:
                seed = await seed_print_context(
                    session,
                    port=fake.port,
                    printer_type='tsc',
                )
                job_id = uuid4()
                task = make_task(
                    job_id,
                    printer_port=fake.port,
                    codes=dm_codes(4),
                    printer_type='tsc',
                    batch_number='TSC-IT',
                )
                job = make_job(
                    seed,
                    job_id=job_id,
                    boxes_count=4,
                    batch_number='TSC-IT',
                    task_payload=serialize_task_payload(task),
                )
                session.add(job)
                await session.commit()

            queue = PrinterQueue(db_getter=lambda: _db_getter(session_maker))
            await queue.start()
            await queue.enqueue(task)
            status, printed, payload = await wait_job_done(
                session_maker,
                job.id,
            )
            await queue.stop()

            assert status == 'completed'
            assert printed == 4
            assert payload is None
            assert fake.labels_received() == 4
            assert b'^GFA,' in fake.raw_bytes()
            assert b'^BX' not in fake.raw_bytes()
        finally:
            await engine.dispose()

    try:
        asyncio.run(asyncio.wait_for(scenario(), timeout=30.0))
    finally:
        fake.stop()


def test_file_datamatrix_print_cycle(temp_database, monkeypatch):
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
                layout = LabelLayout(
                    width_mm=58.0,
                    height_mm=40.0,
                    module_dots=6,
                    dpi=203,
                )
                codes = dm_codes(3)
                job_id = uuid4()
                task = make_task(
                    job_id,
                    printer_port=fake.port,
                    codes=[],
                    printer_type='zebra',
                    boxes_count=3,
                    batch_number='file.csv',
                    file_codes=codes,
                    label_layout=layout,
                )
                job = make_job(
                    seed,
                    job_id=job_id,
                    boxes_count=3,
                    batch_number='file.csv',
                    product_id=None,
                    template_id=None,
                    source_file='file.csv',
                    task_payload=serialize_task_payload(task),
                )
                session.add(job)
                await session.commit()

            queue = PrinterQueue(db_getter=lambda: _db_getter(session_maker))
            await queue.start()
            await queue.enqueue(task)
            status, printed, payload = await wait_job_done(
                session_maker,
                job.id,
            )
            await queue.stop()

            assert status == 'completed'
            assert printed == 3
            assert payload is None
            assert fake.labels_received() == 3
            assert b'^GFA,' in fake.raw_bytes()
            assert b'^BX' not in fake.raw_bytes()
        finally:
            await engine.dispose()

    try:
        asyncio.run(asyncio.wait_for(scenario(), timeout=30.0))
    finally:
        fake.stop()


def test_cancel_job_clears_payload_and_sends_nothing(temp_database, monkeypatch):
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
                job_id = uuid4()
                task = make_task(
                    job_id,
                    printer_port=fake.port,
                    codes=dm_codes(20),
                    batch_number='CANCEL',
                )
                job = make_job(
                    seed,
                    job_id=job_id,
                    boxes_count=20,
                    batch_number='CANCEL',
                    task_payload=serialize_task_payload(task),
                )
                session.add(job)
                await session.commit()

            queue = PrinterQueue(db_getter=lambda: _db_getter(session_maker))
            await queue.start()
            await queue.enqueue(task)
            cancelled = await queue.cancel_task(job_id)
            assert cancelled is True
            status, printed, payload = await wait_job_done(
                session_maker,
                job.id,
            )
            await queue.stop()

            assert status == 'cancelled'
            assert payload is None
            assert printed == 0
            assert fake.labels_received() == 0
        finally:
            await engine.dispose()

    try:
        asyncio.run(asyncio.wait_for(scenario(), timeout=30.0))
    finally:
        fake.stop()


def test_zebra_send_failure_skips_reserved_batch_without_duplicates(temp_database, monkeypatch):
    monkeypatch.setattr('services.print_queue.TSC_CLEAR_SETTLE', 0)
    engine = make_engine(temp_database)
    session_maker = make_session_maker(engine)
    fake = FakeZebraPrinter()

    async def scenario():
        import services.print_queue as pq

        calls = {'n': 0}
        original = pq.send_zpl_safely

        def flaky_send(sock, data):
            calls['n'] += 1
            if calls['n'] == 2:
                raise socket.timeout('обрыв на второй этикетке')
            return original(sock, data)

        monkeypatch.setattr('services.print_queue.send_zpl_safely', flaky_send)

        try:
            await init_db(engine)
            async with session_maker() as session:
                seed = await seed_print_context(
                    session,
                    port=fake.port,
                    printer_type='zebra',
                )
                job_id = uuid4()
                task = make_task(
                    job_id,
                    printer_port=fake.port,
                    codes=dm_codes(4),
                    batch_number='DROP',
                )
                job = make_job(
                    seed,
                    job_id=job_id,
                    boxes_count=4,
                    batch_number='DROP',
                    task_payload=serialize_task_payload(task),
                )
                session.add(job)
                await session.commit()

            queue = PrinterQueue(db_getter=lambda: _db_getter(session_maker))
            await queue.start()
            await queue.enqueue(task)
            status, printed, payload = await wait_job_done(
                session_maker,
                job.id,
                timeout=20.0,
            )
            await queue.stop()

            assert calls['n'] == 4  # 0, 1(обрыв), 3, 4; этикетка 2 пропущена
            assert status == 'completed'
            assert printed == 4
            assert payload is None
            # На принтер реально ушли только 3 полные этикетки (без дублей).
            assert fake.labels_received() == 3
        finally:
            await engine.dispose()

    try:
        asyncio.run(asyncio.wait_for(scenario(), timeout=40.0))
    finally:
        fake.stop()
