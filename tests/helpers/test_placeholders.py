# test_placeholders.py
"""Тесты подсказки по плейсхолдерам (helpers/printers.py).

compute_placeholder_values() возвращает значения, которые редактор шаблонов
показывает при наведении на кнопку «Плейсхолдеры». Тесты проверяют, что
значения совпадают с реальной подстановкой substitute_placeholders() и что
описание PLACEHOLDER_INFO покрывает весь набор плейсхолдеров.
"""

from datetime import date

from helpers.printers import (
    PLACEHOLDER_INFO,
    UIP_GS,
    build_uip_codes,
    compute_placeholder_values,
    get_template_field_requirements,
    get_template_product_requirements,
    substitute_placeholders,
)

BATCH = '1564'
MARK = date(2026, 3, 5)
EXP = date(2026, 3, 15)
DATAMATRIX = '010460000000002421PREVIEW00001\x1d93DEMO'

GTIN = '04600000000017'
GTIN_UNIT = '04600000000024'
ARTICLE = 'AB12'

# Шаблон со всеми известными плейсхолдерами, каждый обрамлён | для точной
# проверки подставленного значения.
ALL_TEMPLATE = '^XA' + ''.join(f'|{p}|' for p, _ in PLACEHOLDER_INFO) + '^XZ'


def _kwargs(**overrides):
    data = dict(
        batch_number=BATCH,
        marking_date=MARK,
        expiration_date=EXP,
        current_box=7,
        gtin=GTIN,
        gtin_unit=GTIN_UNIT,
        article=ARTICLE,
        uip_include_batch=True,
        datamatrix=DATAMATRIX,
    )
    data.update(overrides)
    return data


def test_all_known_placeholders_have_values():
    values = compute_placeholder_values(ALL_TEMPLATE, **_kwargs())
    for placeholder, _ in PLACEHOLDER_INFO:
        assert placeholder in values


def test_values_match_substitution():
    kwargs = _kwargs()
    values = compute_placeholder_values(ALL_TEMPLATE, **kwargs)
    result = substitute_placeholders(ALL_TEMPLATE, **kwargs)

    # Каждое вычисленное значение реально подставлено.
    for placeholder, value in values.items():
        assert f'|{value}|' in result, placeholder

    # Не осталось незаменённых плейсхолдеров.
    assert '{' not in result


def test_current_box_is_five_digits():
    values = compute_placeholder_values(ALL_TEMPLATE, **_kwargs(current_box=7))
    assert values['{current_box}'] == '00007'
    assert values['{gs1_128_current_box}'] == '00007'


def test_dates_formats():
    values = compute_placeholder_values(ALL_TEMPLATE, **_kwargs())
    assert values['{marking_date_str}'] == '05.03.26'
    assert values['{expiration_date_str}'] == '15.03.26'
    assert values['{gs1_128_marking_date}'] == '260305'
    assert values['{gs1_128_expiry_date}'] == '260315'
    assert values['{gs1_128_expiration_date}'] == '260315'
    assert values['{gs1_128_batch}'] == '050326'
    assert values['{gs1_128_batch_number}'] == '050326'
    assert values['{batch_number_str}'] == '1564(050326)'


def test_gs_separator_is_group_separator():
    values = compute_placeholder_values(ALL_TEMPLATE, **_kwargs())
    assert values['{gs1_gs}'] == '\x1d'


def test_gtin_short_drops_leading_zero():
    values = compute_placeholder_values(ALL_TEMPLATE, **_kwargs())
    assert values['{gs1_gtin}'] == GTIN
    assert values['{gs1_gtin_short}'] == GTIN[1:]


def test_empty_gtin_values_are_blank():
    values = compute_placeholder_values(ALL_TEMPLATE, **_kwargs(gtin='', gtin_unit=''))
    assert values['{gs1_gtin}'] == ''
    assert values['{gs1_gtin_short}'] == ''
    assert values['{uip_gtin}'] == ''


def test_uip_batch_length_depends_on_article_placeholder():
    # Артикул есть в шаблоне: серийная часть = 32 - 14 - 6 - 4 = 8 знаков.
    with_article = compute_placeholder_values(ALL_TEMPLATE, **_kwargs())
    assert with_article['{uip_batch}'] == '15640000'

    # Артикул не в шаблоне: свободны 12 знаков.
    no_article_template = '^XA^FD{uip_batch}^FS^XZ'
    without_article = compute_placeholder_values(no_article_template, **_kwargs())
    assert without_article['{uip_batch}'] == '156400000000'


def test_uip_batch_zeros_when_batch_excluded():
    values = compute_placeholder_values(
        ALL_TEMPLATE,
        **_kwargs(uip_include_batch=False),
    )
    assert set(values['{uip_batch}']) == {'0'}
    assert len(values['{uip_batch}']) == 8


def test_uip_datamatrix_value():
    # {UIP}: (01) GTIN ГУ, (11) дата, (10) артикул+7 нулей, (21) коробка,
    # (90) GTIN единицы; между (10)/(21) и (21)/(90) — GS.
    values = compute_placeholder_values(ALL_TEMPLATE, **_kwargs())
    expected = f'01{GTIN}1126030510{ARTICLE}0000000{UIP_GS}2100007{UIP_GS}90{GTIN_UNIT}'
    assert values['{UIP}'] == expected


