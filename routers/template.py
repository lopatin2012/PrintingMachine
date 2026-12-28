# routers/code_template.py

import json
import logging
import asyncio
from uuid import UUID
from typing import Optional

from fastapi import APIRouter, Form, Request, Depends, HTTPException, status, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc

from database import get_db
from crud.code_template import CodeTemplateCRUD
from crud.product import ProductCRUD
from crud.printer import PrinterCRUD
from schemas import CodeTemplateCreate, CodeTemplateUpdate, normalize_label_type
from models import User, CodeTemplate, Product, Printer

from templates_config import templates
from security import get_current_user, get_current_admin

from services.zpl_renderer import (
    ZPLRenderError,
    render_zpl_preview,
)
from services.preview_renderer import render_preview_png
from services.datamatrix_renderer import datamatrix_fields_layout

from helpers.responses import ajax_or_redirect
from helpers.printers import (
    PLACEHOLDER_INFO,
    compute_placeholder_values,
    substitute_placeholders,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=['templates'])
template_crud = CodeTemplateCRUD()
product_crud = ProductCRUD()
printer_crud = PrinterCRUD()


def build_dm_layout_header(
    zpl_code: str,
    sample_data: str = '',
    *,
    disable_positioning: bool = False,
):
    """JSON для заголовка X-DM-Layout (раскладка DataMatrix) или None.

    None возвращается, когда позиционирование DataMatrix выключено в
    настройках шаблона: фронтенд тогда не рисует рамки и координаты.
    """
    if disable_positioning:
        return None
    layout = datamatrix_fields_layout(zpl_code, sample_data=sample_data)
    return json.dumps(layout, ensure_ascii=True, separators=(',', ':'))


def _sample_datamatrix_code(gtin: str = '') -> str:
    """Демонстрационный GS1-код DataMatrix для предпросмотра этикетки.

    Строится по реальному GTIN продукта (если передан), чтобы предпросмотр
    выглядел как настоящая этикетка. Серийная часть — фиктивная.
    """
    clean = ''.join(ch for ch in (gtin or '') if ch.isdigit())
    gtin14 = (clean or '04601751029232')[:14].ljust(14, '0')
    # 01 — GTIN, 21 — серийный номер, GS + 93 — демо-хвост.
    return f'01{gtin14}21PREVIEW00001\x1d93DEMO'


async def _resolve_preview_dates(
    db: AsyncSession,
    *,
    marking_date: str,
    expiration_date: str,
    product_id: str,
    date_expiration: str,
):
    """Даты маркировки и срока годности для предпросмотра (marking_dt, expiration_dt).

    Приоритет срока годности: явный `expiration_date` (YYMMDD) → срок годности
    продукта из БД (`product_id` → `product.date_expiration`) → `date_expiration`
    (в днях) → +7 дней (значение по умолчанию для предпросмотра). Общая логика
    для рендера превью и подсказки по плейсхолдерам.
    """
    from datetime import datetime, timedelta

    md = marking_date.strip()[:6]
    try:
        marking_dt = (
            datetime.strptime(md, '%d%m%y').date()
            if len(md) == 6
            else datetime.today().date()
        )
    except ValueError:
        marking_dt = datetime.today().date()

    ed = (expiration_date or '').strip()[:6]
    expiration_dt = None
    if len(ed) == 6:
        try:
            expiration_dt = datetime.strptime(ed, '%d%m%y').date()
        except ValueError:
            expiration_dt = None

    if expiration_dt is None:
        exp_days = 0
        pid = (product_id or '').strip()
        if pid:
            try:
                product = await product_crud.get(db, UUID(pid))
            except ValueError:
                product = None
            if product is not None:
                exp_days = product.date_expiration
        if exp_days <= 0:
            try:
                exp_days = int((date_expiration or '').strip() or 0)
            except ValueError:
                exp_days = 0
        expiration_dt = marking_dt + timedelta(days=exp_days if exp_days > 0 else 7)

    return marking_dt, expiration_dt


