"""Юнит-тесты сериализации выданных кодов DataMatrix."""

import pytest

from services.issued_codes import (
    CODES_RETENTION_DAYS,
    CODES_TOKEN_TTL,
    deserialize_codes,
    serialize_codes,
)


def test_retention_is_15_days_and_token_ttl_is_30_minutes():
    assert CODES_RETENTION_DAYS == 15
    assert CODES_TOKEN_TTL == 30 * 60


def test_serialize_deserialize_preserves_gs_and_non_ascii():
    codes = ['0104601751028662215a_b0!\x1d93wr1V', 'КОД-2']
    raw = serialize_codes(codes)
    assert deserialize_codes(raw) == codes


def test_deserialize_rejects_non_list():
    with pytest.raises(ValueError, match='JSON-списком'):
        deserialize_codes('{"codes": []}')
