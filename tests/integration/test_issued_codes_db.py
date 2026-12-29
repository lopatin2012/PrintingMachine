"""Интеграционные тесты БД-выдачи кодов DataMatrix (.txt → печать)."""

import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from database import init_db
from models import IssuedPrintCode
from services.issued_codes import (
    cleanup_old_codes,
    store_codes_for_print,
    take_codes_for_print,
)
from tests.integration.fakes import (
    make_engine,
    make_session_maker,
    seed_print_context,
)

BASE_TIME = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
CODES = ['CODE-1', 'CODE-2', 'CODE-3']


def _store_params(seed, **overrides):
    params = dict(
        user_id=seed['user'].id,
        product_id=seed['product'].id,
        template_id=seed['template'].id,
        first_box=1,
    )
    params.update(overrides)
    return params


def _take_params(seed, **overrides):
    params = dict(_store_params(seed), amount=len(CODES))
    params.update(overrides)
    return params


def test_store_persists_and_take_is_one_time_across_sessions(temp_database):
    engine = make_engine(temp_database, null_pool=True)
    session_maker = make_session_maker(engine)

    async def scenario():
        try:
            await init_db(engine)
            async with session_maker() as session:
                seed = await seed_print_context(
                    session,
                    port=9100,
                    printer_type='zebra',
                )
                await session.commit()

            async with session_maker() as session:
                token = await store_codes_for_print(
                    session,
                    CODES,
                    **_store_params(seed),
                    now=BASE_TIME,
                )
                await session.commit()
                assert token

            # Новая сессия (аналогично после рестарта сервиса): коды в БД.
            async with session_maker() as session:
                rows = (await session.execute(select(IssuedPrintCode))).scalars().all()
                assert len(rows) == 1
                assert rows[0].token == token
                assert rows[0].amount == len(CODES)

                taken = await take_codes_for_print(
                    session,
                    token,
                    **_take_params(seed),
                    now=BASE_TIME + timedelta(minutes=5),
                )
                assert taken == CODES
                await session.commit()

            async with session_maker() as session:
                assert (
                    await take_codes_for_print(
                        session,
                        token,
                        **_take_params(seed),
                        now=BASE_TIME + timedelta(minutes=6),
                    )
                    is None
                )
                rows = (await session.execute(select(IssuedPrintCode))).scalars().all()
                assert rows == []
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_mismatch_and_expired_token_do_not_consume_valid_issue(temp_database):
    engine = make_engine(temp_database, null_pool=True)
    session_maker = make_session_maker(engine)

    async def scenario():
        try:
            await init_db(engine)
            async with session_maker() as session:
                seed = await seed_print_context(
                    session,
                    port=9100,
                    printer_type='zebra',
                )
                await session.commit()

            from uuid import uuid4

            async with session_maker() as session:
                token = await store_codes_for_print(
                    session,
                    CODES,
                    **_store_params(seed),
                    now=BASE_TIME,
                )
                await session.commit()

            for override in (
                {'user_id': uuid4()},
                {'product_id': uuid4()},
                {'template_id': uuid4()},
                {'first_box': 5},
                {'amount': 2},
            ):
                async with session_maker() as session:
                    assert (
                        await take_codes_for_print(
                            session,
                            token,
                            **_take_params(seed, **override),
                            now=BASE_TIME,
                        )
                        is None
                    )

            # Истёкший TTL (30 минут) — тоже None, запись не удалена.
            async with session_maker() as session:
                assert (
                    await take_codes_for_print(
                        session,
                        token,
                        **_take_params(seed),
                        now=BASE_TIME + timedelta(minutes=31),
                    )
                    is None
                )
                assert await session.scalar(select(IssuedPrintCode)) is not None

            # Правильный вызов в пределах TTL забирает коды.
            async with session_maker() as session:
                assert (
                    await take_codes_for_print(
                        session,
                        token,
                        **_take_params(seed),
                        now=BASE_TIME + timedelta(minutes=10),
                    )
                    == CODES
                )
                await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_cleanup_removes_codes_older_than_15_days(temp_database):
    engine = make_engine(temp_database, null_pool=True)
    session_maker = make_session_maker(engine)

    async def scenario():
        try:
            await init_db(engine)
            async with session_maker() as session:
                seed = await seed_print_context(
                    session,
                    port=9100,
                    printer_type='zebra',
                )
                await session.commit()

            async with session_maker() as session:
                old_token = await store_codes_for_print(
                    session,
                    ['OLD'],
                    **_store_params(seed),
                    now=BASE_TIME - timedelta(days=16),
                )
                recent_token = await store_codes_for_print(
                    session,
                    ['NEW'],
                    **_store_params(seed),
                    now=BASE_TIME - timedelta(days=14),
                )
                await session.commit()

            async with session_maker() as session:
                removed = await cleanup_old_codes(session, now=BASE_TIME)
                await session.commit()
                assert removed == 1
                rows = (await session.execute(select(IssuedPrintCode))).scalars().all()
                assert [r.token for r in rows] == [recent_token]
                assert old_token != recent_token

            # Новая выдача (store) тоже чистит старые записи (если бы были).
            async with session_maker() as session:
                old2 = await store_codes_for_print(
                    session,
                    ['OLD2'],
                    **_store_params(seed),
                    now=BASE_TIME,
                )
                await session.commit()
                assert await session.scalar(select(IssuedPrintCode).where(IssuedPrintCode.token == old2)) is not None
        finally:
            await engine.dispose()

    asyncio.run(scenario())