@router.get('/templates', response_class=HTMLResponse)
async def template_page(
        request: Request,
        product_filter: Optional[UUID] = Query(None),
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_admin)
):
    """Страница шаблонов печати"""
    # Получаем все шаблоны с продуктами и принтерами
    result = await db.execute(
        select(CodeTemplate)
        .join(Product, CodeTemplate.product_id == Product.id)
        .join(Printer, CodeTemplate.printer_id == Printer.id)
        .order_by(desc(CodeTemplate.created_at))
    )
    templates_list = result.scalars().all()

    # Получаем все продукты для фильтра и выпадающего списка
    products_result = await db.execute(select(Product).order_by(Product.name))
    products = products_result.scalars().all()

    # Получаем все принтеры для фильтра и выпадающего списка
    printers_result = await db.execute(select(Printer).order_by(Printer.name))
    printers = printers_result.scalars().all()

    # Параметры уведомлений
    success = request.query_params.get('success')
    error = request.query_params.get('error')

    return templates.TemplateResponse(
        'templates.html',
        {
            'request': request,
            'templates': templates_list,
            'products': products,
            'printers': printers,
            'prefill_product_id': str(product_filter) if product_filter else None,
            'user': current_user,
            'success': success,
            'error': error
        }
    )


@router.post('/templates')
async def template_create(
        request: Request,
        name: str = Form(...),
        product_id: UUID = Form(...),
        printer_id: UUID = Form(...),
        print_code: str = Form(...),
        is_active: bool = Form(True),
        uip_include_batch: bool = Form(False),
        is_print_gtin_unit: bool = Form(False),
        label_type: str = Form('group'),
        disable_dm_positioning: bool = Form(False),
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_admin),
        endpoint: str='/templates'
):
    """Добавить шаблон печати"""

    # Определяем тип запроса: AJAX или обычная форма.
    is_ajax = (
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or
            request.headers.get('Accept', '').startswith('application/json')
    )

    name = name.strip()
    print_code = print_code.strip()

    # Валидация наименования.
    if len(name) < 2:
        return ajax_or_redirect(
            endpoint, is_ajax, False, 'Наименование шаблона должно содержать минимум 2 символа'
        )
    if len(name) > 200:
        return ajax_or_redirect(
            endpoint, is_ajax, False, 'Наименование шаблона не должно превышать 200 символов'
        )

    # Валидация кода
    if len(print_code) < 5:
        return ajax_or_redirect(
            endpoint, is_ajax, False, 'Код шаблона должен содержать минимум 5 символов'
        )

    # Назначение шаблона: unit — потребительская упаковка, group — групповая/набор.
    try:
        label_type = normalize_label_type(label_type)
    except ValueError as error:
        return ajax_or_redirect(endpoint, is_ajax, False, str(error))

    # Проверка существования продукта
    product = await product_crud.get(db, product_id)
    if not product:
        return ajax_or_redirect(
            endpoint,
            is_ajax,
            False,
            'Выбранный продукт не найден',
            error_code=status.HTTP_404_NOT_FOUND
        )

    # Проверка существования принтера
    printer = await printer_crud.get(db, printer_id)
    if not printer:
        return ajax_or_redirect(
            endpoint,
            is_ajax,
            False,
            'Выбранный принтер не найден',
            error_code=status.HTTP_404_NOT_FOUND
        )

    # Создание шаблона
    template_data = CodeTemplateCreate(
        name=name,
        product_id=product_id,
        printer_id=printer_id,
        print_code=print_code,
        is_active=is_active,
        uip_include_batch=uip_include_batch,
        is_print_gtin_unit=is_print_gtin_unit,
        label_type=label_type,
        disable_dm_positioning=disable_dm_positioning,
    )
    template = await template_crud.create(db, template_data)

    logger.info(
        f'Шаблон "{name}" создан пользователем {current_user.login} '
        f'для продукта "{product.name}" на принтере "{printer.name}"'
    )

    if is_ajax:
        template_data = {
            'id': str(template.id),
            'name': template.name,
            'product_id': str(template.product_id),
            'product_gtin': str(product.gtin),
            'product_gtin_unit': product.gtin_unit or '',
            'product_article': product.article or '',
            'printer_id': str(template.printer_id),
            'product_name': product.name,
            'printer_name': printer.name,
            'is_active': template.is_active,
            'uip_include_batch': bool(template.uip_include_batch),
            'is_print_gtin_unit': bool(template.is_print_gtin_unit),
            'label_type': template.label_type,
            'disable_dm_positioning': bool(template.disable_dm_positioning),
            'print_code': template.print_code,
            'created_at': template.created_at.isoformat() if hasattr(template, 'created_at') else None,
        }

        return ajax_or_redirect(
            endpoint,
            is_ajax,
            True,
            'Шаблон успешно добавлен',
            template_data=template_data,
            wrap_key='template'
        )
    return ajax_or_redirect(endpoint, is_ajax, True, 'Шаблон успешно добавлен')

