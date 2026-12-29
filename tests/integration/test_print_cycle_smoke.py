# tests/integration/test_print_cycle_smoke.py
"""Интеграционный smoke-тест полного цикла печати.

Требует доступный PostgreSQL (в CI — service postgres). Создаёт временную БД,
поднимает схему через init_db(), поднимает фейковый TCP-принтер Zebra (отвечает
на ~HS) и прогоняет:

1. создание задания с DataMatrix-шаблоном → очередь → реальная отправка ZPL
   по TCP → completed, payload очищен;
2. восстановление «прерванного» задания (status=processing, printed_count=2)
   через recover_pending(): допечатываются только оставшиеся этикетки,
   дублей нет.

Если PostgreSQL недоступен локально, тест пропускается (pytest.skip).
"""

import asyncio
import os
import socket
import threading
from datetime import date
from uuid import uuid4

import psycopg2
import pytest
from sqlalchemy import select
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER, init_db
from models import (
    CodeTemplate,
    Line,
    PrintJob,
    Printer,
    Product,
    User,
    Workshop,
)
from services.print_queue import PrinterQueue, PrintTask
from services.print_task_payload import serialize_task_payload


def _hs_response() -> bytes:
    # Три блока STX..ETX: буфер пуст, паузы/ошибки/partial format нет.
    line1 = '000,0,0,0320,000,0,0,0,000,0,0,0'
    line2 = '000,0,0,0,0,0,0,0,00000000,0,000'
    line3 = '000,0,0,0,0,0,0,0,00000000,0,000'
    return (
        b'\x02' + line1.encode() + b'\x03\r\n'
        + b'\x02' + line2.encode() + b'\x03\r\n'
        + b'\x02' + line3.encode() + b'\x03\r\n'
    )


class FakeZebraPrinter:
    """Минимальный TCP-сервер принтера Zebra: принимает ZPL и отвечает ~HS."""

    def __init__(self):
        self._lock = threading.Lock()
        self.raw = bytearray()
        self._pending = b''
        self._connections = []
        self._running = True
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(('127.0.0.1', 0))
        self._server.listen(16)
        self._server.settimeout(0.2)
        self.port = self._server.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while self._running:
            try:
                conn, _addr = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                self._connections.append(conn)
            conn.settimeout(0.1)
            threading.Thread(
                target=self._handle_connection, args=(conn,), daemon=True,
            ).start()

    def _handle_connection(self, conn):
        pending = b''
        try:
            while self._running:
                try:
                    data = conn.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                with self._lock:
                    self.raw.extend(data)
                pending += data

                while True:
                    idx = pending.find(b'~HS')
                    if idx < 0:
                        # Сохраняем возможный «хвост» начала команды ~HS.
                        keep = b''
                        for n in (2, 1):
                            if pending.endswith(b'~HS'[:n]):
                                keep = pending[-n:]
                                break
                        pending = keep
                        break
                    end = idx + 3
                    if pending[end:end + 2] == b'\r\n':
                        end += 2
                    elif pending[end:end + 1] == b'\n':
                        end += 1
                    elif len(pending) == end:
                        # Ждём перевод строки следующей порцией данных.
                        pending = pending[idx:]
                        break
                    conn.sendall(_hs_response())
                    pending = pending[:idx] + pending[end:]
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def labels_received(self) -> int:
        with self._lock:
            data = bytes(self.raw)
        return data.count(b'^XA')

    def raw_bytes(self) -> bytes:
        with self._lock:
            return bytes(self.raw)

    def stop(self):
        self._running = False
        try:
            self._server.close()
        except OSError:
            pass
        with self._lock:
            conns = list(self._connections)
        for conn in conns:
            try:
                conn.close()
            except OSError:
                pass
        self._thread.join(timeout=2)


@pytest.fixture
def temp_database():
    """Временная пустая БД на том же PostgreSQL; дропается после теста."""
    base = dict(
        user=DB_USER, password=DB_PASSWORD, host=DB_HOST, port=int(DB_PORT),
    )
    try:
        admin = psycopg2.connect(dbname='postgres', **base)
    except Exception as e:
        pytest.skip(f'PostgreSQL недоступен для интеграционного теста: {e}')
    admin.autocommit = True
    name = f'printing_machine_smoke_{uuid4().hex[:8]}'
    try:
        with admin.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{name}"')
    except Exception as e:
        admin.close()
        pytest.skip(f'Нет прав на создание временной БД: {e}')

    try:
        yield name
    finally:
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def _task(job_id, printer_port, codes):
    return PrintTask(
        job_id=job_id,
        zpl_code=(
            '^XA^PW600^LL400^FO20,20^BXN,4,200^FD{datamatrix}^FS'
            '^FO20,300^FD{batch_number} {current_box}^FS^XZ'
        ),
        printer_ip='127.0.0.1',
        printer_port=printer_port,
        printer_type='zebra',
        marking_date=date(2026, 12, 29),
        expiration_date=date(2027, 1, 8),
        batch_number='SMOKE',
        first_box=1,
        boxes_count=len(codes),
        buffer_limit=25,
        batch_size=2,
        datamatrix_codes=list(codes),
        max_retries=3,
    )


