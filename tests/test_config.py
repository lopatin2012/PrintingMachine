# test_config.py
"""Тесты единого модуля конфигурации (config.py)."""

import pytest

import config
from config import (
    ConfigError,
    env_bool,
    env_float,
    env_int,
    env_list,
    env_str,
    printer_dpi,
    tsc_mileage_per_label,
)


def test_config_base_dir_is_repo_root():
    assert (config.CONFIG_BASE_DIR / 'main.py').exists()
    assert (config.CONFIG_BASE_DIR / 'alembic.ini').exists()


def test_env_str_defaults_and_strips(monkeypatch):
    monkeypatch.delenv('TEST_CONFIG_STR', raising=False)
    assert env_str('TEST_CONFIG_STR', 'default') == 'default'
    monkeypatch.setenv('TEST_CONFIG_STR', '  value  ')
    assert env_str('TEST_CONFIG_STR') == 'value'
    assert env_str('TEST_CONFIG_STR', strip=False) == '  value  '


def test_env_int_validation(monkeypatch):
    monkeypatch.delenv('TEST_CONFIG_INT', raising=False)
    assert env_int('TEST_CONFIG_INT', 5, min_value=0, max_value=10) == 5
    monkeypatch.setenv('TEST_CONFIG_INT', '')
    assert env_int('TEST_CONFIG_INT', 5) == 5
    monkeypatch.setenv('TEST_CONFIG_INT', '7')
    assert env_int('TEST_CONFIG_INT', 5, min_value=0, max_value=10) == 7

    monkeypatch.setenv('TEST_CONFIG_INT', 'abc')
    with pytest.raises(ConfigError, match='целым числом'):
        env_int('TEST_CONFIG_INT', 5)

    monkeypatch.setenv('TEST_CONFIG_INT', '11')
    with pytest.raises(ConfigError, match='<= 10'):
        env_int('TEST_CONFIG_INT', 5, max_value=10)

    monkeypatch.setenv('TEST_CONFIG_INT', '-1')
    with pytest.raises(ConfigError, match='>= 0'):
        env_int('TEST_CONFIG_INT', 5, min_value=0)


def test_env_float_validation(monkeypatch):
    monkeypatch.delenv('TEST_CONFIG_FLOAT', raising=False)
    assert env_float('TEST_CONFIG_FLOAT', 1.5) == 1.5
    monkeypatch.setenv('TEST_CONFIG_FLOAT', '2.25')
    assert env_float('TEST_CONFIG_FLOAT', 1.5, min_value=0) == 2.25

    monkeypatch.setenv('TEST_CONFIG_FLOAT', 'nope')
    with pytest.raises(ConfigError, match='числом'):
        env_float('TEST_CONFIG_FLOAT', 1.5)

    monkeypatch.setenv('TEST_CONFIG_FLOAT', 'nan')
    with pytest.raises(ConfigError, match='конечным'):
        env_float('TEST_CONFIG_FLOAT', 1.5)


def test_env_bool_validation(monkeypatch):
    monkeypatch.delenv('TEST_CONFIG_BOOL', raising=False)
    assert env_bool('TEST_CONFIG_BOOL', True) is True
    assert env_bool('TEST_CONFIG_BOOL', False) is False
    monkeypatch.setenv('TEST_CONFIG_BOOL', 'YES')
    assert env_bool('TEST_CONFIG_BOOL', False) is True
    monkeypatch.setenv('TEST_CONFIG_BOOL', 'off')
    assert env_bool('TEST_CONFIG_BOOL', True) is False
    monkeypatch.setenv('TEST_CONFIG_BOOL', 'maybe')
    with pytest.raises(ConfigError, match='логическим'):
        env_bool('TEST_CONFIG_BOOL')


def test_env_list_parses_comma_separated(monkeypatch):
    monkeypatch.delenv('TEST_CONFIG_LIST', raising=False)
    assert env_list('TEST_CONFIG_LIST') == ()
    monkeypatch.setenv('TEST_CONFIG_LIST', ' https://a.ru , ,https://b.ru ')
    assert env_list('TEST_CONFIG_LIST') == ('https://a.ru', 'https://b.ru')


def test_printer_dpi_reads_env_at_call_time(monkeypatch):
    monkeypatch.delenv('ZEBRA_DPI', raising=False)
    monkeypatch.delenv('TSC_DPI', raising=False)
    monkeypatch.delenv('PRINTER_DPI', raising=False)
    assert printer_dpi('zebra') == 203
    assert printer_dpi('tsc') == 203

    monkeypatch.setenv('PRINTER_DPI', '300')
    assert printer_dpi('zebra') == 300
    monkeypatch.setenv('ZEBRA_DPI', '600')
    monkeypatch.setenv('TSC_DPI', '300')
    assert printer_dpi('zebra') == 600
    assert printer_dpi('tsc') == 300
    monkeypatch.setenv('ZEBRA_DPI', 'not-a-number')
    assert printer_dpi('zebra') == 203


def test_tsc_mileage_per_label_validation(monkeypatch):
    monkeypatch.delenv('TSC_MILEAGE_PER_LABEL', raising=False)
    assert tsc_mileage_per_label() is None
    monkeypatch.setenv('TSC_MILEAGE_PER_LABEL', '1.5')
    assert tsc_mileage_per_label() == 1.5
    monkeypatch.setenv('TSC_MILEAGE_PER_LABEL', 'oops')
    with pytest.raises(ConfigError, match='числом'):
        tsc_mileage_per_label()