@router.post('/templates/{template_id}')
async def template_update(
        template_id: UUID,
        request: Request,
        name: str = Form(...),
        product_id: UUID = Form(...),
        printer_id: UUID = Form(...),
        print_code: str = Form(...),
        uip_include_batch: bool = Form(False),
        is_print_gtin_unit: bool = Form(False),
        label_type: str = Form('group'),
        disable_dm_positioning: bool = Form(False),
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_admin),
        endpoint: str = '/templates'
):
    """Редактировать шаблон печати (поддержка AJAX + обычная форма)"""

    # Определяем тип запроса: AJAX или обычная форма
    is_ajax = (
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or
            request.headers.get('Accept', '').startswith('application/json')
    )

    # Проверка существования шаблона
    template = await template_crud.get(db, template_id)
    if not template:
        return ajax_or_redirect(
            endpoint,
            is_ajax,
            False,
            'Шаблон не найден',
            error_code=status.HTTP_404_NOT_FOUND
        )

    name = name.strip()
    print_code = print_code.strip()

    # Валидация наименования
    if len(name) < 2:
        return ajax_or_redirect(
            endpoint,
            is_ajax,
            False,
            'Наименование шаблона должно содержать минимум 2 символа',
            error_code=status.HTTP_404_NOT_FOUND
        )
    if len(name) > 200:
        return ajax_or_redirect(
            endpoint,
            is_ajax,
            False,
            'Наименование шаблона не должно превышать 200 символов'
        )

    # Валидация кода
    if len(print_code) < 5:
        return ajax_or_redirect(
            endpoint,
            is_ajax,
            False,
            'Код шаблона должен содержать минимум 5 символов'
        )

    # Назначение шаблона: unit — потребительская упаковка, group — групповая/набор.
    try:
        label_type = normalize_label_type(label_type)
    except ValueError as error:
        return ajax_or_redirect(endpoint, is_ajax, False, str(error))

    # Проверка существования продукта
    product = await product_crud.get(db, product_id)
    if not product:
        return ajax_or_redirect(
            endpoint,
            is_ajax,
            False,
            'Выбранный продукт не найден',
            error_code=status.HTTP_404_NOT_FOUND
        )

    # Проверка существования принтера
    printer = await printer_crud.get(db, printer_id)
    if not printer:
        return ajax_or_redirect(
            endpoint,
            is_ajax,
            False,
            'Выбранный принтер не найден',
            error_code=status.HTTP_404_NOT_FOUND
        )

    # Обновление шаблона
    template_data = CodeTemplateUpdate(
        name=name,
        product_id=product_id,
        printer_id=printer_id,
        print_code=print_code,
        uip_include_batch=uip_include_batch,
        is_print_gtin_unit=is_print_gtin_unit,
        label_type=label_type,
        disable_dm_positioning=disable_dm_positioning,
    )
    updated = await template_crud.update(db, template_id, template_data)

    logger.info(f'Шаблон "{template.name}" обновлён пользователем {current_user.login}')

    if is_ajax:
        data = {
            'template': {
                'id': str(updated.id),
                'name': updated.name,
                'product_id': str(updated.product_id),
                'printer_id': str(updated.printer_id),
                'is_active': updated.is_active,
                'uip_include_batch': bool(updated.uip_include_batch),
                'is_print_gtin_unit': bool(updated.is_print_gtin_unit),
                'label_type': updated.label_type,
                'disable_dm_positioning': bool(updated.disable_dm_positioning),
                'updated_at': updated.updated_at.isoformat() if hasattr(updated, 'updated_at') else None,
            }
        }

        return ajax_or_redirect(
            endpoint,
            is_ajax,
            True,
            'Шаблон успешно обновлён',
            template_data=data,
            wrap_key='template'
        )
    return ajax_or_redirect(endpoint, is_ajax, True, 'Шаблон успешно обновлён')


