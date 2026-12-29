# test_print_queue_zebra_stream.py
"""Регрессионные тесты устойчивой печати на Zebra (ZT410 и др.).

Проверяем:
  * разбор флага partial format (h) в статусе ~HS;
  * чтение всех трёх строк ~HS без «хвоста» в сокете и восстановление
    таймаута сокета после опроса статуса;
  * пересинхронизацию оборванного ZPL-формата (^XA^XZ);
  * гейт очереди по ~HS: учёт buffer_full и ошибку partial format;
  * постоянное TCP-подключение Zebra на всё задание (без гонки между
    отправкой ^GFA и отдельными подключениями ~HS);
  * восстановление после partial format в начале обработки задания.
"""

import asyncio
import socket
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest

from helpers.printer_drivers import GenericZplDriver, TscDriver, ZebraDriver
from helpers.printers import (
    _parse_zebra_hs,
    _read_zebra_hs_response,
    check_printer_status,
    recover_partial_format,
)
from services.print_queue import PrinterQueue, PrintTask


def _hs_line1(partial=False, formats='000', buffer_full=False):
    fields = [
        '000',
        '0',
        '0',
        '0320',
        formats,
        '1' if buffer_full else '0',
        '0',
        '1' if partial else '0',
        '000',
        '0',
        '0',
        '0',
    ]
    return ','.join(fields)


def _hs_line2():
    return '000,0,0,0,0,0,0,0,00000000,0,000'


def _hs_response(partial=False, formats='000', buffer_full=False):
    line1 = _hs_line1(partial=partial, formats=formats, buffer_full=buffer_full)
    line2 = _hs_line2()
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


class FakeSocket:
    """Сокет-заглушка: запоминает отправленное, отвечает на ~HS."""

    def __init__(self, hs_response=None, recv_chunks=None):
        self.hs_response = hs_response or _hs_response()
        self.recv_chunks = list(recv_chunks or [])
        self.sent = []
        self.timeout = 15.0
        self.closed = False
        self.recv_calls = 0
        self.hs_queries = 0

    def settimeout(self, value):
        self.timeout = value

    def gettimeout(self):
        return self.timeout

    def setsockopt(self, *args):
        pass

    def send(self, data):
        self.sent.append(bytes(data))
        return len(data)

    def sendall(self, data):
        data = bytes(data)
        if b'~HS' in data:
            self.hs_queries += 1
            if not self.recv_chunks:
                self.recv_chunks.append(self.hs_response)
        else:
            self.sent.append(data)

    def recv(self, size):
        self.recv_calls += 1
        if not self.recv_chunks:
            return b''
        chunk = self.recv_chunks.pop(0)
        if len(chunk) > size:
            self.recv_chunks.insert(0, chunk[size:])
            chunk = chunk[:size]
        return chunk

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def test_parse_zebra_hs_partial_format():
    status = _parse_zebra_hs(_hs_response(partial=True))

    assert status['ok'] is True
    assert status['partial_format'] is True
    # partial format — не аппаратная ошибка: error_flag не должен блокировать
    # обработку отдельным механизмом пересинхронизации.
    assert status['error_flag'] is False


def test_parse_zebra_hs_without_partial_format():
    status = _parse_zebra_hs(_hs_response(partial=False))

    assert status['ok'] is True
    assert status['partial_format'] is False


def test_read_zebra_hs_response_reads_all_three_blocks_and_restores_timeout():
    response = _hs_response(partial=True)
    first_two, third = response[: response.rfind(b'\x02')], response[response.rfind(b'\x02') :]
    sock = FakeSocket(recv_chunks=[first_two, third])
    sock.timeout = 15.0

    result = _read_zebra_hs_response(sock, timeout=2.0)

    assert result == response
    assert result.count(b'\x03') == 3
    assert sock.recv_chunks == []
    assert sock.recv_calls == 2
    # Исходный таймаут отправки этикетки (15с) не должен «съедаться» статусом.
    assert sock.timeout == 15.0


