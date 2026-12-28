# test_datamatrix_file.py
"""Тесты печати DataMatrix из файла (services/datamatrix_file.py).

Проверяем разбор TXT/CSV, защиту от пустых стикеров, расчёт положения
символа на этикетке, сборку ZPL с растром ``^GFA`` (без ``^BX``) и локальное
превью. Всё локально, без БД, сети и принтера.
"""

import io
from datetime import date
from uuid import uuid4

import pytest
from PIL import Image
from pylibdmtx.pylibdmtx import decode as dmtx_decode

from services.datamatrix_file import (
    MAX_CODE_BYTES,
    CodesFileError,
    LabelLayout,
    LabelLayoutError,
    build_label_zpl,
    decode_codes_text,
    find_unencodable_code,
    parse_codes_file,
    render_label_preview_png,
    validate_layout,
)
from services.datamatrix_renderer import (
    datamatrix_matrix_to_zpl_gfa,
    datamatrix_to_zpl_gfa,
    encode_datamatrix,
)
from services.print_queue import PrintTask, build_box_zpl

CODE = '0104601751028662215a_b1!\x1d93wr1V'
SECOND_CODE = '0104601751020529215TsqZb\x1d93wdcS'


# ── Разбор файла ────────────────────────────────────────────────────────────

def test_parse_txt_utf8_bom_crlf_and_blank_lines():
    raw = '\ufeff' + CODE + '\r\n\r\n' + SECOND_CODE + '\r\n'
    parsed = parse_codes_file(raw.encode('utf-8'), 'codes.txt')

    assert parsed.codes == [CODE, SECOND_CODE]
    assert parsed.encoding == 'utf-8-sig'
    assert parsed.skipped_empty >= 2
    assert parsed.invalid == []
    assert parsed.header_skipped is False


def test_parse_txt_keeps_gs_separator():
    parsed = parse_codes_file(CODE.encode('utf-8'), 'codes.txt')

    assert parsed.codes == [CODE]
    assert '\x1d' in parsed.codes[0]


def test_parse_txt_strips_leading_gs_separator():
    parsed = parse_codes_file(('\x1d' + CODE).encode('utf-8'), 'codes.txt')

    assert parsed.codes == [CODE]


def test_parse_cp1251():
    text = 'Код123'
    text_and_encoding = decode_codes_text(text.encode('cp1251'))
    assert text_and_encoding == (text, 'cp1251')

    parsed = parse_codes_file(text.encode('cp1251'), 'codes.txt')
    assert parsed.codes == [text]
    assert parsed.encoding == 'cp1251'


def test_parse_utf16_bom():
    parsed = parse_codes_file(CODE.encode('utf-16'), 'codes.txt')

    assert parsed.codes == [CODE]
    assert parsed.encoding == 'utf-16'


def test_parse_rejects_excel_file():
    with pytest.raises(CodesFileError, match='Excel'):
        parse_codes_file(b'PK\x03\x04fake-xlsx', 'codes.xlsx')


def test_parse_rejects_binary_file():
    with pytest.raises(CodesFileError, match='двоичный'):
        parse_codes_file(b'\x89PNG\r\n\x1a\n\x00\x00binary', 'codes.txt')


def test_parse_csv_header_and_semicolon():
    raw = (
        'Код;GTIN;Количество\n'
        f'{CODE};04601751028662;1\n'
        f'{SECOND_CODE};04601751020529;2\n'
    )
    parsed = parse_codes_file(raw.encode('utf-8'), 'codes.csv')

    assert parsed.codes == [CODE, SECOND_CODE]
    assert parsed.header_skipped is True


def test_parse_duplicates_are_kept_and_counted():
    raw = f'{CODE}\n{CODE}\n{SECOND_CODE}\n'.encode('utf-8')
    parsed = parse_codes_file(raw, 'codes.txt')

    assert parsed.codes == [CODE, CODE, SECOND_CODE]
    assert parsed.duplicates == 1


def test_parse_accepts_more_than_20000_codes_and_file_over_10mb():
    count = 20001
    suffix = 'A' * 520
    raw = '\n'.join(f'{index:06d}{suffix}' for index in range(count)).encode('utf-8')

    assert len(raw) > 10 * 1024 * 1024
    parsed = parse_codes_file(raw, 'big.txt')

    assert len(parsed.codes) == count
    assert parsed.codes[0] == '000000' + suffix
    assert parsed.codes[-1] == '020000' + suffix
    assert parsed.invalid == []


def test_parse_skips_too_long_and_nul_codes():
    too_long = 'A' * (MAX_CODE_BYTES + 1)
    raw = f'{CODE}\n{too_long}\nBAD\x00CODE\n'.encode('utf-8')
    parsed = parse_codes_file(raw, 'codes.txt')

    assert parsed.codes == [CODE]
    assert len(parsed.invalid) == 2