@router.post('/templates/{template_id}/activate')
async def template_activate(
        template_id: UUID,
        request: Request,
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_admin)
):
    """Активировать шаблон"""
    template = await template_crud.get(db, template_id)
    if not template:
        return RedirectResponse(
            url='/templates?error=Шаблон не найден',
            status_code=status.HTTP_303_SEE_OTHER
        )

    # Деактивируем другие шаблоны для этой же пары продукт+принтер.
    other_templates = (await db.execute(
        select(CodeTemplate).where(
            CodeTemplate.product_id == template.product_id,
            CodeTemplate.printer_id == template.printer_id,
            CodeTemplate.id != template_id,
            CodeTemplate.is_active == True
        )
    )).scalars().all()

    for t in other_templates:
        t.is_active = False
        db.add(t)

    # Активируем текущий шаблон
    template_data = CodeTemplateUpdate(is_active=True)
    updated = await template_crud.update(db, template_id, template_data)

    logger.info(f'Шаблон "{template.name}" активирован пользователем {current_user.login}')

    return RedirectResponse(
        url='/templates?success=Шаблон активирован',
        status_code=status.HTTP_303_SEE_OTHER
    )


@router.post('/templates/{template_id}/deactivate')
async def template_deactivate(
        template_id: UUID,
        request: Request,
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_admin)
):
    """Деактивировать шаблон"""
    template = await template_crud.get(db, template_id)
    if not template:
        return RedirectResponse(
            url='/templates?error=Шаблон не найден',
            status_code=status.HTTP_303_SEE_OTHER
        )

    template_data = CodeTemplateUpdate(is_active=False)
    updated = await template_crud.update(db, template_id, template_data)

    logger.info(f'Шаблон "{template.name}" деактивирован пользователем {current_user.login}')

    return RedirectResponse(
        url='/templates?success=Шаблон деактивирован',
        status_code=status.HTTP_303_SEE_OTHER
    )


@router.post('/templates/{template_id}/delete')
async def template_delete(
        template_id: UUID,
        request: Request,
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_admin)
):
    """Удалить шаблон"""
    template = await template_crud.get(db, template_id)
    if not template:
        return RedirectResponse(
            url='/templates?error=Шаблон не найден',
            status_code=status.HTTP_303_SEE_OTHER
        )

    success = await template_crud.delete(db, template_id)

    if success:
        logger.info(f'Шаблон "{template.name}" (id={template_id}) удалён пользователем {current_user.login}')
        return RedirectResponse(
            url='/templates?success=Шаблон успешно удалён',
            status_code=status.HTTP_303_SEE_OTHER
        )
    else:
        return RedirectResponse(
            url='/templates?error=Ошибка при удалении шаблона',
            status_code=status.HTTP_303_SEE_OTHER
        )