def test_status_on_socket_reads_all_three_blocks_and_restores_timeout():
    response = _hs_response(partial=True, formats='007', buffer_full=True)
    first_two, third = response[: response.rfind(b'\x02')], response[response.rfind(b'\x02') :]
    sock = FakeSocket(hs_response=response, recv_chunks=[first_two, third])
    sock.timeout = 15.0

    status = ZebraDriver().status_on_socket(sock, timeout=2.0)

    assert status['ok'] is True
    assert status['partial_format'] is True
    assert status['formats_in_buffer'] == '007'
    assert status['buffer_full'] is True
    assert sock.recv_chunks == []
    assert sock.timeout == 15.0


def test_check_printer_status_reads_all_three_blocks(monkeypatch):
    response = _hs_response(partial=True, formats='003')
    first_two, third = response[: response.rfind(b'\x02')], response[response.rfind(b'\x02') :]
    fake_sock = FakeSocket(recv_chunks=[first_two, third])
    created = []

    def fake_create_connection(address, timeout=None):
        created.append(address)
        return fake_sock

    monkeypatch.setattr(socket, 'create_connection', fake_create_connection)
    monkeypatch.setattr('helpers.printers.time.sleep', lambda _s: None)

    status = check_printer_status('127.0.0.1', 9100, timeout=2.0)

    assert created == [('127.0.0.1', 9100)]
    assert status['ok'] is True
    assert status['partial_format'] is True
    assert status['formats_in_buffer'] == '003'
    assert fake_sock.recv_chunks == []
    assert fake_sock.closed is True


def test_recover_partial_format_sends_close_sequence(monkeypatch):
    fake_sock = FakeSocket()
    monkeypatch.setattr(
        socket,
        'create_connection',
        lambda address, timeout=None: fake_sock,
    )
    monkeypatch.setattr('helpers.printers.time.sleep', lambda _s: None)

    result = recover_partial_format('127.0.0.1', 9100)

    assert result == {'success': True}
    payload = b''.join(fake_sock.sent)
    assert b'^XA' in payload and b'^XZ' in payload
    # ~JA не шлём — нельзя терять уже поставленные в буфер готовые этикетки.
    assert b'~JA' not in payload
    assert fake_sock.closed is True


def test_recover_partial_format_reports_connection_error(monkeypatch):
    def fail(address, timeout=None):
        raise ConnectionRefusedError('нет связи')

    monkeypatch.setattr(socket, 'create_connection', fail)

    result = recover_partial_format('127.0.0.1', 9100)

    assert result['success'] is False
    assert 'нет связи' in result['error']


def test_driver_flags_persistent_batch_send():
    assert ZebraDriver.persistent_batch_send is True
    assert GenericZplDriver.persistent_batch_send is True
    assert TscDriver.persistent_batch_send is False


def _queue_task(boxes_count=3, batch_size=2, buffer_limit=25):
    return PrintTask(
        job_id=uuid4(),
        zpl_code='^XA^XZ',
        printer_ip='127.0.0.1',
        printer_port=9100,
        marking_date=date(2026, 12, 18),
        expiration_date=date(2026, 12, 18),
        batch_number='test',
        first_box=1,
        boxes_count=boxes_count,
        printer_type='zebra',
        batch_size=batch_size,
        buffer_limit=buffer_limit,
    )


def test_wait_for_formats_consumption_uses_same_socket_and_waits_buffer_full(monkeypatch):
    queue = PrinterQueue(lambda: None)
    task = _queue_task()
    sock = object()
    statuses = [
        {'ok': True, 'paused': False, 'partial_format': False, 'buffer_full': True, 'formats_in_buffer': '000'},
        {'ok': True, 'paused': False, 'partial_format': False, 'buffer_full': False, 'formats_in_buffer': '000'},
    ]
    calls = []

    async def fake_query(self, task_arg, sock_arg, timeout=1.0):
        calls.append((sock_arg, timeout))
        return statuses.pop(0)

    monkeypatch.setattr(PrinterQueue, '_query_status', fake_query)
    monkeypatch.setattr('services.print_queue.BUFFER_CHECK_INTERVAL', 0)

    asyncio.run(queue._wait_for_formats_consumption(task, 0, sock=sock))

    # Оба запроса ушли по рабочему сокету задания, а не через новое подключение.
    assert len(calls) == 2
    assert all(call_sock is sock for call_sock, _ in calls)
    assert statuses == []


