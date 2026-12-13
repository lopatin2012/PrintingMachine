# routers/datamatrix_file.py
"""Печать DataMatrix из файла: страница, разбор файла, превью и запуск.

Коды DataMatrix приходят из загруженного файла (TXT/CSV), а не из шаблона
продукта. Печать идёт через общую очередь принтеров: для каждого кода
собирается ZPL-этикетка с растровым символом, поэтому принтер не кодирует
DataMatrix и пустые стикеры не появляются.
"""

import base64
import logging
from dataclasses import asdict
from datetime import date
from typing import List
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from crud.print_job import PrintJobCRUD
from database import get_db
from helpers.printer_drivers import printer_type_label
from helpers.printers import check_printer_status_async, printer_unavailable_message
from models import Line, Printer, User, Workshop, WorkshopUser
from schemas import PrintJobCreate
from security import get_current_user
from services.datamatrix_file import (
    MAX_CODE_BYTES,
    MAX_CODES,
    MAX_FILE_BYTES,
    CodesFileError,
    LabelLayout,
    LabelLayoutError,
    build_label_zpl,
    layout_dpi,
    parse_codes_file,
    render_label_preview_png,
    validate_layout,
)
from services.datamatrix_renderer import DataMatrixEncodeError
from services.print_queue import PrintTask
from templates_config import templates

logger = logging.getLogger(__name__)
router = APIRouter(tags=['datamatrix-file'])
print_job_crud = PrintJobCRUD()


# ── Доступ к принтерам (как на странице печати этикеток) ────────────────────

async def _accessible_printers(db: AsyncSession, user: User) -> List[Printer]:
    """Принтеры, доступные пользователю через привязки к цехам/линиям."""
    access = await db.execute(
        select(WorkshopUser).where(
            WorkshopUser.user_id == user.id,
            WorkshopUser.is_active == True
        )
    )
    bindings = access.scalars().all()
    if not bindings:
        return []

    workshop_ids = [binding.workshop_id for binding in bindings]
    line_ids = [binding.line_id for binding in bindings if binding.line_id]

    workshops = (await db.execute(
        select(Workshop).where(Workshop.id.in_(workshop_ids))
    )).scalars().all()
    has_all_workshops = any(w.name == 'Все цеха' for w in workshops)

    query = (
        select(Printer)
        .options(selectinload(Printer.line))
        .join(Line, Printer.line_id == Line.id)
    )
    if not has_all_workshops:
        if line_ids:
            query = query.where(Line.id.in_(line_ids))
        else:
            query = query.where(Line.workshop_id.in_(workshop_ids))

    query = query.order_by(Printer.name)
    return list((await db.execute(query)).scalars().all())


async def _require_printer(db: AsyncSession, user: User, printer_id: UUID) -> Printer:
    printers = await _accessible_printers(db, user)
    for printer in printers:
        if printer.id == printer_id:
            return printer
    raise HTTPException(status_code=403, detail='Принтер недоступен или не найден')


def _printer_payload(printer: Printer) -> dict:
    return {
        'id': str(printer.id),
        'name': printer.name,
        'printer_type': printer.printer_type,
        'type_label': printer_type_label(printer.printer_type),
        'line_name': printer.line.name if printer.line else '—',
        'ip_address': printer.ip_address,
        'port_address': printer.port_address,
        'dpi': layout_dpi(printer.printer_type),
    }


# ── Модели запросов ─────────────────────────────────────────────────────────

class LabelSettings(BaseModel):
    """Параметры этикетки; размеры в мм, модуль — в точках принтера."""

    width_mm: float = 58.0
    height_mm: float = 40.0
    module_dots: int = 6
    offset_x_mm: float = 0.0
    offset_y_mm: float = 0.0


class PreviewRequest(LabelSettings):
    printer_id: UUID
    code: str


class FilePrintRequest(LabelSettings):
    printer_id: UUID
    codes: List[str]
    file_name: str = ''
    test: bool = False


def _layout_for(printer: Printer, settings: LabelSettings) -> LabelLayout:
    """Собрать раскладку с разрешением конкретного принтера."""
    layout = LabelLayout(
        width_mm=settings.width_mm,
        height_mm=settings.height_mm,
        module_dots=settings.module_dots,
        offset_x_mm=settings.offset_x_mm,
        offset_y_mm=settings.offset_y_mm,
        dpi=layout_dpi(printer.printer_type),
    )
    return validate_layout(layout)


def _error(message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={'success': False, 'error': message},
    )


# ── Страница ────────────────────────────────────────────────────────────────

@router.get('/datamatrix-print', response_class=HTMLResponse)
async def datamatrix_print_page(
        request: Request,
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_user)
):
    """Страница печати DataMatrix из файла."""
    printers = await _accessible_printers(db, current_user)
    return templates.TemplateResponse(
        'datamatrix_file_print.html',
        {
            'request': request,
            'user': current_user,
            'has_access': bool(printers),
            'printers': [_printer_payload(printer) for printer in printers],
        }
    )


# ── Разбор файла ────────────────────────────────────────────────────────────

