# tests/integration/fakes.py
"""Фейковые TCP-принтеры и вспомогательные функции интеграционных тестов."""

import asyncio
import socket
import threading
from datetime import date
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import DB_HOST, DB_PASSWORD, DB_PORT, DB_USER
from models import (
    CodeTemplate,
    Line,
    Printer,
    PrintJob,
    Product,
    User,
    Workshop,
    WorkshopUser,
)
from services.print_queue import PrintTask


def hs_response(*, paused: bool = False) -> bytes:
    """Ответ Zebra ~HS: три блока STX..ETX, буфер пуст, ошибок нет."""
    line1 = f"000,0,{1 if paused else 0},0320,000,0,0,0,000,0,0,0"
    line2 = '000,0,0,0,0,0,0,0,00000000,0,000'
    line3 = '000,0,0,0,0,0,0,0,00000000,0,000'
    return (
        b'\x02'
        + line1.encode()
        + b'\x03\r\n'
        + b'\x02'
        + line2.encode()
        + b'\x03\r\n'
        + b'\x02'
        + line3.encode()
        + b'\x03\r\n'
    )


class _BaseFakePrinter:
    """Общий TCP-сервер: слушает localhost, собирает всё полученное в raw."""

    def __init__(self):
        self._lock = threading.Lock()
        self.raw = bytearray()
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
                target=self._handle_connection,
                args=(conn,),
                daemon=True,
            ).start()

    def _handle_connection(self, conn):  # pragma: no cover - переопределяется
        raise NotImplementedError

    def _record(self, data: bytes):
        with self._lock:
            self.raw.extend(data)

    def labels_received(self) -> int:
        with self._lock:
            return bytes(self.raw).count(b'^XA')

    def raw_bytes(self) -> bytes:
        with self._lock:
            return bytes(self.raw)

    def _close_connection(self, conn):
        try:
            conn.close()
        except OSError:
            pass

    def stop(self):
        self._running = False
        try:
            self._server.close()
        except OSError:
            pass
        with self._lock:
            conns = list(self._connections)
        for conn in conns:
            self._close_connection(conn)
        self._thread.join(timeout=2)


class FakeZebraPrinter(_BaseFakePrinter):
    """Минимальный TCP-сервер Zebra: принимает ZPL и отвечает на ~HS.

    ``paused_count`` — сколько первых ответов ~HS вернут флаг паузы (для
    проверки ожидания снятия паузы очередью).
    """

    def __init__(self, paused_count: int = 0):
        self._paused_left = paused_count
        super().__init__()

    def _next_hs_response(self) -> bytes:
        with self._lock:
            paused = self._paused_left > 0
            if paused:
                self._paused_left -= 1
        return hs_response(paused=paused)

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
                self._record(data)
                pending += data

                while True:
                    idx = pending.find(b'~HS')
                    if idx < 0:
                        keep = b''
                        for n in (2, 1):
                            if pending.endswith(b'~HS'[:n]):
                                keep = pending[-n:]
                                break
                        pending = keep
                        break
                    end = idx + 3
                    if pending[end : end + 2] == b'\r\n':
                        end += 2
                    elif pending[end : end + 1] == b'\n':
                        end += 1
                    elif len(pending) == end:
                        pending = pending[idx:]
                        break
                    conn.sendall(self._next_hs_response())
                    pending = pending[:idx] + pending[end:]
        except OSError:
            pass
        finally:
            self._close_connection(conn)


class FakeTscPrinter(_BaseFakePrinter):
    """Минимальный TCP-сервер TSC: статус <ESC>!S и пробег ~!@."""

    def __init__(self, mileage: int = 1000):
        self.mileage = mileage
        super().__init__()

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
                self._record(data)
                pending += data

                while True:
                    # Ищем ближайшую из команд статуса/пробега.
                    idx_status = pending.find(b'\x1b!S')
                    idx_mileage = pending.find(b'~!@')
                    candidates = [
                        (idx, cmd) for idx, cmd in ((idx_status, 'status'), (idx_mileage, 'mileage')) if idx >= 0
                    ]
                    if not candidates:
                        # Оставляем только возможный «хвост» команды.
                        keep_len = 0
                        for cmd in (b'\x1b!S', b'~!@'):
                            for n in range(len(cmd) - 1, 0, -1):
                                if pending.endswith(cmd[:n]):
                                    keep_len = max(keep_len, n)
                        pending = pending[-keep_len:] if keep_len else b''
                        break
                    idx, kind = min(candidates)
                    if kind == 'status':
                        pending = pending[:idx] + pending[idx + 4 :]
                        conn.sendall(b'\x02@000\x03\r\n')
                    else:
                        end = idx + 3
                        if pending[end : end + 2] == b'\r\n':
                            end += 2
                        elif pending[end : end + 1] == b'\n':
                            end += 1
                        pending = pending[:idx] + pending[end:]
                        conn.sendall(f'{self.mileage}\r\n'.encode())
        except OSError:
            pass
        finally:
            self._close_connection(conn)


