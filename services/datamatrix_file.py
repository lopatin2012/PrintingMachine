# services/datamatrix_file.py
"""Печать DataMatrix из файла (аналог NiceLabel).

Пользователь загружает файл с кодами (TXT или CSV, по одному коду в строке),
выбирает принтер и положение символа на этикетке. Модуль умеет:

* разбирать файл: пустые строки и заголовок пропускаются, кодировка
  определяется автоматически (UTF-8 с BOM / CP1251);
* строить ZPL-этикетку для каждого кода с уже растровым символом (``^GFA``),
  поэтому принтер не кодирует DataMatrix сам и пустые стикеры не печатаются;
* рисовать локальное превью этикетки — тем же расчётом модулей, размеров и
  координат, что и при печати.

Модуль не работает с БД и очередью печати: на входе коды и раскладка, на
выходе ZPL/PNG. Ошибки кодирования и раскладки — исключения
:class:`CodesFileError` / :class:`LabelLayoutError`.
"""

import csv
import io
import logging
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from PIL import Image

from services.codes_pdf import printer_dpi
from services.datamatrix_renderer import (
    DataMatrixEncodeError,
    datamatrix_matrix_to_zpl_gfa,
    encode_datamatrix,
    render_datamatrix_image,
)

logger = logging.getLogger(__name__)

# Ограничения загрузки: защищают сервис от случайно огромного файла.
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_CODES = 20000
# Предел полезной нагрузки ECC200 (байт). Более длинная строка не кодируется.
MAX_CODE_BYTES = 1558

# Геометрия этикетки.
MIN_LABEL_MM = 5.0
MAX_LABEL_MM = 400.0
MIN_MODULE_DOTS = 1
MAX_MODULE_DOTS = 20
MAX_OFFSET_MM = 200.0
# Тихая зона DataMatrix в модулях — как в PDF/превью проекта.
QUIET_ZONE_MODULES = 2

# Значения, которые считаем заголовком таблицы, а не кодом.
_HEADER_VALUES = {
    'code', 'codes', 'datamatrix', 'data matrix', 'data-matrix', 'dm',
    'marking code', 'serial', 'serial number', 'value',
    'код', 'коды', 'код маркировки', 'ким', 'киз', 'значение', 'серийный номер',
}


class CodesFileError(ValueError):
    """Файл с кодами не удалось разобрать."""


class LabelLayoutError(ValueError):
    """Некорректная раскладка этикетки или символ не помещается."""


@dataclass
class ParsedCodes:
    """Результат разбора файла с кодами."""

    codes: List[str]
    filename: str = ''
    encoding: str = 'utf-8'
    skipped_empty: int = 0
    invalid: List[str] = field(default_factory=list)
    duplicates: int = 0
    header_skipped: bool = False


@dataclass(frozen=True)
class LabelLayout:
    """Раскладка этикетки для печати из файла.

    Размеры — в миллиметрах, размер модуля — в точках принтера, смещение
    символа — в миллиметрах от центра этикетки.
    """

    width_mm: float = 58.0
    height_mm: float = 40.0
    module_dots: int = 6
    offset_x_mm: float = 0.0
    offset_y_mm: float = 0.0
    dpi: int = 203


@dataclass(frozen=True)
class LabelGeometry:
    """Рассчитанное положение символа на этикетке (в точках принтера)."""

    label_width_dots: int
    label_height_dots: int
    symbol_width_dots: int
    symbol_height_dots: int
    x_dots: int
    y_dots: int
    offset_x_dots: int
    offset_y_dots: int
    offset_x_mm: float
    offset_y_mm: float
    module_dots: int
    quiet_zone: int
    matrix_cols: int
    matrix_rows: int


# ── Разбор файла ────────────────────────────────────────────────────────────