def test_uip_datamatrix_substitution():
    result = substitute_placeholders(
        '^XA^BXN,10,200^FD{UIP}^FS^XZ',
        **_kwargs(current_box=1),
    )
    expected = f'01{GTIN}1126030510{ARTICLE}0000000{UIP_GS}2100001{UIP_GS}90{GTIN_UNIT}'
    assert f'^FD{expected}^FS' in result
    assert '{UIP}' not in result


def test_uip_datamatrix_marker_only_when_requested():
    from services.datamatrix_renderer import UIP_DM_MARKER

    zpl = '^XA^BXN,10,200^FD{UIP}^FS^XZ'
    plain = substitute_placeholders(zpl, **_kwargs(current_box=1))
    marked = substitute_placeholders(
        zpl,
        **_kwargs(current_box=1, mark_uip=True),
    )
    assert UIP_DM_MARKER not in plain
    assert UIP_DM_MARKER in marked
    assert marked.replace(UIP_DM_MARKER, '') == plain


def test_uip_datamatrix_value_with_empty_gtin_unit():
    values = compute_placeholder_values(
        ALL_TEMPLATE,
        **_kwargs(gtin_unit=''),
    )
    assert values['{UIP}'] == (f'01{GTIN}1126030510{ARTICLE}0000000{UIP_GS}2100007{UIP_GS}90')


def test_uip_datamatrix_is_recognized_as_gs1():
    from services.datamatrix_renderer import is_gs1_data

    values = compute_placeholder_values(ALL_TEMPLATE, **_kwargs())
    assert is_gs1_data(values['{UIP}'])


def test_build_uip_codes_per_box():
    # Выгрузка TXT/PDF для шаблонов с {UIP}: по коду на коробку, начиная
    # с first_box (в коде коробка — 5 знаков).
    codes = build_uip_codes(
        gtin=GTIN,
        gtin_unit=GTIN_UNIT,
        article=ARTICLE,
        marking_date=MARK,
        amount=2,
        first_box=3,
    )
    expected = [
        f'01{GTIN}1126030510{ARTICLE}0000000{UIP_GS}2100003{UIP_GS}90{GTIN_UNIT}',
        f'01{GTIN}1126030510{ARTICLE}0000000{UIP_GS}2100004{UIP_GS}90{GTIN_UNIT}',
    ]
    assert codes == expected


def test_build_uip_codes_empty_returns_empty_list():
    assert (
        build_uip_codes(
            gtin=GTIN,
            gtin_unit=GTIN_UNIT,
            article=ARTICLE,
            marking_date=MARK,
            amount=0,
        )
        == []
    )


def test_datamatrix_value_passed_through():
    values = compute_placeholder_values(ALL_TEMPLATE, **_kwargs())
    assert values['{datamatrix}'] == DATAMATRIX


def test_template_requirements_static_template():
    req = get_template_field_requirements('^XA^FDстатичный текст^FS^XZ')
    assert req == {'batch': False, 'marking_date': False, 'box_number': False, 'expiration': False}


def test_template_requirements_batch_only():
    req = get_template_field_requirements('^FD{batch_number}^FS')
    assert req == {'batch': True, 'marking_date': False, 'box_number': False, 'expiration': False}


def test_template_requirements_marking_date_and_expiration():
    req = get_template_field_requirements('^FD{marking_date_str} {expiration_date_str}^FS')
    assert req == {'batch': False, 'marking_date': True, 'box_number': False, 'expiration': True}


def test_template_requirements_gs1_batch_is_marking_date():
    req = get_template_field_requirements('^FD{gs1_128_batch}^FS')
    assert req == {'batch': False, 'marking_date': True, 'box_number': False, 'expiration': False}


def test_template_requirements_box_number_and_uip():
    assert get_template_field_requirements('^FD{current_box}^FS')['box_number'] is True
    uip = get_template_field_requirements('^FD{UIP}^FS')
    assert uip == {'batch': False, 'marking_date': True, 'box_number': True, 'expiration': False}


def test_template_requirements_uip_batch_depends_on_flag():
    code = '^FD{uip_batch} {uip_marking_date}^FS'
    enabled = get_template_field_requirements(code, uip_include_batch=True)
    disabled = get_template_field_requirements(code, uip_include_batch=False)
    assert enabled['batch'] is True
    assert disabled['batch'] is False
    assert enabled['marking_date'] is True
    assert disabled['marking_date'] is True


def test_template_product_requirements_datamatrix():
    req = get_template_product_requirements('^FD{datamatrix}^FS')
    assert req == {'external_uuid': True, 'gtin_unit': False, 'article': False}


def test_template_product_requirements_uip():
    req = get_template_product_requirements('^FD{UIP}^FS')
    assert req == {'external_uuid': False, 'gtin_unit': True, 'article': True}
    req = get_template_product_requirements('^FD{uip_gtin} {uip_article} {uip_batch}^FS')
    assert req == {'external_uuid': False, 'gtin_unit': True, 'article': True}


def test_template_product_requirements_static():
    req = get_template_product_requirements('^XA^FDтекст^FS^XZ')
    assert req == {'external_uuid': False, 'gtin_unit': False, 'article': False}