def make_engine(database_name: str, *, null_pool: bool = False):
    url = URL.create(
        'postgresql+asyncpg',
        username=DB_USER,
        password=DB_PASSWORD,
        host=DB_HOST,
        port=int(DB_PORT),
        database=database_name,
    )
    kwargs = {'poolclass': NullPool} if null_pool else {}
    return create_async_engine(url, **kwargs)


def make_session_maker(engine):
    return async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )


async def seed_print_context(session, *, port: int, printer_type: str = 'zebra'):
    """Создать пользователя-админа, цех/линию/принтер, продукт и шаблон."""
    user = (await session.execute(select(User).limit(1))).scalar_one()
    suffix = uuid4().hex[:6]
    workshop = Workshop(name=f'IT цех {suffix}')
    line = Line(name=f'IT линия {suffix}', workshop=workshop)
    printer = Printer(
        line=line,
        name=f'IT {printer_type} {suffix}',
        ip_address='127.0.0.1',
        port_address=port,
        printer_type=printer_type,
        buffer_limit=25,
        batch_size=2,
    )
    product = Product(
        article=f'IT-ART-{suffix}',
        name='IT product',
        gtin=f'04601751{suffix[:6]}',
        gtin_unit=f'04601752{suffix[:6]}',
        date_expiration=10,
    )
    template = CodeTemplate(
        product=product,
        printer=printer,
        name='IT DM template',
        print_code=(
            '^XA^PW600^LL400^FO20,20^BXN,4,200^FD{datamatrix}^FS^FO20,300^FD{batch_number} {current_box}^FS^XZ'
        ),
        is_active=True,
        uip_include_batch=False,
    )
    session.add_all([workshop, line, printer, product, template])
    await session.flush()
    binding = WorkshopUser(
        user_id=user.id,
        workshop_id=workshop.id,
        line_id=line.id,
        role_in_workshop='master',
        is_active=True,
    )
    session.add(binding)
    await session.flush()
    return {
        'user': user,
        'workshop': workshop,
        'line': line,
        'printer': printer,
        'product': product,
        'template': template,
        'binding': binding,
    }


def dm_codes(count: int, offset: int = 0):
    return [f'0104601751028662215a_b{offset + i}!\x1d93wr1V' for i in range(count)]


def make_task(
    job_id,
    *,
    printer_port: int,
    codes,
    printer_type: str = 'zebra',
    boxes_count: int = None,
    zpl_code: str = None,
    batch_number: str = 'IT',
    file_codes=None,
    label_layout=None,
):
    return PrintTask(
        job_id=job_id,
        zpl_code=zpl_code
        or ('^XA^PW600^LL400^FO20,20^BXN,4,200^FD{datamatrix}^FS^FO20,300^FD{batch_number} {current_box}^FS^XZ'),
        printer_ip='127.0.0.1',
        printer_port=printer_port,
        printer_type=printer_type,
        marking_date=date(2026, 12, 29),
        expiration_date=date(2027, 1, 8),
        batch_number=batch_number,
        first_box=1,
        boxes_count=boxes_count if boxes_count is not None else len(codes),
        buffer_limit=25,
        batch_size=2,
        datamatrix_codes=list(codes or []),
        file_codes=list(file_codes or []),
        label_layout=label_layout,
        max_retries=3,
    )


def make_job(seed, *, job_id, boxes_count, task_payload, **kwargs):
    return PrintJob(
        id=job_id,
        user_id=seed['user'].id,
        product_id=kwargs.pop('product_id', seed['product'].id),
        printer_id=seed['printer'].id,
        template_id=kwargs.pop('template_id', seed['template'].id),
        batch_number=kwargs.pop('batch_number', 'IT'),
        marking_date=date(2026, 12, 29),
        expiration_date=date(2027, 1, 8),
        first_box=1,
        last_box=boxes_count,
        boxes_count=boxes_count,
        status=kwargs.pop('status', 'pending'),
        task_payload=task_payload,
        **kwargs,
    )


async def wait_job_done(session_maker, job_id, timeout=15.0):
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    while True:
        async with session_maker() as session:
            job = await session.get(PrintJob, job_id)
            if job and job.status in ('completed', 'failed', 'cancelled'):
                return job.status, job.printed_count, job.task_payload
        if loop.time() > deadline:
            raise TimeoutError(f'Задание {job_id} не завершилось за {timeout}с')
        await asyncio.sleep(0.05)