def test_parse_empty_file_raises():
    with pytest.raises(CodesFileError):
        parse_codes_file(b'', 'codes.txt')


def test_parse_only_header_and_blanks_raises():
    with pytest.raises(CodesFileError):
        parse_codes_file('Код\n\n\n'.encode('utf-8'), 'codes.txt')


# ── Раскладка и ZPL ─────────────────────────────────────────────────────────

def test_validate_layout_normalizes_numbers():
    layout = validate_layout(
        LabelLayout(width_mm='58', height_mm='40', module_dots='6', dpi='203')
    )
    assert layout.width_mm == 58.0
    assert layout.module_dots == 6


@pytest.mark.parametrize(
    'layout',
    [
        LabelLayout(width_mm=1),
        LabelLayout(height_mm=1000),
        LabelLayout(module_dots=0),
        LabelLayout(module_dots=50),
        LabelLayout(offset_x_mm=500),
        LabelLayout(dpi=10),
    ],
)
def test_validate_layout_rejects_bad_values(layout):
    with pytest.raises(LabelLayoutError):
        validate_layout(layout)


def test_build_label_zpl_normalizes_leading_fnc1_once():
    layout = LabelLayout(width_mm=58, height_mm=40, module_dots=6, dpi=203)
    expected, _ = build_label_zpl(CODE, layout)
    for prefix in ('\x1d', '\x1d\x1d', '\\1', '_1', '\\1\x1d'):
        zpl, _ = build_label_zpl(prefix + CODE, layout)
        assert zpl == expected, prefix


def test_build_label_zpl_uses_raster_and_label_size():
    layout = LabelLayout(width_mm=58, height_mm=40, module_dots=6, dpi=203)
    zpl, geometry = build_label_zpl(CODE, layout)

    assert '^GFA,' in zpl
    assert '^BX' not in zpl
    assert CODE not in zpl
    assert f'^PW{geometry.label_width_dots}' in zpl
    assert f'^LL{geometry.label_height_dots}' in zpl
    assert '^LH0,0' in zpl

    # 58×40 мм при 203 dpi — 464×320 точек.
    assert geometry.label_width_dots == 464
    assert geometry.label_height_dots == 320
    assert geometry.symbol_width_dots == (geometry.matrix_cols + 4) * 6
    assert geometry.symbol_height_dots == (geometry.matrix_rows + 4) * 6
    assert 0 <= geometry.x_dots
    assert 0 <= geometry.y_dots
    assert geometry.x_dots + geometry.symbol_width_dots <= geometry.label_width_dots
    assert geometry.y_dots + geometry.symbol_height_dots <= geometry.label_height_dots


def test_label_is_centered_without_offset():
    layout = LabelLayout(width_mm=58, height_mm=40, module_dots=6, dpi=203)
    _zpl, geometry = build_label_zpl(CODE, layout)

    expected_x = (geometry.label_width_dots - geometry.symbol_width_dots) // 2
    expected_y = (geometry.label_height_dots - geometry.symbol_height_dots) // 2
    assert geometry.x_dots == expected_x
    assert geometry.y_dots == expected_y
    assert geometry.offset_x_dots == 0
    assert geometry.offset_y_dots == 0


def test_offset_is_clamped_to_label_bounds():
    # Этикетка впритык: символ 144×144 точки при поле 160×160, смещать
    # разрешено только на 8 точек в каждую сторону.
    layout = LabelLayout(
        width_mm=20, height_mm=20, module_dots=6,
        offset_x_mm=200, offset_y_mm=-200, dpi=203,
    )
    _zpl, geometry = build_label_zpl(CODE, layout)

    assert geometry.x_dots >= 0
    assert geometry.y_dots >= 0
    assert geometry.x_dots + geometry.symbol_width_dots <= geometry.label_width_dots
    assert geometry.y_dots + geometry.symbol_height_dots <= geometry.label_height_dots
    assert geometry.offset_x_dots > 0
    assert geometry.offset_y_dots < 0


def test_positive_and_negative_offsets_move_symbol():
    base = LabelLayout(width_mm=58, height_mm=40, module_dots=6, dpi=203)
    _zpl, center = build_label_zpl(CODE, base)
    _zpl, right = build_label_zpl(
        CODE, LabelLayout(width_mm=58, height_mm=40, module_dots=6, offset_x_mm=3, dpi=203)
    )
    _zpl, left = build_label_zpl(
        CODE, LabelLayout(width_mm=58, height_mm=40, module_dots=6, offset_x_mm=-3, dpi=203)
    )

    assert right.x_dots > center.x_dots
    assert left.x_dots < center.x_dots
    assert right.offset_x_mm > 0
    assert left.offset_x_mm < 0


