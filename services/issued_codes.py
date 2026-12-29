# services/issued_codes.py
"""Хранение выданных кодов DataMatrix в БД (ТЗ: переживают рестарт сервиса).

Сервис кодов выдаёт НОВЫЕ коды на каждый запрос, поэтому выдача для .txt
запоминается в таблице ``issued_print_codes`` и однократно забирается при
старте печати по токену. Записи старше ``CODES_RETENTION_DAYS`` (15 дней)
удаляются при новой выдаче и при старте сервиса.
"""

import json
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from models import IssuedPrintCode

CODES_TOKEN_TTL = 30 * 60  # секунд, сколько токен ждёт нажатия «Напечатать»
CODES_RETENTION_DAYS = 15  # дней храним неиспользованные выдачи в БД


def _utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def serialize_codes(codes) -> str:
    return json.dumps([str(code) for code in codes], ensure_ascii=False)


def deserialize_codes(raw: str) -> list[str]:
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError('codes должен быть JSON-списком')
    return [str(item) for item in data]


async def cleanup_old_codes(db, *, now: datetime | None = None) -> int:
    """Удалить выдачи старше CODES_RETENTION_DAYS (15 дней)."""
    cutoff = _utc(now) - timedelta(days=CODES_RETENTION_DAYS)
    result = await db.execute(delete(IssuedPrintCode).where(IssuedPrintCode.created_at < cutoff))
    return int(getattr(result, 'rowcount', 0) or 0)


async def store_codes_for_print(
    db,
    codes,
    *,
    user_id,
    product_id,
    template_id,
    first_box,
    now: datetime | None = None,
) -> str:
    """Сохранить коды, выданные для .txt; вернуть токен выдачи."""
    await cleanup_old_codes(db, now=now)
    token = secrets.token_urlsafe(16)
    row = IssuedPrintCode(
        token=token,
        user_id=user_id,
        product_id=product_id,
        template_id=template_id,
        first_box=int(first_box),
        amount=len(codes),
        codes=serialize_codes(codes),
        created_at=_utc(now),
    )
    db.add(row)
    await db.flush()
    return token


async def take_codes_for_print(
    db,
    token,
    *,
    user_id,
    product_id,
    template_id,
    first_box,
    amount,
    now: datetime | None = None,
) -> list | None:
    """Взять коды из выдачи .txt однократно, если они подходят к печати.

    ``None`` — токена нет, он истёк (CODES_TOKEN_TTL) или параметры печати не
    совпадают (другой пользователь/продукт/шаблон/первая коробка/количество):
    тогда коды запрашиваются у сервиса заново.
    """
    if not token:
        return None
    row = await db.scalar(select(IssuedPrintCode).where(IssuedPrintCode.token == str(token)))
    if row is None:
        return None

    now_utc = _utc(now)
    created_utc = _utc(row.created_at)
    if now_utc - created_utc > timedelta(seconds=CODES_TOKEN_TTL):
        return None

    if (
        row.user_id != user_id
        or row.product_id != product_id
        or row.template_id != template_id
        or row.first_box != int(first_box)
        or row.amount != int(amount)
    ):
        return None

    codes = deserialize_codes(row.codes)
    if len(codes) != int(amount):
        return None

    await db.delete(row)
    await db.flush()
    return codes