def decode_codes_text(raw: bytes) -> Tuple[str, str]:
    """Декодировать содержимое файла, вернуть (текст, кодировка).

    UTF-16 с BOM — формат «Юникод» из Блокнота Windows. Основной вариант —
    UTF-8 (возможно, с BOM), затем CP1251: выгрузки из 1С/Windows часто
    приходят в нём. Latin-1 — последний резерв, чтобы не потерять байты
    (DataMatrix GS1 обычно состоит из ASCII и GS).
    """
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        try:
            return raw.decode('utf-16'), 'utf-16'
        except UnicodeDecodeError:
            pass
    for encoding in ('utf-8-sig', 'cp1251', 'latin-1'):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    # latin-1 не бросает UnicodeDecodeError, эта ветка почти недостижима.
    return raw.decode('utf-8', errors='replace'), 'utf-8'


def _is_header(value: str) -> bool:
    normalized = ' '.join(value.strip().lower().replace('_', ' ').split())
    return normalized in _HEADER_VALUES


def _split_lines(text: str) -> List[str]:
    """Разбить текст только по CR/LF, сохранив прочие управляющие символы."""
    return text.replace('\r\n', '\n').replace('\r', '\n').split('\n')


def _extract_values(text: str, filename: str) -> Tuple[List[str], int]:
    """Достать из файла значения кодов и посчитать пустые строки.

    TXT — одна строка = один код. CSV/TSV — первая непустая ячейка строки
    (разделитель определяется по файлу).
    """
    is_csv = filename.lower().endswith(('.csv', '.tsv'))
    if not is_csv:
        values: List[str] = []
        empty = 0
        for line in _split_lines(text):
            value = line.strip().lstrip('\ufeff').strip()
            if value:
                values.append(value)
            else:
                empty += 1
        return values, empty

    sample = text[:8192]
    delimiter = max((',', ';', '\t'), key=lambda d: sample.count(d))
    if sample.count(delimiter) == 0:
        delimiter = ','

    values = []
    empty = 0
    for row in csv.reader(io.StringIO(text), delimiter=delimiter):
        value = next((cell.strip() for cell in row if cell.strip()), '')
        value = value.lstrip('\ufeff').strip()
        if value:
            values.append(value)
        else:
            empty += 1
    return values, empty


def parse_codes_file(raw: bytes, filename: str = '') -> ParsedCodes:
    """Разобрать файл с кодами DataMatrix.

    Пустые строки пропускаются, первая строка-заголовок (``code``, ``Код``,
    ``DataMatrix`` и т.п.) отбрасывается. Слишком длинные строки попадают в
    ``invalid`` и не печатаются. Если кодов не осталось — :class:`CodesFileError`.
    """
    if not raw:
        raise CodesFileError('Файл пустой — загрузите файл с кодами DataMatrix.')
    if len(raw) > MAX_FILE_BYTES:
        raise CodesFileError(
            f'Файл слишком большой ({len(raw) / 1024 / 1024:.1f} МБ). '
            f'Максимум — {MAX_FILE_BYTES // 1024 // 1024} МБ.'
        )
    if (filename.lower().endswith(('.xlsx', '.xls', '.xlsm', '.xlsb'))
            or raw.startswith((b'PK\x03\x04', b'\xd0\xcf\x11\xe0'))):
        raise CodesFileError(
            'Excel-файлы не поддерживаются. Сохраните лист как CSV (UTF-8) '
            'или TXT — по одному коду в строке — и загрузите его.'
        )
    if raw.startswith((b'\x89PNG\r\n\x1a\n', b'%PDF', b'GIF8', b'\xff\xd8\xff')):
        raise CodesFileError(
            'Файл похож на двоичный. Загрузите текстовый TXT или CSV с кодами.'
        )

    text, encoding = decode_codes_text(raw)
    values, skipped_empty = _extract_values(text, filename)

    header_skipped = False
    if values and _is_header(values[0]):
        values = values[1:]
        header_skipped = True

    if len(values) > MAX_CODES:
        raise CodesFileError(
            f'В файле {len(values)} кодов — больше допустимых {MAX_CODES}. '
            f'Разделите файл на части.'
        )

    codes: List[str] = []
    invalid: List[str] = []
    seen = set()
    duplicates = 0

    for value in values:
        if len(value.encode('utf-8')) > MAX_CODE_BYTES:
            invalid.append(value[:60])
            continue
        if '\x00' in value:
            invalid.append(value[:60].replace('\x00', '\\0'))
            continue
        if value in seen:
            duplicates += 1
        else:
            seen.add(value)
        codes.append(value)

    if not codes:
        hint = ' Строки-заголовки и пустые строки не считаются кодами.'
        raise CodesFileError('В файле не найдено ни одного кода DataMatrix.' + hint)

    return ParsedCodes(
        codes=codes,
        filename=filename,
        encoding=encoding,
        skipped_empty=skipped_empty,
        invalid=invalid,
        duplicates=duplicates,
        header_skipped=header_skipped,
    )