def test_symbol_too_large_raises():
    layout = LabelLayout(width_mm=5, height_mm=5, module_dots=20, dpi=203)
    with pytest.raises(LabelLayoutError):
        build_label_zpl(CODE, layout)


def test_empty_code_rejected():
    with pytest.raises(CodesFileError):
        build_label_zpl('', LabelLayout())


def test_matrix_to_gfa_matches_data_to_gfa():
    matrix = encode_datamatrix(CODE)
    from_matrix = datamatrix_matrix_to_zpl_gfa(
        matrix, origin_x=10, origin_y=20, module_dots=6, quiet_zone=2
    )
    from_data = datamatrix_to_zpl_gfa(
        CODE, origin_x=10, origin_y=20, module_dots=6, quiet_zone=2
    )
    assert from_matrix == from_data


# ── Превью ──────────────────────────────────────────────────────────────────

def test_preview_png_has_label_size_and_decodes():
    layout = LabelLayout(width_mm=58, height_mm=40, module_dots=6, dpi=203)
    png, geometry = render_label_preview_png(CODE, layout)

    image = Image.open(io.BytesIO(png))
    assert image.size == (geometry.label_width_dots, geometry.label_height_dots)
    assert image.mode == 'RGB'

    # Символ нарисован в тех же координатах, что и при печати.
    symbol_area = image.crop((
        geometry.x_dots,
        geometry.y_dots,
        geometry.x_dots + geometry.symbol_width_dots,
        geometry.y_dots + geometry.symbol_height_dots,
    ))
    assert symbol_area.convert('L').getextrema()[0] < 128
    decoded = dmtx_decode(symbol_area.convert('L'))
    assert decoded, 'превью должно читаться как DataMatrix'
    # В режиме файла ведущий FNC1 один, а внутренний GS остаётся GS-байтом данных.
    assert decoded[0].data.decode('latin-1') == CODE


def test_preview_rejects_too_large_symbol():
    with pytest.raises(LabelLayoutError):
        render_label_preview_png(
            CODE, LabelLayout(width_mm=5, height_mm=5, module_dots=20)
        )


# ── Проверка кодов и очередь печати ─────────────────────────────────────────

def test_find_unencodable_code_returns_none_for_valid_codes():
    assert find_unencodable_code([CODE, SECOND_CODE]) is None


def test_find_unencodable_code_finds_too_long_code():
    problem = find_unencodable_code([CODE, 'A' * (MAX_CODE_BYTES + 1)])

    assert problem is not None
    assert problem[0] == 1
    assert problem[1]


def test_find_unencodable_code_checks_every_layout():
    # 20×20 мм при модуле 6 — 160×160 точек: короткий код помещается,
    # длинный требует матрицу больше и на этикетку уже не встаёт.
    layout = LabelLayout(width_mm=20, height_mm=20, module_dots=6)
    problem = find_unencodable_code([CODE, 'A' * 300], layout)

    assert problem is not None
    assert problem[0] == 1
    assert 'не помещается' in problem[1]
    assert find_unencodable_code([CODE], layout) is None


def _make_task(file_codes, layout):
    return PrintTask(
        job_id=uuid4(),
        zpl_code='^XA^XZ',
        printer_ip='127.0.0.1',
        printer_port=9100,
        marking_date=date(2026, 12, 13),
        expiration_date=date(2026, 12, 13),
        batch_number='test',
        first_box=1,
        boxes_count=len(file_codes),
        file_codes=file_codes,
        label_layout=layout,
    )


def test_build_box_zpl_uses_code_by_index():
    layout = LabelLayout(width_mm=58, height_mm=40, module_dots=6)
    task = _make_task([CODE, SECOND_CODE], layout)

    first = build_box_zpl(task, 0, '')
    second = build_box_zpl(task, 1, '')

    assert '^GFA,' in first and '^GFA,' in second
    assert first != second
    # Обе этикетки растровые — принтер не кодирует DataMatrix.
    assert '^BX' not in first and '^BX' not in second


def test_build_box_zpl_requires_layout():
    task = _make_task([CODE], None)
    with pytest.raises(RuntimeError):
        build_box_zpl(task, 0, '')


def test_build_box_zpl_rejects_missing_index():
    task = _make_task([CODE], LabelLayout())
    with pytest.raises(RuntimeError):
        build_box_zpl(task, 1, '')


def test_build_box_zpl_rejects_empty_code():
    task = _make_task([''], LabelLayout())
    with pytest.raises(RuntimeError):
        build_box_zpl(task, 0, '')


if __name__ == '__main__':
    import pytest
    pytest.main([__file__, '-v'])