@router.post('/templates/preview')
async def template_preview(
        request: Request,
        code: str = Form(...),
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_user)
):
    """Предпросмотр этикетки: Labelary -> локальный zplr/PIL."""
    if not code.strip():
        raise HTTPException(status_code=400, detail='ZPL-код пуст')

    preview_code = code.strip()
    if not preview_code.endswith('^XZ'):
        preview_code += '\n^XZ'

    try:
        png_bytes, engine = await asyncio.to_thread(render_preview_png, preview_code)
        return Response(
            content=png_bytes,
            media_type='image/png',
            headers={'X-Render-Engine': engine},
        )
    except Exception as e:
        logger.error(f'Ошибка рендеринга предпросмотра: {e}')
        raise HTTPException(
            status_code=500,
            detail=f'Ошибка генерации предпросмотра: {str(e)}'
        )

@router.get('/templates/new', response_class=HTMLResponse)
async def template_new_page(
        request: Request,
        product_id: Optional[UUID] = Query(None),
        printer_id: Optional[UUID] = Query(None),
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_user)
):
    """Страница создания нового шаблона с предзаполнением"""
    # Получаем все продукты и принтеры для выпадающих списков
    products = (await db.execute(select(Product).order_by(Product.name))).scalars().all()
    printers = (await db.execute(select(Printer).order_by(Printer.name))).scalars().all()

    return templates.TemplateResponse(
        'templates.html',
        {
            'request': request,
            'templates': [],  # Пустой список для новой страницы
            'products': products,
            'printers': printers,
            'user': current_user,
            'prefill_product_id': str(product_id) if product_id else None,
            'prefill_printer_id': str(printer_id) if printer_id else None,
            'is_new_template': True
        }
    )

@router.get('/templates/by-product/{product_id}', response_class=HTMLResponse)
async def templates_by_product(
        product_id: UUID,
        request: Request,
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_user)
):
    """Получить шаблоны для конкретного продукта"""
    # Получаем шаблоны продукта
    templates_list = (await db.execute(
        select(CodeTemplate)
        .join(Product, CodeTemplate.product_id == Product.id)
        .join(Printer, CodeTemplate.printer_id == Printer.id)
        .where(CodeTemplate.product_id == product_id)
        .order_by(CodeTemplate.name)
    )).scalars().all()

    # Получаем все продукты и принтеры для фильтров
    products = (await db.execute(select(Product).order_by(Product.name))).scalars().all()
    printers = (await db.execute(select(Printer).order_by(Printer.name))).scalars().all()

    # Получаем сам продукт для заголовка
    product = await product_crud.get(db, product_id)

    return templates.TemplateResponse(
        'templates.html',
        {
            'request': request,
            'templates': templates_list,
            'products': products,
            'printers': printers,
            'user': current_user,
            'product_filter': str(product_id),
            'page_title': f'Шаблоны для продукта: {product.name}' if product else 'Шаблоны продукта'
        }
    )


@router.get('/api/templates/product/{product_id}')
async def get_templates_by_product(
        product_id: UUID,
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_user)
):
    """Получить список шаблонов для продукта (для модального окна)"""
    # Получаем шаблоны с принтерами
    result = await db.execute(
        select(CodeTemplate)
        .join(Printer, CodeTemplate.printer_id == Printer.id)
        .where(CodeTemplate.product_id == product_id)
        .order_by(CodeTemplate.name)
    )
    result_templates = result.scalars().all()

    # Формируем ответ для фронтенда
    templates_data = [
        {
            "id": str(t.id),
            "name": t.name,
            "is_active": t.is_active,
            "uip_include_batch": bool(t.uip_include_batch),
            "is_print_gtin_unit": bool(t.is_print_gtin_unit),
            "printer_name": t.printer.name if t.printer else "Неизвестный принтер",
            "created_at": t.created_at.isoformat()
        }
        for t in result_templates
    ]

    return {
        "success": True,
        "product_id": str(product_id),
        "templates": templates_data,
        "count": len(templates_data)
    }