def find_unencodable_code(
    codes: List[str],
    layout: Optional[LabelLayout] = None,
) -> Optional[Tuple[int, str]]:
    """Найти первый код, который не кодируется или не помещается на этикетку.

    Возвращает ``(индекс, сообщение)`` или ``None``. Проверка полная (каждый
    код реально кодируется, а при заданной раскладке — ещё и проверяется, что
    символ помещается), поэтому запускать её нужно в отдельном потоке: для
    тысяч кодов она занимает заметное время. Благодаря ей задание не начинает
    печать, если хотя бы один стикер получился бы пустым.
    """
    for index, code in enumerate(codes):
        try:
            matrix = encode_datamatrix(code)
            if layout is not None:
                # Разные коды дают матрицы разного размера: проверяем, что
                # каждая помещается на этикетку, а не только первая.
                _geometry_from_matrix(matrix, layout)
        except DataMatrixEncodeError as e:
            return index, str(e)
        except LabelLayoutError as e:
            return index, str(e)
        except Exception as e:  # noqa: BLE001 - неожиданный сбой рендерера
            return index, f'ошибка кодирования: {e}'
    return None


# ── Раскладка и ZPL ─────────────────────────────────────────────────────────

def validate_layout(layout: LabelLayout) -> LabelLayout:
    """Проверить параметры раскладки и вернуть нормализованную копию."""
    try:
        width = float(layout.width_mm)
        height = float(layout.height_mm)
        offset_x = float(layout.offset_x_mm)
        offset_y = float(layout.offset_y_mm)
        module = int(layout.module_dots)
        dpi = int(layout.dpi)
    except (TypeError, ValueError) as e:
        raise LabelLayoutError(f'Некорректные параметры этикетки: {e}') from e

    if not (MIN_LABEL_MM <= width <= MAX_LABEL_MM):
        raise LabelLayoutError(
            f'Ширина этикетки должна быть от {MIN_LABEL_MM:g} до '
            f'{MAX_LABEL_MM:g} мм.'
        )
    if not (MIN_LABEL_MM <= height <= MAX_LABEL_MM):
        raise LabelLayoutError(
            f'Высота этикетки должна быть от {MIN_LABEL_MM:g} до '
            f'{MAX_LABEL_MM:g} мм.'
        )
    if not (MIN_MODULE_DOTS <= module <= MAX_MODULE_DOTS):
        raise LabelLayoutError(
            f'Размер модуля должен быть от {MIN_MODULE_DOTS} до '
            f'{MAX_MODULE_DOTS} точек.'
        )
    if abs(offset_x) > MAX_OFFSET_MM or abs(offset_y) > MAX_OFFSET_MM:
        raise LabelLayoutError(
            f'Смещение символа не должно превышать ±{MAX_OFFSET_MM:g} мм.'
        )
    if not (50 <= dpi <= 1200):
        raise LabelLayoutError('Разрешение принтера должно быть от 50 до 1200 dpi.')

    return LabelLayout(
        width_mm=width,
        height_mm=height,
        module_dots=module,
        offset_x_mm=offset_x,
        offset_y_mm=offset_y,
        dpi=dpi,
    )


def layout_dpi(printer_type: str) -> int:
    """Разрешение принтера по его типу (203 dpi по умолчанию)."""
    return printer_dpi(printer_type)


def _label_size_dots(layout: LabelLayout) -> Tuple[int, int]:
    width = max(1, int(round(layout.width_mm * layout.dpi / 25.4)))
    height = max(1, int(round(layout.height_mm * layout.dpi / 25.4)))
    return width, height


