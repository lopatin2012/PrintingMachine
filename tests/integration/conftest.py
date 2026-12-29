# tests/integration/conftest.py
"""Общие фикстуры интеграционных тестов (требуют PostgreSQL)."""

from uuid import uuid4

import psycopg2
import pytest

from database import DB_HOST, DB_PASSWORD, DB_PORT, DB_USER


@pytest.fixture
def temp_database():
    """Временная пустая БД на том же PostgreSQL; дропается после теста."""
    base = dict(
        user=DB_USER,
        password=DB_PASSWORD,
        host=DB_HOST,
        port=int(DB_PORT),
    )
    try:
        admin = psycopg2.connect(dbname='postgres', **base)
    except Exception as e:
        pytest.skip(f'PostgreSQL недоступен для интеграционного теста: {e}')
    admin.autocommit = True
    name = f'printing_machine_it_{uuid4().hex[:8]}'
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