@router.post('/templates/preview/render')
async def render_template_preview(
        request: Request,
        zpl_code: str = Form(...),
        batch_number: str = Form('01'),
        marking_date: str = Form('260305'),   # формат YYMMDD
        expiration_date: str = Form(''),      # формат YYMMDD, если пусто — вычисляется
        product_id: str = Form(''),           # id продукта: срок годности берётся из БД
        date_expiration: str = Form(''),      # срок годности в днях (запасной вариант)
        first_box: int = Form(1),
        current_box: int = Form(1),
        gtin: str = Form(''),
        gtin_unit: str = Form(''),
        article: str = Form(''),
        datamatrix: str = Form(''),
        uip_include_batch: bool = Form(False),
        disable_dm_positioning: bool = Form(False),
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_user)
):
    """
    Рендеринг предпросмотра шаблона с подстановкой значений.

    Формат дат: YYMMDD (например, 260305 = 05.03.2026).
    Срок годности (expiration_date) необязателен — если не передан,
    вычисляется из срока годности продукта в БД (product_id →
    product.date_expiration) как дата маркировки + N дней (как при
    реальной печати); если продукт не указан — из date_expiration (дней);
    иначе — +7 дней (для предпросмотра).
    """
    try:
        # ── Даты маркировки и срока годности (общая логика с подсказкой).
        marking_dt, expiration_dt = await _resolve_preview_dates(
            db,
            marking_date=marking_date,
            expiration_date=expiration_date,
            product_id=product_id,
            date_expiration=date_expiration,
        )

        # Для предпросмотра DataMatrix: если в шаблоне есть плейсхолдер
        # {datamatrix}, а реальный код не передан — подставляем демо-код,
        # чтобы увидеть, как его отрисует собственный рендерер.
        preview_datamatrix = (datamatrix or '').strip()
        if not preview_datamatrix and '{datamatrix}' in zpl_code:
            preview_datamatrix = _sample_datamatrix_code(gtin_unit or gtin)

        preview_code = substitute_placeholders(
            zpl_code,
            batch_number=batch_number,
            marking_date=marking_dt,
            expiration_date=expiration_dt,
            current_box=current_box,
            gtin=gtin,
            gtin_unit=gtin_unit,
            article=article,
            uip_include_batch=uip_include_batch,
            datamatrix=preview_datamatrix,
            mark_uip=True,
        )

        # Добавляем ^XZ если отсутствует (обязательная команда завершения этикетки ZPL)
        if not preview_code.strip().endswith('^XZ'):
            preview_code = preview_code.strip() + '\n^XZ'

        # Рендер ZPL → PNG: Labelary -> локальный zplr/PIL.
        try:
            png_bytes, engine = await asyncio.to_thread(
                render_preview_png, preview_code,
            )
            headers = {'X-Render-Engine': engine}

            # Раскладка DataMatrix для интерактивного перетаскивания в
            # редакторе шаблонов. Считается по ИСХОДНОМУ zpl_code (с
            # плейсхолдерами), чтобы фронтенд мог найти то же поле по индексу.
            # Если позиционирование DM выключено в настройках шаблона —
            # заголовок не отдаём: редактор не рисует рамки и координаты.
            try:
                layout_header = build_dm_layout_header(
                    zpl_code,
                    preview_datamatrix,
                    disable_positioning=disable_dm_positioning,
                )
                if layout_header is not None:
                    headers['X-DM-Layout'] = layout_header
            except Exception as layout_err:  # noqa: BLE001 - превью важнее
                logger.warning(
                    'Не удалось вычислить раскладку DataMatrix: %s', layout_err,
                )

            return Response(
                content=png_bytes,
                media_type='image/png',
                headers=headers,
            )
        except Exception as e:
            logger.error(f'Ошибка рендеринга предпросмотра: {e}')
            raise HTTPException(
                status_code=500,
                detail=f'Ошибка генерации предпросмотра: {str(e)}'
            )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f'Ошибка рендеринга предпросмотра: {e}')
        raise HTTPException(
            status_code=500,
            detail=f'Ошибка генерации предпросмотра: {str(e)}'
        )


