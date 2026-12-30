# tests/integration/test_http_print_flow.py
"""Интеграционные HTTP-сценарии печати (роутеры + БД + внешние сервисы).

Покрывают:
* выгрузку кодов DataMatrix в TXT и запуск печати с тем же ``codes_token`` —
  внешний сервис вызывается один раз, в задание попадают те же коды;
* ошибку сервиса кодов при запуске печати — редирект с ошибкой, задание не
  создаётся;
* бейдж статуса УИП и запрет печати черновика при ``UIP_BLOCK_DRAFT=1``;
* ожидание снятия паузы принтера в очереди (``~HS`` с флагом паузы).
"""

import asyncio
from datetime import date
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from starlette.testclient import TestClient

from database import get_db, init_db
from main import app
from models import CodeTemplate, PrintJob, Product
from security import get_current_user
from services import uip_service
from services.print_queue import PrinterQueue
from services.print_task_payload import serialize_task_payload
from tests.integration.fakes import (
    FakeZebraPrinter,
    make_engine,
    make_job,
    make_session_maker,
    make_task,
    seed_print_context,
    wait_job_done,
)


class _FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _FakeHttp:
    """Подменяет httpx.AsyncClient: отвечает на GET к сервисам кодов/УИП."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def client_class(self):
        outer = self

        class _Client:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, url, params=None, headers=None):
                outer.calls.append((url, params, headers))
                status_code, payload = outer.handler(url, params)
                return _FakeResponse(status_code, payload)

        return _Client


class _FakeQueue:
    def __init__(self):
        self.tasks = []

    async def enqueue(self, task):
        self.tasks.append(task)


def _client(session_maker, user, queue=None):
    async def override_get_db():
        async with session_maker() as session:
            yield session

    async def override_user():
        return user

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_user
    if queue is not None:
        app.state.printer_queue = queue
    return TestClient(app, follow_redirects=False)


def _cleanup_client():
    app.dependency_overrides.clear()
    if hasattr(app.state, 'printer_queue'):
        app.state.printer_queue = None


def _print_form(seed, *, batch_number='HTTP', first_box=1, last_box=3, codes_token=''):
    return {
        'product_id': str(seed['product'].id),
        'template_id': str(seed['template'].id),
        'printer_id': str(seed['printer'].id),
        'batch_number': batch_number,
        'marking_date': '2026-12-29',
        'first_box': str(first_box),
        'last_box': str(last_box),
        'gtin': seed['product'].gtin,
        'gtin_unit': seed['product'].gtin_unit or '',
        'article': seed['product'].article,
        'codes_token': codes_token,
    }


@pytest.fixture
def http_env(temp_database, monkeypatch):
    monkeypatch.setattr('services.print_queue.TSC_CLEAR_SETTLE', 0)
    fake_printer = FakeZebraPrinter()
    engine = make_engine(temp_database, null_pool=True)
    session_maker = make_session_maker(engine)

    async def prepare():
        await init_db(engine)
        async with session_maker() as session:
            seed = await seed_print_context(
                session,
                port=fake_printer.port,
                printer_type='zebra',
            )
            seed['product'].external_uuid = f'uuid-{uuid4().hex}'
            seed['template'].is_print_gtin_unit = True
            await session.commit()
            return seed

    seed = asyncio.run(prepare())
    try:
        yield {
            'engine': engine,
            'session_maker': session_maker,
            'printer': fake_printer,
            'seed': seed,
        }
    finally:
        _cleanup_client()
        fake_printer.stop()
        asyncio.run(engine.dispose())


def test_codes_txt_and_print_start_reuse_same_codes(http_env, monkeypatch):
    env = http_env
    seed = env['seed']
    codes = [f'CODE-{i}' for i in range(1, 4)]
    fake_http = _FakeHttp(
        lambda url, params: (
            (200, {'codes': list(codes)}) if '/codes/api/' in url else (500, {'message': 'unexpected url'})
        ),
    )
    monkeypatch.setattr(httpx, 'AsyncClient', fake_http.client_class())
    queue = _FakeQueue()
    client = _client(env['session_maker'], seed['user'], queue=queue)
    try:
        r = client.get(
            '/api/printing/codes/txt',
            params={
                'product_id': str(seed['product'].id),
                'template_id': str(seed['template'].id),
                'amount': len(codes),
            },
        )
        assert r.status_code == 200, r.text
        assert r.text.splitlines() == codes
        token = r.headers.get('X-Codes-Token')
        assert token
        assert r.headers.get('X-Codes-Count') == str(len(codes))
        assert len(fake_http.calls) == 1
        url, params, _headers = fake_http.calls[0]
        assert '/codes/api/get_codes_for_printer_by_product_uuid/' in url
        assert params['uuid_product'] == seed['product'].external_uuid
        assert params['amount_codes'] == len(codes)

        r2 = client.post(
            '/printing/start',
            data=_print_form(
                seed,
                batch_number='HTTP-1',
                codes_token=token,
            ),
        )
        assert r2.status_code == 303, r2.text
        assert r2.headers['location'].startswith('/printing?success=')
        # Коды повторно не запрашивались.
        assert len(fake_http.calls) == 1
        assert len(queue.tasks) == 1
        task = queue.tasks[0]
        assert task.datamatrix_codes == codes
        assert task.boxes_count == 3
        assert task.first_box == 1

        async def fetch_job():
            async with env['session_maker']() as session:
                return (await session.execute(select(PrintJob))).scalars().all()

        jobs = asyncio.run(fetch_job())
        assert len(jobs) == 1
        job = jobs[0]
        assert job.status == 'pending'
        assert job.boxes_count == 3
        assert job.task_payload is not None
    finally:
        client.close()


def test_print_start_quantity_without_box_and_optional_fields(http_env, monkeypatch):
    env = http_env
    seed = env['seed']

    async def make_static_template():
        async with env['session_maker']() as session:
            template = await session.get(CodeTemplate, seed['template'].id)
            template.print_code = '^XA^FDСтатичная надпись^FS^XZ'
            template.is_print_gtin_unit = False
            await session.commit()

    asyncio.run(make_static_template())
    queue = _FakeQueue()
    client = _client(env['session_maker'], seed['user'], queue=queue)
    try:
        r = client.post(
            '/printing/start',
            data={
                'product_id': str(seed['product'].id),
                'template_id': str(seed['template'].id),
                'printer_id': str(seed['printer'].id),
                'quantity': '4',
            },
        )
        assert r.status_code == 303, r.text
        assert r.headers['location'].startswith('/printing?success=')
        assert len(queue.tasks) == 1
        task = queue.tasks[0]
        assert task.first_box == 1
        assert task.boxes_count == 4
        assert task.batch_number == '—'
        assert task.marking_date == date.today()
    finally:
        client.close()


def test_print_start_product_requirements_for_placeholders(http_env, monkeypatch):
    env = http_env
    seed = env['seed']

    async def make_datamatrix_without_uuid():
        async with env['session_maker']() as session:
            product = await session.get(Product, seed['product'].id)
            template = await session.get(CodeTemplate, seed['template'].id)
            product.external_uuid = None
            template.print_code = '^XA^FD{datamatrix}^FS^XZ'
            template.is_print_gtin_unit = True
            await session.commit()

    asyncio.run(make_datamatrix_without_uuid())
    queue = _FakeQueue()
    client = _client(env['session_maker'], seed['user'], queue=queue)
    try:
        r = client.post('/printing/start', data=_print_form(seed))
        assert r.status_code == 303
        assert r.headers['location'].startswith('/printing?error=')
        assert len(queue.tasks) == 0

        async def make_uip_without_gtin_unit():
            async with env['session_maker']() as session:
                product = await session.get(Product, seed['product'].id)
                template = await session.get(CodeTemplate, seed['template'].id)
                product.external_uuid = f'uuid-{uuid4().hex}'
                product.gtin_unit = None
                template.print_code = '^XA^FD{UIP}^FS^XZ'
                template.is_print_gtin_unit = False
                await session.commit()

        asyncio.run(make_uip_without_gtin_unit())
        r2 = client.post('/printing/start', data=_print_form(seed))
        assert r2.status_code == 303
        assert r2.headers['location'].startswith('/printing?error=')
        assert len(queue.tasks) == 0
    finally:
        client.close()


def test_print_start_codes_service_error_creates_no_job(http_env, monkeypatch):
    env = http_env
    seed = env['seed']
    fake_http = _FakeHttp(
        lambda url, params: (
            (404, {'message': 'У продукта нет кодов'}) if '/codes/api/' in url else (500, {'message': 'unexpected url'})
        ),
    )
    monkeypatch.setattr(httpx, 'AsyncClient', fake_http.client_class())
    queue = _FakeQueue()
    client = _client(env['session_maker'], seed['user'], queue=queue)
    try:
        r = client.post('/printing/start', data=_print_form(seed))
        assert r.status_code == 303
        assert r.headers['location'].startswith('/printing?error=')
        assert len(queue.tasks) == 0

        async def count_jobs():
            async with env['session_maker']() as session:
                return len((await session.execute(select(PrintJob))).scalars().all())

        assert asyncio.run(count_jobs()) == 0
    finally:
        client.close()


def test_uip_badge_and_draft_print_block(http_env, monkeypatch):
    env = http_env
    seed = env['seed']

    async def prepare_uip_template():
        async with env['session_maker']() as session:
            product = await session.get(Product, seed['product'].id)
            template = await session.get(CodeTemplate, seed['template'].id)
            product.external_uuid = None
            template.print_code = '^XA^FO20,20^BXN,4,200^FD{UIP}^FS^XZ'
            template.is_print_gtin_unit = False
            await session.commit()

    asyncio.run(prepare_uip_template())
    seed['product'].external_uuid = None
    seed['template'].print_code = '^XA^FO20,20^BXN,4,200^FD{UIP}^FS^XZ'
    seed['template'].is_print_gtin_unit = False

    fake_http = _FakeHttp(
        lambda url, params: (
            (
                404,
                {
                    'number': 'UIP',
                    'status': 'draft',
                    'status_display': 'Черновик',
                    'is_active': False,
                    'detail': 'УИП в статусе черновика',
                },
            )
            if '/uip/api/' in url
            else (500, {'message': 'unexpected url'})
        )
    )
    monkeypatch.setattr(httpx, 'AsyncClient', fake_http.client_class())
    monkeypatch.setattr(uip_service, 'UIP_STATE_CACHE_TTL', 0)
    uip_service._state_cache.clear()

    queue = _FakeQueue()
    client = _client(env['session_maker'], seed['user'], queue=queue)
    try:
        r = client.get(
            '/api/printing/uip-status',
            params={
                'product_id': str(seed['product'].id),
                'template_id': str(seed['template'].id),
                'marking_date': '2026-12-29',
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body['applies'] is True
        assert body['status'] == 'draft'
        assert body['printable'] is True  # по умолчанию черновик разрешён
        assert body['state'] == 'ok'
        assert len(fake_http.calls) == 1

        # При включённом запрете черновика печать отклоняется без задания.
        monkeypatch.setattr(uip_service, 'UIP_BLOCK_DRAFT', True)
        uip_service._state_cache.clear()
        r2 = client.get(
            '/api/printing/uip-status',
            params={
                'product_id': str(seed['product'].id),
                'template_id': str(seed['template'].id),
                'marking_date': '2026-12-29',
            },
        )
        assert r2.status_code == 200
        assert r2.json()['state'] == 'forbidden'
        assert r2.json()['printable'] is False

        r3 = client.post('/printing/start', data=_print_form(seed))
        assert r3.status_code == 303
        assert r3.headers['location'].startswith('/printing?error=')
        assert len(queue.tasks) == 0
    finally:
        client.close()


def test_queue_waits_for_printer_unpause(temp_database, monkeypatch):
    monkeypatch.setattr('services.print_queue.TSC_CLEAR_SETTLE', 0)
    fake = FakeZebraPrinter(paused_count=2)
    engine = make_engine(temp_database)
    session_maker = make_session_maker(engine)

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
                    codes=['0104601751028662215a_b0!\x1d93wr1V'],
                    batch_number='PAUSE',
                )
                job = make_job(
                    seed,
                    job_id=job_id,
                    boxes_count=1,
                    batch_number='PAUSE',
                    task_payload=serialize_task_payload(task),
                )
                session.add(job)
                await session.commit()

            async def db_getter():
                async with session_maker() as session:
                    yield session

            queue = PrinterQueue(db_getter=db_getter)
            await queue.start()
            await queue.enqueue(task)
            status, printed, payload = await wait_job_done(
                session_maker,
                job.id,
                timeout=20.0,
            )
            await queue.stop()
            assert status == 'completed'
            assert printed == 1
            assert payload is None
            assert fake.labels_received() == 1
        finally:
            await engine.dispose()

    try:
        asyncio.run(asyncio.wait_for(scenario(), timeout=30.0))
    finally:
        fake.stop()