async def _wait_job_done(session_maker, job_id, timeout=15.0):
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        async with session_maker() as session:
            job = await session.get(PrintJob, job_id)
            if job and job.status in ('completed', 'failed', 'cancelled'):
                return job.status, job.printed_count, job.task_payload
        if asyncio.get_event_loop().time() > deadline:
            raise TimeoutError(f'Задание {job_id} не завершилось за {timeout}с')
        await asyncio.sleep(0.05)


def test_print_cycle_smoke_with_restart_recovery(temp_database, monkeypatch):
    # Ускоряем паузу после очистки очереди принтера.
    monkeypatch.setattr('services.print_queue.TSC_CLEAR_SETTLE', 0)

    url = URL.create(
        'postgresql+asyncpg',
        username=DB_USER,
        password=DB_PASSWORD,
        host=DB_HOST,
        port=int(DB_PORT),
        database=temp_database,
    )
    engine = create_async_engine(url)
    session_maker = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False,
    )

    fake = FakeZebraPrinter()
    created_name = temp_database

    async def scenario():
        try:
            await init_db(engine)

            # ── Сид справочников ────────────────────────────────────────
            async with session_maker() as session:
                user = (
                    await session.execute(select(User).limit(1))
                ).scalar_one()
                workshop = Workshop(name='Интеграционный цех')
                line = Line(name='Линия smoke', workshop=workshop)
                printer = Printer(
                    line=line,
                    name='Fake Zebra',
                    ip_address='127.0.0.1',
                    port_address=fake.port,
                    printer_type='zebra',
                    buffer_limit=25,
                    batch_size=2,
                )
                product = Product(
                    article='SMOKE-ART',
                    name='Smoke product',
                    gtin='04601751029232',
                    gtin_unit='04601751029249',
                    date_expiration=10,
                )
                template = CodeTemplate(
                    product=product,
                    printer=printer,
                    name='Smoke DM template',
                    print_code='^XA^XZ',
                    is_active=True,
                    uip_include_batch=False,
                )
                session.add_all([workshop, line, printer, product, template])
                await session.flush()

                codes = [
                    f'0104601751028662215a_b{i}!\x1d93wr1V'
                    for i in range(3)
                ]
                job1_id = uuid4()
                task1 = _task(job1_id, fake.port, codes)
                job1 = PrintJob(
                    id=job1_id,
                    user_id=user.id,
                    product_id=product.id,
                    printer_id=printer.id,
                    template_id=template.id,
                    batch_number='SMOKE',
                    marking_date=date(2026, 12, 29),
                    expiration_date=date(2027, 1, 8),
                    first_box=1,
                    last_box=3,
                    boxes_count=3,
                    status='pending',
                    task_payload=serialize_task_payload(task1),
                )
                session.add(job1)
                await session.commit()
                job1_id = job1.id

                # ── Задание 2: как будто прервано после 2 из 4 этикеток ──
                job2_id = uuid4()
                task2 = _task(job2_id, fake.port, codes + [
                    '0104601751028662215a_b3!\x1d93wr1V',
                ])
                job2 = PrintJob(
                    id=job2_id,
                    user_id=user.id,
                    product_id=product.id,
                    printer_id=printer.id,
                    template_id=template.id,
                    batch_number='SMOKE-2',
                    marking_date=date(2026, 12, 29),
                    expiration_date=date(2027, 1, 8),
                    first_box=1,
                    last_box=4,
                    boxes_count=4,
                    status='processing',
                    printed_count=2,
                    task_payload=serialize_task_payload(task2),
                )
                session.add(job2)
                await session.commit()
                job2_id = job2.id

            async def db_getter():
                async with session_maker() as session:
                    yield session

            # ── Фаза 1: обычная печать через очередь ───────────────────
            queue = PrinterQueue(db_getter=db_getter)
            await queue.start()
            await queue.enqueue(task1)
            status1, printed1, payload1 = await _wait_job_done(
                session_maker, job1_id,
            )
            assert status1 == 'completed'
            assert printed1 == 3
            assert payload1 is None
            assert fake.labels_received() == 3
            # DataMatrix растеризован в ^GFA, а не отдан принтеру как ^BX.
            assert b'^GFA,' in fake.raw_bytes()
            assert b'^BX' not in fake.raw_bytes()
            await queue.stop()

            # ── Фаза 2: восстановление прерванного задания ──────────────
            queue2 = PrinterQueue(db_getter=db_getter)
            await queue2.start()
            recovered = await queue2.recover_pending()
            assert recovered == 1
            status2, printed2, payload2 = await _wait_job_done(
                session_maker, job2_id,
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
        assert created_name


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