def test_wait_for_formats_consumption_raises_on_partial_format(monkeypatch):
    queue = PrinterQueue(lambda: None)
    task = _queue_task()

    async def fake_query(self, task_arg, sock_arg, timeout=1.0):
        return {'ok': True, 'paused': False, 'partial_format': True, 'buffer_full': False, 'formats_in_buffer': '000'}

    monkeypatch.setattr(PrinterQueue, '_query_status', fake_query)

    with pytest.raises(ConnectionError, match='partial format'):
        asyncio.run(queue._wait_for_formats_consumption(task, 0, sock=object()))


class _FakeDB:
    def __init__(self, job):
        self.job = job

    async def get(self, model, object_id):
        return self.job

    async def commit(self):
        pass


def test_print_boxes_zebra_uses_single_connection_and_same_socket_status(monkeypatch):
    connections = []
    hs_response = _hs_response(partial=False, formats='000')

    def fake_create_connection(address, timeout=None):
        sock = FakeSocket(hs_response=hs_response)
        connections.append(sock)
        return sock

    async def fake_clear(*args, **kwargs):
        return {'success': True}

    monkeypatch.setattr(socket, 'create_connection', fake_create_connection)
    monkeypatch.setattr('services.print_queue.clear_printer_queue_async', fake_clear)
    monkeypatch.setattr('services.print_queue.TSC_CLEAR_SETTLE', 0)

    queue = PrinterQueue(lambda: None)
    task = _queue_task(boxes_count=3, batch_size=2, buffer_limit=25)
    job = SimpleNamespace(status='processing', printed_count=0, completed_at=None)
    db = _FakeDB(job)

    asyncio.run(queue._print_boxes(task, db, '^XA^XZ', 0))

    # Всё задание (3 этикетки, 2 логические пачки) — через ОДНО подключение.
    assert len(connections) == 1
    sock = connections[0]
    assert sock.closed is True
    # Все этикетки ушли в тот же сокет, а статус ~HS опрашивался по нему же.
    assert len([d for d in sock.sent if b'^XA^XZ' in d]) == 3
    assert sock.hs_queries >= 3
    assert job.status == 'completed'
    assert job.printed_count == 3
    assert task.printed_count == 3


def test_process_task_recovers_partial_format_before_printing(monkeypatch):
    queue = PrinterQueue(lambda: None)
    task = _queue_task(boxes_count=1)
    job = SimpleNamespace(status='new', printed_count=0, error_message=None)

    statuses = [
        {'ok': True, 'paused': False, 'partial_format': True},
        {'ok': True, 'paused': False, 'partial_format': False},
    ]
    status_calls = []
    recovered = []
    printed = []

    async def fake_status(*args, **kwargs):
        status_calls.append(args)
        return statuses.pop(0)

    async def fake_recover(*args, **kwargs):
        recovered.append(args)
        return {'success': True}

    async def fake_print_boxes(task_arg, db_arg, prepared_code, start_index):
        printed.append((task_arg.job_id, start_index))

    monkeypatch.setattr('services.print_queue.check_printer_status_async', fake_status)
    monkeypatch.setattr('services.print_queue.recover_partial_format_async', fake_recover)
    monkeypatch.setattr(queue, '_print_boxes', fake_print_boxes)
    monkeypatch.setattr('services.print_queue.asyncio.sleep', _async_noop)

    asyncio.run(queue._process_task(task, _FakeDB(job)))

    assert len(recovered) == 1
    assert recovered[0] == ('127.0.0.1', 9100)
    assert len(status_calls) == 2
    assert printed == [(task.job_id, 0)]


async def _async_noop(*args, **kwargs):
    return None