@router.post('/api/datamatrix/parse')
async def parse_datamatrix_file(
        file: UploadFile = File(...),
        current_user: User = Depends(get_current_user)
):
    """Разобрать загруженный файл и вернуть коды для превью/печати."""
    raw = await file.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        return _error(
            f'Файл слишком большой. Максимум — {MAX_FILE_BYTES // 1024 // 1024} МБ.'
        )

    try:
        parsed = parse_codes_file(raw, file.filename or '')
    except CodesFileError as e:
        logger.warning('Печать из файла (%s): файл не разобран: %s',
                       current_user.login, e)
        return _error(str(e))

    logger.info(
        'Печать из файла (%s): %s — %d кодов (пустых строк %d, пропущено %d)',
        current_user.login, parsed.filename or 'без имени', len(parsed.codes),
        parsed.skipped_empty, len(parsed.invalid),
    )
    return {
        'success': True,
        'filename': parsed.filename,
        'encoding': parsed.encoding,
        'count': len(parsed.codes),
        'codes': parsed.codes,
        'skipped_empty': parsed.skipped_empty,
        'invalid': parsed.invalid[:10],
        'invalid_count': len(parsed.invalid),
        'duplicates': parsed.duplicates,
        'header_skipped': parsed.header_skipped,
    }


# ── Превью ──────────────────────────────────────────────────────────────────

@router.post('/api/datamatrix/preview')
async def preview_datamatrix_label(
        payload: PreviewRequest,
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_user)
):
    """Отрисовать превью этикетки локально (тот же расчёт, что при печати)."""
    if len(payload.code.encode('utf-8')) > MAX_CODE_BYTES:
        return _error(
            f'Код слишком длинный для DataMatrix (максимум {MAX_CODE_BYTES} байт).'
        )

    printer = await _require_printer(db, current_user, payload.printer_id)
    try:
        layout = _layout_for(printer, payload)
        png, geometry = render_label_preview_png(payload.code, layout)
    except (CodesFileError, LabelLayoutError, DataMatrixEncodeError, ValueError) as e:
        return _error(str(e))

    return {
        'success': True,
        'image': 'data:image/png;base64,' + base64.b64encode(png).decode('ascii'),
        'geometry': asdict(geometry),
        'printer': _printer_payload(printer),
    }


# ── Запуск печати ───────────────────────────────────────────────────────────

@router.post('/api/datamatrix/print')
async def print_datamatrix_file(
        payload: FilePrintRequest,
        request: Request,
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_user)
):
    """Поставить в очередь печать переданных кодов (тест или остаток файла)."""
    codes = [code for code in payload.codes if code]
    if not codes:
        return _error('Нет кодов для печати.')
    if len(codes) > MAX_CODES:
        return _error(f'Слишком много кодов за раз (максимум {MAX_CODES}).')
    for index, code in enumerate(codes):
        if len(code.encode('utf-8')) > MAX_CODE_BYTES:
            return _error(
                f'Код №{index + 1} слишком длинный для DataMatrix '
                f'(максимум {MAX_CODE_BYTES} байт).'
            )

    printer = await _require_printer(db, current_user, payload.printer_id)
    try:
        layout = _layout_for(printer, payload)
        # Первая этикетка — и проверка кодирования, и образец ^LL для TSC.
        sample_zpl, _geometry = build_label_zpl(codes[0], layout)
    except (CodesFileError, LabelLayoutError, DataMatrixEncodeError, ValueError) as e:
        return _error(str(e))

    printer_status = await check_printer_status_async(
        printer.ip_address,
        printer.port_address,
        printer.printer_type,
        timeout=3.0,
    )
    if not printer_status.get('ok'):
        message = printer_unavailable_message(printer.name, printer_status)
        logger.warning('Печать из файла отменена (%s): %s', current_user.login, message)
        return _error(message, status_code=409)

    file_name = (payload.file_name or 'DataMatrix').strip() or 'DataMatrix'
    batch_number = (f'Тест: {file_name}' if payload.test else file_name)[:50]
    today = date.today()

    print_job_data = PrintJobCreate(
        user_id=current_user.id,
        product_id=None,
        printer_id=printer.id,
        template_id=None,
        batch_number=batch_number,
        source_file=file_name[:255],
        marking_date=today,
        expiration_date=today,
        first_box=1,
        last_box=len(codes),
        boxes_count=len(codes),
        status='pending',
    )
    print_job = await print_job_crud.create(db, print_job_data)

    print_task = PrintTask(
        job_id=print_job.id,
        zpl_code=sample_zpl,
        printer_ip=printer.ip_address,
        printer_port=printer.port_address,
        printer_type=printer.printer_type,
        buffer_limit=printer.buffer_limit,
        batch_size=printer.batch_size,
        marking_date=today,
        expiration_date=today,
        batch_number=batch_number,
        first_box=1,
        boxes_count=len(codes),
        max_retries=3,
        file_codes=codes,
        label_layout=layout,
    )

    printer_queue = getattr(request.app.state, 'printer_queue', None)
    if not printer_queue:
        job = await print_job_crud.get(db, print_job.id)
        if job:
            job.status = 'failed'
            job.error_message = 'Очередь печати не инициализирована'
            await db.commit()
        return _error('Очередь печати не инициализирована', status_code=503)

    await printer_queue.enqueue(print_task)
    logger.info(
        'Печать из файла запущена: пользователь=%s, принтер=%s, файл=%s, '
        'кодов=%d, тест=%s',
        current_user.login, printer.name, file_name, len(codes), payload.test,
    )

    return {
        'success': True,
        'job_id': str(print_job.id),
        'codes_count': len(codes),
        'test': payload.test,
        'printer_name': printer.name,
    }