@router.post('/templates/preview/placeholders')
async def template_preview_placeholders(
        request: Request,
        zpl_code: str = Form(...),
        batch_number: str = Form('01'),
        marking_date: str = Form('260305'),   # формат YYMMDD
        expiration_date: str = Form(''),      # формат YYMMDD, если пусто — вычисляется
        product_id: str = Form(''),           # id продукта: срок годности берётся из БД
        date_expiration: str = Form(''),      # срок годности в днях (запасной вариант)
        current_box: int = Form(1),
        gtin: str = Form(''),
        gtin_unit: str = Form(''),
        article: str = Form(''),
        datamatrix: str = Form(''),
        uip_include_batch: bool = Form(False),
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_user),
):
    """Список плейсхолдеров шаблона и подставляемых в них значений.

    Используется подсказкой в редакторе шаблонов: те же параметры, что и у
    предпросмотра, поэтому значения совпадают с реальной подстановкой.
    Каждый элемент содержит сам плейсхолдер, его описание, вычисленное
    значение и признак `used` — встречается ли плейсхолдер в текущем коде.
    """
    try:
        marking_dt, expiration_dt = await _resolve_preview_dates(
            db,
            marking_date=marking_date,
            expiration_date=expiration_date,
            product_id=product_id,
            date_expiration=date_expiration,
        )

        preview_datamatrix = (datamatrix or '').strip()
        if not preview_datamatrix and '{datamatrix}' in zpl_code:
            preview_datamatrix = _sample_datamatrix_code(gtin_unit or gtin)

        values = compute_placeholder_values(
            zpl_code,
            batch_number=batch_number,
            marking_date=marking_dt,
            expiration_date=expiration_dt,
            current_box=current_box,
            gtin=gtin,
            gtin_unit=gtin_unit,
            article=article,
            uip_include_batch=uip_include_batch,
            datamatrix=preview_datamatrix,
        )

        items = [
            {
                'placeholder': placeholder,
                'description': description,
                'value': values.get(placeholder, ''),
                'used': placeholder in zpl_code,
            }
            for placeholder, description in PLACEHOLDER_INFO
        ]

        return JSONResponse({
            'placeholders': items,
            'used_count': sum(1 for item in items if item['used']),
        })
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f'Ошибка получения плейсхолдеров: {e}')
        raise HTTPException(
            status_code=500,
            detail=f'Ошибка получения плейсхолдеров: {str(e)}'
        )


@router.post('/templates/preview/render_local')
async def render_template_preview_local(
        request: Request,
        zpl_code: str = Form(...),
        batch_number: str = Form('01'),
        marking_date: str = Form(''),
        first_box: int = Form(1),
        current_box: int = Form(1),
        current_user: dict = Depends(get_current_user),
):
    """
    Генерирует PNG-превью этикетки по ZPL-коду.
    Работает полностью оффлайн через zebrash/zebrafy.
    """
    try:
        params = {
            'batch_number': batch_number,
            'marking_date': marking_date,
            'first_box': first_box,
            'current_box': current_box,
            'total_boxes': first_box,  # можно расширить логику
            # Размеры этикетки можно брать из шаблона или передавать отдельно
            'width_mm': 101.6,
            'height_mm': 152.4,
            'dpmm': 8,
        }

        png_bytes = await render_zpl_preview(
            zpl_code=zpl_code,
            params=params,
            use_zebrash=True  # Можно сделать настраиваемым
        )

        return Response(
            content=png_bytes,
            media_type='image/png',
            headers={
                'Cache-Control': 'no-cache, no-store, must-revalidate',
                'X-Render-Engine': 'zebrash',  # Для отладки
            }
        )

    except ZPLRenderError as e:
        logger.error(f"Ошибка рендеринга превью: {e}")
        raise HTTPException(
            status_code=400,
            detail=f"Ошибка генерации превью: {str(e)}"
        )
    except Exception as e:
        logger.exception("Неожиданная ошибка при рендеринге превью")
        raise HTTPException(
            status_code=500,
            detail="Внутренняя ошибка сервера при генерации превью"
        )