def _geometry_from_matrix(matrix: List[List[int]], layout: LabelLayout) -> LabelGeometry:
    """Рассчитать положение символа: по центру + смещение, в пределах этикетки."""
    label_w, label_h = _label_size_dots(layout)
    rows, cols = len(matrix), len(matrix[0])
    module = layout.module_dots
    quiet = QUIET_ZONE_MODULES

    symbol_w = (cols + 2 * quiet) * module
    symbol_h = (rows + 2 * quiet) * module
    if symbol_w > label_w or symbol_h > label_h:
        raise LabelLayoutError(
            f'DataMatrix {symbol_w}×{symbol_h} точек не помещается на этикетку '
            f'{label_w}×{label_h} точек. Уменьшите размер модуля или увеличьте '
            f'размер этикетки.'
        )

    base_x = (label_w - symbol_w) // 2
    base_y = (label_h - symbol_h) // 2
    max_x = min(base_x, label_w - symbol_w - base_x)
    max_y = min(base_y, label_h - symbol_h - base_y)

    requested_x = int(round(layout.offset_x_mm * layout.dpi / 25.4))
    requested_y = int(round(layout.offset_y_mm * layout.dpi / 25.4))
    offset_x = max(-max_x, min(max_x, requested_x))
    offset_y = max(-max_y, min(max_y, requested_y))

    return LabelGeometry(
        label_width_dots=label_w,
        label_height_dots=label_h,
        symbol_width_dots=symbol_w,
        symbol_height_dots=symbol_h,
        x_dots=base_x + offset_x,
        y_dots=base_y + offset_y,
        offset_x_dots=offset_x,
        offset_y_dots=offset_y,
        offset_x_mm=offset_x * 25.4 / layout.dpi,
        offset_y_mm=offset_y * 25.4 / layout.dpi,
        module_dots=module,
        quiet_zone=quiet,
        matrix_cols=cols,
        matrix_rows=rows,
    )


def build_label_zpl(code: str, layout: LabelLayout) -> Tuple[str, LabelGeometry]:
    """Собрать ZPL одной этикетки: белый стикер + растровый DataMatrix.

    Символ кодируется один раз (ECC200), затем из матрицы строится ``^GFA``.
    В ZPL нет ``^BX`` — принтер ничего не кодирует, поэтому пустой стикер
    невозможен. Возвращает (ZPL, геометрию).
    """
    if not code:
        raise CodesFileError('Пустой код DataMatrix — этикетка не создана.')

    layout = validate_layout(layout)
    matrix = encode_datamatrix(code)  # DataMatrixEncodeError пробрасываем
    geometry = _geometry_from_matrix(matrix, layout)

    gfa, _width, _height = datamatrix_matrix_to_zpl_gfa(
        matrix,
        origin_x=geometry.x_dots,
        origin_y=geometry.y_dots,
        module_dots=geometry.module_dots,
        quiet_zone=geometry.quiet_zone,
    )
    zpl = (
        f'^XA\r\n'
        f'^PW{geometry.label_width_dots}\r\n'
        f'^LL{geometry.label_height_dots}\r\n'
        f'^LH0,0\r\n'
        f'{gfa}\r\n'
        f'^XZ'
    )
    return zpl, geometry


def render_label_preview_png(code: str, layout: LabelLayout) -> Tuple[bytes, LabelGeometry]:
    """Отрисовать превью этикетки (PNG) и вернуть его вместе с геометрией.

    Превью рисуется локально и совпадает с печатью: те же размеры этикетки,
    модуля и координаты. Никакие внешние сервисы (Labelary/zplr) не нужны.
    """
    if not code:
        raise CodesFileError('Пустой код DataMatrix — превью не построено.')

    layout = validate_layout(layout)
    matrix = encode_datamatrix(code)
    geometry = _geometry_from_matrix(matrix, layout)

    canvas = Image.new(
        'RGB',
        (geometry.label_width_dots, geometry.label_height_dots),
        (255, 255, 255),
    )
    symbol = render_datamatrix_image(
        code,
        module_px=geometry.module_dots,
        quiet_zone=geometry.quiet_zone,
    )
    canvas.paste(symbol, (geometry.x_dots, geometry.y_dots))

    buf = io.BytesIO()
    canvas.save(buf, format='PNG')
    return buf.getvalue(), geometry
