# routers/print_job.py

import asyncio
import logging
from datetime import date, timedelta
from typing import Optional
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from crud.code_template import CodeTemplateCRUD
from crud.print_job import PrintJobCRUD
from crud.printer import PrinterCRUD
from crud.product import ProductCRUD
from crud.workshop_user import WorkshopUserCRUD
from database import get_db
from helpers.printer_drivers import printer_type_label
from helpers.printers import (
    build_product_zpl,
    build_uip_codes,
    check_printer_status_async,
    get_template_field_requirements,
    get_template_product_requirements,
    printer_unavailable_message,
)
from models import CodeTemplate, Line, Printer, PrintJob, Product, User, Workshop, WorkshopUser
from schemas import PrintJobCreate, normalize_label_type
from security import get_current_user, get_current_user_optional
from services.codes_pdf import build_codes_pdf, printer_dpi
from services.codes_text import build_codes_text
from services.datamatrix_renderer import module_dots_from_zpl
from services.datamatrix_service import (
    DatamatrixServiceError,
    fetch_datamatrix_codes_by_uuid,
)
from services.issued_codes import store_codes_for_print, take_codes_for_print
from services.print_queue import PrintTask
from services.print_task_payload import serialize_task_payload
from services.uip_service import (
    UIPServiceError,
    build_uip,
    ensure_uip_active,
    get_uip_state,
)
from templates_config import templates

logger = logging.getLogger(__name__)
router = APIRouter(tags=['printing'])
print_job_crud = PrintJobCRUD()
workshop_user_crud = WorkshopUserCRUD()
product_crud = ProductCRUD()
printer_crud = PrinterCRUD()
template_crud = CodeTemplateCRUD()

# Максимум кодов в одной выгрузке (PDF/TXT).
# Реальные партии бывают по 10 000+ коробок, поэтому лимит не должен мешать
# печати: при его превышении выгрузка .txt падала с 422, а печать блокировалась
# (фронтенд не запускает печать без файла с кодами). TXT дешёвый по памяти,
# PDF строится постранично в памяти — для него лимит ниже.
MAX_CODES_TXT_DOWNLOAD = 100_000
MAX_CODES_PDF_DOWNLOAD = 5_000


def ensure_codes_amount(
    amount: int,
    *,
    limit: int,
    kind: str,
    hint: str = '',
) -> None:
    """Проверить, что запрошенное число кодов не превышает лимит выгрузки.

    Ошибка отдаётся по-русски и с кодом 400 (а не 422 от валидации FastAPI):
    фронтенд показывает её оператору как есть.
    """
    if amount <= limit:
        return
    message = f'За один раз можно выгрузить не более {limit} кодов в {kind} (запрошено {amount})'
    if hint:
        message = f'{message}. {hint}'
    raise HTTPException(status_code=400, detail=message)


def _template_field_flags(template: CodeTemplate) -> dict[str, bool]:
    """Флаги необходимости полей формы печати по плейсхолдерам шаблона."""
    requirements = get_template_field_requirements(
        template.print_code or '',
        uip_include_batch=bool(template.uip_include_batch),
    )
    product_requirements = get_template_product_requirements(template.print_code or '')
    return {
        'needs_batch': requirements['batch'],
        'needs_marking_date': requirements['marking_date'],
        'needs_box_number': requirements['box_number'],
        'needs_expiration': requirements['expiration'],
        'needs_external_uuid': product_requirements['external_uuid'],
        'needs_gtin_unit': product_requirements['gtin_unit'],
        'needs_article': product_requirements['article'],
    }


# Коды DataMatrix: одна выдача и на .txt, и на печать.
# Хранятся в БД (issued_print_codes, services/issued_codes.py), переживают
# рестарт сервиса; запись однократная по токену, старые чистятся через 15 дней.


# ─── ЭНДПОИНТЫ ───────────────────────────────────────────────────────────────


@router.get('/printing', response_class=HTMLResponse)
async def printing_page(
    request: Request, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """Страница печати этикеток"""
    workshop_access = await db.execute(
        select(WorkshopUser).where(WorkshopUser.user_id == current_user.id, WorkshopUser.is_active.is_(True))
    )
    user_workshops = workshop_access.scalars().all()

    if not user_workshops:
        return templates.TemplateResponse(
            'print_jobs.html',
            {
                'request': request,
                'user': current_user,
                'has_access': False,
                'error': 'У вас нет доступа к цехам. Обратитесь к администратору.',
            },
        )

    workshop_ids = [wu.workshop_id for wu in user_workshops]
    line_ids = [wu.line_id for wu in user_workshops if wu.line_id]

    printer_query = select(Printer.id).join(Line, Printer.line_id == Line.id)
    if line_ids:
        printer_query = printer_query.where(Line.id.in_(line_ids))
    else:
        printer_query = printer_query.where(Line.workshop_id.in_(workshop_ids))
    printer_ids = (await db.execute(printer_query)).scalars().all()

    products_query = (
        select(Product)
        .options(selectinload(Product.code_templates))
        .join(CodeTemplate, Product.id == CodeTemplate.product_id)
        .where(CodeTemplate.printer_id.in_(printer_ids), CodeTemplate.is_active.is_(True))
        .order_by(desc(Product.created_at))
        .distinct()
    )
    products = (await db.execute(products_query)).scalars().all()

    # Если пользователь админ, то отображать все задания, иначе только пользователя.
    is_admin = current_user.role.is_admin
    user_jobs = await (
        print_job_crud.get_all_user_jobs(db)
        if is_admin
        else print_job_crud.get_user_jobs(db, current_user.id, limit=15)
    )

    return templates.TemplateResponse(
        'print_jobs.html',
        {
            'request': request,
            'user': current_user,
            'has_access': True,
            'products': products,
            'user_jobs': user_jobs,
            'search_query': request.query_params.get('search', ''),
            'success': request.query_params.get('success'),
            'error': request.query_params.get('error'),
        },
    )


@router.post('/printing/start')
async def start_printing(
    request: Request,
    product_id: UUID = Form(...),
    template_id: UUID = Form(...),
    printer_id: UUID = Form(...),
    batch_number: str = Form(''),
    marking_date: Optional[date] = Form(None),
    first_box: Optional[int] = Form(None),
    last_box: Optional[int] = Form(None),
    quantity: Optional[int] = Form(None),
    gtin: str = Form(''),
    gtin_unit: str = Form(''),
    article: str = Form(''),
    codes_token: str = Form(''),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Запуск реальной печати этикеток."""
    product = await product_crud.get(db, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Продукт не найден")

    # Проверяем доступ пользователя к запрошенному принтеру
    workshop_access = await db.execute(
        select(WorkshopUser).where(WorkshopUser.user_id == current_user.id, WorkshopUser.is_active.is_(True))
    )
    user_workshops = workshop_access.scalars().all()
    if not user_workshops:
        raise HTTPException(status_code=403, detail="У вас нет доступа к цехам")

    workshop_ids = [wu.workshop_id for wu in user_workshops]
    line_ids = [wu.line_id for wu in user_workshops if wu.line_id]

    # Проверяем, есть ли у пользователя доступ «Все цеха»
    workshops_result = await db.execute(select(Workshop).where(Workshop.id.in_(workshop_ids)))
    workshops = workshops_result.scalars().all()
    has_all_workshops = any(w.name == 'Все цеха' for w in workshops)

    # Проверяем, что выбранный принтер доступен пользователю
    printer_access_query = select(Printer).join(Line, Printer.line_id == Line.id).where(Printer.id == printer_id)
    if not has_all_workshops:
        if line_ids:
            printer_access_query = printer_access_query.where(Line.id.in_(line_ids))
        else:
            printer_access_query = printer_access_query.where(Line.workshop_id.in_(workshop_ids))

    printer = (await db.execute(printer_access_query)).scalar_one_or_none()
    if not printer:
        raise HTTPException(status_code=403, detail="Принтер недоступен или не найден")

    # Ищем шаблон для выбранного принтера и продукта.
    template = await template_crud.get(db, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="Выбранный шаблон не найден")
    if not template.is_active:
        raise HTTPException(status_code=400, detail="Выбранный шаблон не активен")
    if template.product_id != product_id:
        raise HTTPException(status_code=400, detail="Шаблон не принадлежит выбранному продукту")

    requirements = get_template_field_requirements(
        template.print_code or '',
        uip_include_batch=bool(template.uip_include_batch),
    )
    product_requirements = get_template_product_requirements(template.print_code or '')

    missing_product_fields = []
    if product_requirements['external_uuid'] and not (product.external_uuid or '').strip():
        missing_product_fields.append('UUID внешнего сервиса кодов (для DataMatrix)')
    if product_requirements['gtin_unit'] and not (product.gtin_unit or '').strip():
        missing_product_fields.append('GTIN единицы продукции (для УИП/DataMatrix)')
    if product_requirements['article'] and not (product.article or '').strip():
        missing_product_fields.append('Артикул')
    if missing_product_fields:
        msg = (
            f'Для шаблона "{template.name}" у продукта "{product.name}" не заполнены поля: '
            + ', '.join(f'«{field}»' for field in missing_product_fields)
            + '. Заполните их в карточке продукта.'
        )
        logger.warning('Запуск печати отменён (%s): %s', current_user.login, msg)
        return RedirectResponse(
            url=f'/printing?error={quote(msg)}',
            status_code=status.HTTP_303_SEE_OTHER,
        )

    batch_number = batch_number.strip()
    if requirements['batch'] and not batch_number:
        raise HTTPException(status_code=400, detail='Укажите номер партии')
    if not batch_number:
        batch_number = '—'

    if marking_date is None:
        if requirements['marking_date']:
            raise HTTPException(status_code=400, detail='Укажите дату маркировки')
        marking_date = date.today()

    if requirements['box_number']:
        if first_box is None or last_box is None:
            raise HTTPException(status_code=400, detail='Укажите первую и последнюю коробку')
        if first_box <= 0 or last_box <= 0:
            raise HTTPException(status_code=400, detail='Номера коробок должны быть больше 0')
        if first_box > last_box:
            raise HTTPException(status_code=400, detail='Номер первой коробки не может быть больше последней')
    else:
        if quantity is not None:
            if quantity <= 0:
                raise HTTPException(status_code=400, detail='Количество для печати должно быть больше 0')
            first_box = 1
            last_box = quantity
        elif first_box is not None and last_box is not None:
            if first_box <= 0 or last_box <= 0:
                raise HTTPException(status_code=400, detail='Номера коробок должны быть больше 0')
            if first_box > last_box:
                raise HTTPException(status_code=400, detail='Номер первой коробки не может быть больше последней')
        else:
            raise HTTPException(status_code=400, detail='Укажите количество для печати')

    expiration_date = marking_date + timedelta(days=product.date_expiration)
    boxes_count = last_box - first_box + 1

    # ── Проверка доступности принтера ────────────────────────────────────────
    # Принтер может быть выключен/вне сети. Тогда задание не создаём и коды
    # DataMatrix не запрашиваем: иначе пользователь скачает коды, которые
    # никуда не уйдут. Проверку дублирует фронтенд перед выгрузкой .txt,
    # но здесь она авторитетная.
    printer_status = await check_printer_status_async(
        printer.ip_address,
        printer.port_address,
        printer.printer_type,
        timeout=3.0,
    )
    if not printer_status.get('ok'):
        msg = printer_unavailable_message(printer.name, printer_status)
        logger.warning('Печать отменена (%s): %s', current_user.login, msg)
        return RedirectResponse(
            url=f'/printing?error={quote(msg)}',
            status_code=status.HTTP_303_SEE_OTHER,
        )

    # ── Проверка УИП (только шаблоны с плейсхолдером {UIP}) ──────────────────
    # {UIP} печатается как DataMatrix на групповую упаковку. Перед печатью
    # проверяем в сервисе маркировки, что УИП (GTIN единицы + дата ГГММДД +
    # артикул) существует и не находится в статусе «Черновик» — только он
    # запрещает печать. Шаблоны без {UIP} УИП не используют, поэтому сервис
    # маркировки для них не опрашивается. Значения берём те же, что уйдут
    # в подстановку (поля формы = данные продукта), иначе проверялся бы
    # не тот УИП, который напечатается.
    if '{UIP}' in (template.print_code or ''):
        try:
            await ensure_uip_active(
                gtin_unit=gtin_unit,
                marking_date=marking_date,
                article=article,
            )
        except UIPServiceError as e:
            logger.warning('Печать отменена (%s): %s', current_user.login, e)
            return RedirectResponse(
                url=f'/printing?error={quote(str(e))}',
                status_code=status.HTTP_303_SEE_OTHER,
            )

    # ── DataMatrix из внешнего сервиса (по UUID продукта) ─────────────────────
    # Если в шаблоне включён флаг is_print_gtin_unit — берём коды DataMatrix
    # по UUID продукта (product.external_uuid): сначала из выдачи, которая уже
    # ушла оператору в .txt (сервис выдаёт новые коды на каждый запрос, а на
    # этикетке должны быть ровно те коды, что в файле), иначе запрашиваем.
    # На каждую печатаемую этикетку (коробку) подставляется свой код из списка.
    # Если коды не вернулись или их меньше, чем коробок — печатаем
    # предупреждение и отменяем задание, чтобы не печатать пустые DataMatrix.
    datamatrix_codes: list = []
    if template.is_print_gtin_unit:
        external_uuid = (product.external_uuid or '').strip()
        if not external_uuid:
            msg = (
                f'У продукта "{product.name}" не задан UUID внешнего сервиса '
                f'кодов — печать DataMatrix невозможна. Укажите UUID в карточке '
                f'продукта.'
            )
            logger.warning('Печать отменена (%s): %s', current_user.login, msg)
            return RedirectResponse(
                url=f'/printing?error={quote(msg)}',
                status_code=status.HTTP_303_SEE_OTHER,
            )
        datamatrix_codes = await take_codes_for_print(
            db,
            codes_token,
            user_id=current_user.id,
            product_id=product_id,
            template_id=template.id,
            first_box=first_box,
            amount=boxes_count,
        )
        if datamatrix_codes is not None:
            logger.info(
                'Печать по кодам из скачанного .txt: %d кодов (партия %s)',
                len(datamatrix_codes),
                batch_number,
            )
        else:
            try:
                datamatrix_codes = await fetch_datamatrix_codes_by_uuid(
                    external_uuid=external_uuid,
                    amount_codes=boxes_count,
                )
            except DatamatrixServiceError as e:
                logger.warning('Печать отменена (%s): %s', current_user.login, e)
                return RedirectResponse(
                    url=f'/printing?error={quote(str(e))}',
                    status_code=status.HTTP_303_SEE_OTHER,
                )
        if not datamatrix_codes:
            msg = (
                f'Печать отменена: в сервисе кодов нет свободных кодов DataMatrix '
                f'для продукта "{product.name}" (UUID {external_uuid}, запрошено '
                f'{boxes_count}). Выпустите коды в системе маркировки и повторите.'
            )
            logger.warning('Печать отменена (%s): %s', current_user.login, msg)
            return RedirectResponse(
                url=f'/printing?error={quote(msg)}',
                status_code=status.HTTP_303_SEE_OTHER,
            )
        if len(datamatrix_codes) < boxes_count:
            msg = (
                f'Предупреждение: получено {len(datamatrix_codes)} '
                f'DataMatrix-кодов, требуется {boxes_count} — печать отменена, '
                f'кодов недостаточно.'
            )
            logger.warning('Печать отменена (%s): %s', current_user.login, msg)
            return RedirectResponse(
                url=f'/printing?error={quote(msg)}',
                status_code=status.HTTP_303_SEE_OTHER,
            )
        logger.info(
            'Шаблон %s требует DataMatrix: получено %d кодов по UUID %s (партия %s)',
            template.name,
            len(datamatrix_codes),
            external_uuid,
            batch_number,
        )

    print_job_data = PrintJobCreate(
        user_id=current_user.id,
        product_id=product_id,
        printer_id=printer_id,
        template_id=template.id,
        batch_number=batch_number.strip(),
        marking_date=marking_date,
        first_box=first_box,
        last_box=last_box,
        boxes_count=boxes_count,
        expiration_date=expiration_date,
        status='pending',
    )
    print_job = await print_job_crud.create(db, print_job_data)

    print_task = PrintTask(
        job_id=print_job.id,
        zpl_code=template.print_code,
        printer_ip=printer.ip_address,
        printer_port=printer.port_address,
        printer_type=printer.printer_type,
        buffer_limit=printer.buffer_limit,
        batch_size=printer.batch_size,
        marking_date=marking_date,
        expiration_date=expiration_date,
        batch_number=batch_number.strip(),
        first_box=first_box,
        boxes_count=boxes_count,
        max_retries=3,
        gtin=gtin,
        gtin_unit=gtin_unit.strip(),
        article=article.strip(),
        uip_include_batch=bool(template.uip_include_batch),
        datamatrix_codes=datamatrix_codes,
    )
    # Сохраняем параметры до постановки в очередь: при перезапуске сервиса
    # задание будет восстановлено из БД (см. PrinterQueue.recover_pending).
    print_job.task_payload = serialize_task_payload(print_task)
    await db.commit()

    printer_queue = request.app.state.printer_queue

    if not printer_queue:
        # Очередь не инициализирована (например, приложение запущено без lifespan).
        job = await print_job_crud.get(db, print_job.id)
        if job:
            job.status = 'failed'
            job.error_message = 'Очередь печати не инициализирована'
            job.task_payload = None
            await db.commit()
        raise HTTPException(status_code=503, detail="Очередь печати не инициализирована")

    await printer_queue.enqueue(print_task)
    status_msg = f"Задание добавлено в очередь печати (принтер: {printer.name})"

    logger.info(
        f"Запущена печать: пользователь={current_user.login}, "
        f"продукт={product.name}, принтер={printer.name}, "
        f"партия={batch_number}, коробки={first_box}–{last_box} ({boxes_count} шт.)"
    )

    return RedirectResponse(url=f'/printing?success={status_msg}', status_code=status.HTTP_303_SEE_OTHER)


@router.post('/api/printing/jobs/{job_id}/stop')
async def stop_print_job(
    request: Request,
    job_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    job = await print_job_crud.get(db, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Задание не найдено")

    is_admin = current_user.role.is_admin or current_user.role.is_editor
    if job.user_id != current_user.id and not is_admin:
        raise HTTPException(status_code=403, detail="Нет доступа к этому заданию")

    if job.status not in ('pending', 'processing'):
        return JSONResponse({"success": False, "message": f"Задание уже завершено со статусом '{job.status}'"})

    printer_queue = request.app.state.printer_queue

    # Сигнал в очередь: активное задание остановится на ближайшей проверке.
    in_queue = bool(printer_queue and await printer_queue.cancel_task(job_id))

    # Статус в БД обновляем сразу, не дожидаясь воркера: иначе отменённое
    # задание продолжает висеть в интерфейсе (например, если воркер занят
    # другим заданием) и его нельзя повторить отменить.
    job.status = 'cancelled'
    job.error_message = 'Остановлено оператором'
    job.task_payload = None
    await db.commit()

    return JSONResponse(
        {
            "success": True,
            "message": (
                "Команда остановки отправлена в очередь. Задание будет остановлено после текущей этикетки."
                if in_queue
                else "Задание остановлено (обновление БД)."
            ),
        }
    )


@router.get('/api/printing/jobs/user')
async def get_user_print_jobs(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user_optional)
):
    """Последние задания пользователя для обновления статуса."""
    if current_user is None:
        return {"jobs": []}

    is_admin = current_user.role.is_admin
    jobs = await (
        print_job_crud.get_all_user_jobs(db)
        if is_admin
        else print_job_crud.get_user_jobs(db, current_user.id, limit=20)
    )

    return {
        "jobs": [
            {
                "id": str(job.id),
                "status": job.status,
                "product_name": (job.product.name if job.product else (job.source_file or "Печать из файла")),
                "batch_number": job.batch_number,
                "boxes_count": job.boxes_count,
                "printed_count": job.printed_count,
                "first_box": job.first_box,
                "last_box": job.last_box,
                "created_at": job.created_at.isoformat(),
                "completed_at": job.completed_at.isoformat() if job.completed_at else None,
                "error_message": job.error_message,
            }
            for job in jobs
        ]
    }


@router.get('/api/printing/jobs/active')
async def get_active_print_jobs(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user_optional)
):
    if current_user is None:
        raise HTTPException(status_code=403, detail="Доступ запрещён")

    """Все активные задания (для админа/редактора)."""
    if not (current_user.role.is_admin or current_user.role.is_editor):
        raise HTTPException(status_code=403, detail="Доступ запрещён")

    jobs = await print_job_crud.get_active_jobs(db, limit=50)
    return {
        "jobs": [
            {
                "id": str(job.id),
                "user_login": job.user.login if job.user else "Неизвестно",
                "product_name": (job.product.name if job.product else (job.source_file or "Печать из файла")),
                "printer_name": job.printer.name if job.printer else "Неизвестно",
                "batch_number": job.batch_number,
                "status": job.status,
                "boxes_count": job.boxes_count,
                "printed_count": job.printed_count,
                "first_box": job.first_box,
                "last_box": job.last_box,
                "created_at": job.created_at.isoformat(),
            }
            for job in jobs
        ]
    }


@router.get('/printing/history', response_class=HTMLResponse)
async def printing_history(
    request: Request,
    page: int = Query(1, ge=1),
    user_id: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """История заданий печати с пагинацией.

    Администратор видит задания всех пользователей (с фильтром по пользователю
    через ?user_id=...), обычный пользователь — только свои.
    """
    PAGE_SIZE = 25
    is_admin = bool(current_user.role and current_user.role.is_admin)

    # Фильтр: админ может выбрать пользователя, обычный пользователь — только себя.
    # Пустое/некорректное значение user_id трактуем как «все пользователи».
    if is_admin:
        filter_user_id = None
        if user_id:
            try:
                filter_user_id = UUID(user_id)
            except (ValueError, AttributeError, TypeError):
                filter_user_id = None
    else:
        filter_user_id = current_user.id

    base_filter = [PrintJob.user_id == filter_user_id] if filter_user_id else []

    total_count = (await db.execute(select(func.count(PrintJob.id)).where(*base_filter))).scalar()

    total_pages = (total_count + PAGE_SIZE - 1) // PAGE_SIZE
    page = max(1, min(page, total_pages)) if total_pages > 0 else 1
    offset = (page - 1) * PAGE_SIZE

    jobs = (
        (
            await db.execute(
                select(PrintJob)
                .where(*base_filter)
                .order_by(PrintJob.created_at.desc())
                .offset(offset)
                .limit(PAGE_SIZE)
            )
        )
        .scalars()
        .all()
    )

    # Сводка по отфильтрованным заданиям.
    total_jobs, total_boxes = (
        await db.execute(
            select(
                func.count(PrintJob.id),
                func.coalesce(func.sum(PrintJob.boxes_count), 0),
            ).where(*base_filter)
        )
    ).one()

    # Список пользователей для фильтра (только для администратора).
    users = []
    if is_admin:
        users = (await db.execute(select(User).order_by(User.login))).scalars().all()

    return templates.TemplateResponse(
        'print_jobs_history.html',
        {
            'request': request,
            'user': current_user,
            'is_admin': is_admin,
            'jobs': jobs,
            'users': users,
            'selected_user_id': str(filter_user_id) if filter_user_id else '',
            'total_jobs': total_jobs,
            'total_boxes': total_boxes,
            'page': page,
            'total_pages': total_pages,
            'total_count': total_count,
            'page_size': PAGE_SIZE,
        },
    )


@router.get('/api/printing/template/{product_id}')
async def get_active_template_for_product(
    product_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """Активный шаблон для продукта с информацией о принтере."""
    workshop_access = await db.execute(
        select(WorkshopUser).where(WorkshopUser.user_id == current_user.id, WorkshopUser.is_active.is_(True))
    )
    user_workshops = workshop_access.scalars().all()
    if not user_workshops:
        raise HTTPException(status_code=403, detail="Нет доступа к цехам")

    workshop_ids = [wu.workshop_id for wu in user_workshops]
    line_ids = [wu.line_id for wu in user_workshops if wu.line_id]

    printer_query = select(Printer.id).join(Line, Printer.line_id == Line.id)
    if line_ids:
        printer_query = printer_query.where(Line.id.in_(line_ids))
    else:
        printer_query = printer_query.where(Line.workshop_id.in_(workshop_ids))
    printer_ids = (await db.execute(printer_query)).scalars().all()

    template = (
        await db.execute(
            select(CodeTemplate)
            .options(selectinload(CodeTemplate.printer))
            .where(
                CodeTemplate.product_id == product_id,
                CodeTemplate.printer_id.in_(printer_ids),
                CodeTemplate.is_active.is_(True),
            )
            .limit(1)
        )
    ).scalar_one_or_none()

    if not template:
        return {"template": None, "message": "Нет активного шаблона для продукта"}

    return {
        "template": {
            "id": str(template.id),
            "name": template.name,
            "printer_id": str(template.printer_id),
            "printer_name": template.printer.name if template.printer else "Неизвестный принтер",
            "printer_ip": (
                f"{template.printer.ip_address}:{template.printer.port_address}" if template.printer else ""
            ),
            "print_code": template.print_code,
            "uip_include_batch": bool(template.uip_include_batch),
            "is_print_gtin_unit": bool(template.is_print_gtin_unit),
            **_template_field_flags(template),
        }
    }


@router.get('/api/printing/printers')
async def get_available_printers(
    product_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    workshop_access = await db.execute(
        select(WorkshopUser).where(WorkshopUser.user_id == current_user.id, WorkshopUser.is_active.is_(True))
    )
    user_workshops = workshop_access.scalars().all()
    if not user_workshops:
        raise HTTPException(status_code=403, detail="Нет доступа к цехам")

    workshop_ids = [wu.workshop_id for wu in user_workshops]
    line_ids = [wu.line_id for wu in user_workshops if wu.line_id]

    workshops_result = await db.execute(select(Workshop).where(Workshop.id.in_(workshop_ids)))
    workshops = workshops_result.scalars().all()
    has_all_workshops = any(w.name == 'Все цеха' for w in workshops)

    printer_query = select(Printer).options(selectinload(Printer.line)).join(Line, Printer.line_id == Line.id)

    if not has_all_workshops:
        if line_ids:
            printer_query = printer_query.where(Line.id.in_(line_ids))
        else:
            printer_query = printer_query.where(Line.workshop_id.in_(workshop_ids))

    printers = (await db.execute(printer_query)).scalars().all()

    return {
        "printers": [
            {
                "id": str(p.id),
                "name": p.name,
                "ip_address": p.ip_address,
                "port_address": p.port_address,
                "printer_type": p.printer_type,
                "printer_type_label": printer_type_label(p.printer_type),
                "line_name": p.line.name if p.line else "—",
            }
            for p in printers
        ]
    }


@router.get('/api/printing/printers/{printer_id}/status')
async def get_printer_availability(
    printer_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """Проверка доступности принтера перед постановкой задания.

    Вызывается со страницы печати ДО выгрузки кодов DataMatrix и отправки
    формы, чтобы при недоступном принтере показать уведомление и не
    запрашивать коды у внешнего сервиса.
    """
    workshop_access = await db.execute(
        select(WorkshopUser).where(WorkshopUser.user_id == current_user.id, WorkshopUser.is_active.is_(True))
    )
    user_workshops = workshop_access.scalars().all()
    if not user_workshops:
        raise HTTPException(status_code=403, detail="Нет доступа к цехам")

    workshop_ids = [wu.workshop_id for wu in user_workshops]
    line_ids = [wu.line_id for wu in user_workshops if wu.line_id]

    workshops_result = await db.execute(select(Workshop).where(Workshop.id.in_(workshop_ids)))
    workshops = workshops_result.scalars().all()
    has_all_workshops = any(w.name == 'Все цеха' for w in workshops)

    printer_query = select(Printer).join(Line, Printer.line_id == Line.id).where(Printer.id == printer_id)
    if not has_all_workshops:
        if line_ids:
            printer_query = printer_query.where(Line.id.in_(line_ids))
        else:
            printer_query = printer_query.where(Line.workshop_id.in_(workshop_ids))

    printer = (await db.execute(printer_query)).scalar_one_or_none()
    if not printer:
        raise HTTPException(status_code=403, detail="Принтер недоступен или не найден")

    status_result = await check_printer_status_async(
        printer.ip_address,
        printer.port_address,
        printer.printer_type,
        timeout=3.0,
    )
    is_available = bool(status_result.get('ok'))
    return {
        'ok': is_available,
        'printer_id': str(printer.id),
        'printer_name': printer.name,
        'message': ''
        if is_available
        else printer_unavailable_message(
            printer.name,
            status_result,
        ),
    }


@router.get('/api/printing/templates')
async def get_templates_for_product(
    product_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """Получить список активных шаблонов для продукта."""
    # Проверка доступа пользователя к цехам
    workshop_access = await db.execute(
        select(WorkshopUser).where(WorkshopUser.user_id == current_user.id, WorkshopUser.is_active.is_(True))
    )
    user_workshops = workshop_access.scalars().all()
    if not user_workshops:
        raise HTTPException(status_code=403, detail="Нет доступа к цехам")

    workshop_ids = [wu.workshop_id for wu in user_workshops]
    line_ids = [wu.line_id for wu in user_workshops if wu.line_id]

    # Получаем доступные принтеры.
    printer_query = select(Printer.id).join(Line, Printer.line_id == Line.id)

    workshops_result = await db.execute(select(Workshop).where(Workshop.id.in_(workshop_ids)))
    workshops = workshops_result.scalars().all()
    has_all_workshops = any(w.name == 'Все цеха' for w in workshops)

    if not has_all_workshops:
        if line_ids:
            printer_query = printer_query.where(Line.id.in_(line_ids))
        else:
            printer_query = printer_query.where(Line.workshop_id.in_(workshop_ids))

    accessible_printer_ids = (await db.execute(printer_query)).scalars().all()

    # Получаем все активные шаблоны для продукта.
    templates_query = (
        select(CodeTemplate)
        .options(selectinload(CodeTemplate.printer))
        .where(CodeTemplate.product_id == product_id, CodeTemplate.is_active.is_(True))
        .order_by(CodeTemplate.name)
    )

    # Фильтруем по доступным принтерам, если есть ограничения
    if accessible_printer_ids:
        filtered_query = templates_query.where(CodeTemplate.printer_id.in_(accessible_printer_ids))
        templates = (await db.execute(filtered_query)).scalars().all()
        if not templates:
            # Fallback: если для доступных принтеров нет шаблонов, берем любые активные для продукта
            templates = (await db.execute(templates_query)).scalars().all()
    else:
        templates = (await db.execute(templates_query)).scalars().all()

    return {
        "templates": [
            {
                "id": str(t.id),
                "name": t.name,
                "printer_id": str(t.printer_id),
                "printer_name": t.printer.name if t.printer else "Неизвестный принтер",
                "print_code": t.print_code,
                "uip_include_batch": bool(t.uip_include_batch),
                "is_print_gtin_unit": bool(t.is_print_gtin_unit),
                **_template_field_flags(t),
            }
            for t in templates
        ]
    }


@router.get('/api/printing/uip-status')
async def get_uip_status(
    product_id: UUID,
    template_id: Optional[UUID] = Query(
        None,
        description='Шаблон; если не задан — активный шаблон продукта',
    ),
    marking_date: Optional[date] = Query(
        None,
        description='Дата маркировки (YYYY-MM-DD); по умолчанию сегодня',
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Статус УИП продукта в сервисе маркировки для бейджа в предпросмотре.

    Отвечает всегда с HTTP 200: интерфейсу нужен не код ошибки, а состояние
    УИП (найден / запрещён / сервис недоступен). Если в шаблоне нет ``{UIP}``,
    возвращается ``{"applies": false}``.
    """
    product = await product_crud.get(db, product_id)
    if not product:
        raise HTTPException(status_code=404, detail='Продукт не найден')

    template = None
    if template_id:
        template = await db.get(CodeTemplate, template_id)
    if template is None:
        template = (
            await db.execute(
                select(CodeTemplate)
                .where(
                    CodeTemplate.product_id == product_id,
                    CodeTemplate.is_active.is_(True),
                )
                .order_by(desc(CodeTemplate.created_at))
                .limit(1)
            )
        ).scalar_one_or_none()

    if template is None or '{UIP}' not in (template.print_code or ''):
        return {'applies': False}

    try:
        uip = build_uip(
            product.gtin_unit or '',
            marking_date or date.today(),
            product.article or '',
        )
    except UIPServiceError as exc:
        return {
            'applies': True,
            'uip': None,
            'found': False,
            'status': None,
            'status_label': None,
            'printable': False,
            'state': 'error',
            'message': str(exc),
        }

    state = await get_uip_state(uip)
    return {'applies': True, **state}


async def _load_codes_for_download(
    db: AsyncSession,
    product_id: UUID,
    *,
    amount: int,
    template_id: Optional[UUID],
    current_user: User,
    marking_date: Optional[date] = None,
    first_box: int = 1,
):
    """Общая часть выгрузок кодов: доступ, шаблон и сами коды DataMatrix.

    Проверяет, что пользователь имеет доступ к принтеру с активным шаблоном
    продукта, выбирает шаблон (переданный ``template_id`` либо свежайший
    активный на доступном принтере) и возвращает ``(product, template, codes)``.

    Если в шаблоне есть ``{UIP}``, содержимое DataMatrix собирается локально
    (``build_uip_codes``) — внешний UUID и сервис кодов не нужны. Иначе коды
    запрашиваются у внешнего сервиса по ``Product.external_uuid``, и без него
    выгрузка невозможна.
    """
    product = await product_crud.get(db, product_id)
    if not product:
        raise HTTPException(status_code=404, detail='Продукт не найден')

    # Доступ: продукт должен иметь активный шаблон на доступном принтере.
    workshop_access = await db.execute(
        select(WorkshopUser).where(
            WorkshopUser.user_id == current_user.id,
            WorkshopUser.is_active.is_(True),
        )
    )
    user_workshops = workshop_access.scalars().all()
    if not user_workshops:
        raise HTTPException(status_code=403, detail='У вас нет доступа к цехам')

    workshop_ids = [wu.workshop_id for wu in user_workshops]
    line_ids = [wu.line_id for wu in user_workshops if wu.line_id]
    workshops_result = await db.execute(select(Workshop).where(Workshop.id.in_(workshop_ids)))
    has_all_workshops = any(w.name == 'Все цеха' for w in workshops_result.scalars().all())

    printer_query = select(Printer.id).join(Line, Printer.line_id == Line.id)
    if not has_all_workshops:
        if line_ids:
            printer_query = printer_query.where(Line.id.in_(line_ids))
        else:
            printer_query = printer_query.where(Line.workshop_id.in_(workshop_ids))
    accessible_printer_ids = (await db.execute(printer_query)).scalars().all()
    if not accessible_printer_ids:
        raise HTTPException(status_code=403, detail='Нет доступных принтеров')

    # Шаблон нужен, чтобы взять размер модуля DataMatrix (как при печати).
    # Если передан template_id — берём его, иначе активный шаблон продукта
    # на доступном принтере.
    template = None
    if template_id:
        template = (
            await db.execute(
                select(CodeTemplate).options(selectinload(CodeTemplate.printer)).where(CodeTemplate.id == template_id)
            )
        ).scalar_one_or_none()
        if template and template.product_id != product_id:
            template = None
    if template is None:
        template = (
            await db.execute(
                select(CodeTemplate)
                .options(selectinload(CodeTemplate.printer))
                .where(
                    CodeTemplate.product_id == product_id,
                    CodeTemplate.is_active.is_(True),
                    CodeTemplate.printer_id.in_(accessible_printer_ids),
                )
                .order_by(desc(CodeTemplate.created_at))
                .limit(1)
            )
        ).scalar_one_or_none()
    if template is None:
        raise HTTPException(status_code=403, detail='Продукт недоступен для печати')

    # Шаблон с {UIP}: код собирается локально, внешний сервис кодов не нужен.
    if '{UIP}' in (template.print_code or ''):
        return (
            product,
            template,
            build_uip_codes(
                gtin=product.gtin or '',
                gtin_unit=product.gtin_unit or '',
                article=product.article or '',
                marking_date=marking_date or date.today(),
                amount=amount,
                first_box=first_box,
            ),
        )

    external_uuid = (product.external_uuid or '').strip()
    if not external_uuid:
        raise HTTPException(
            status_code=400,
            detail=f'У продукта "{product.name}" не задан UUID внешнего сервиса кодов',
        )

    try:
        codes = await fetch_datamatrix_codes_by_uuid(
            external_uuid=external_uuid,
            amount_codes=amount,
        )
    except DatamatrixServiceError as e:
        raise HTTPException(status_code=502, detail=str(e))

    if not codes:
        raise HTTPException(
            status_code=404,
            detail=(
                f'В сервисе кодов нет свободных кодов DataMatrix для продукта '
                f'"{product.name}" (запрошено {amount}, получено 0). '
                f'Выпустите коды в системе маркировки и повторите выгрузку.'
            ),
        )

    return product, template, codes


@router.get('/api/printing/codes/pdf')
async def download_codes_pdf(
    product_id: UUID,
    amount: int = Query(1, ge=1, description='Сколько кодов выгрузить'),
    template_id: Optional[UUID] = Query(
        None,
        description='Шаблон, по которому определяется размер DataMatrix',
    ),
    marking_date: Optional[date] = Query(
        None,
        description='Дата маркировки для кодов {UIP} (YYYY-MM-DD)',
    ),
    first_box: int = Query(
        1,
        ge=1,
        description='Номер первой коробки для кодов {UIP}',
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Скачать DataMatrix-коды продукта в PDF.

    Для шаблонов с ``{UIP}`` коды собираются локально по данным продукта,
    дате маркировки и номерам коробок. Для остальных — запрашиваются у
    внешнего сервиса по `Product.external_uuid` (как при печати). На каждый
    код формируется страница PDF с изображением DataMatrix.
    """
    ensure_codes_amount(
        amount,
        limit=MAX_CODES_PDF_DOWNLOAD,
        kind='PDF',
        hint=('Для больших партий выгружайте коды в TXT — там нет постраничной отрисовки'),
    )
    product, template, codes = await _load_codes_for_download(
        db,
        product_id,
        amount=amount,
        template_id=template_id,
        current_user=current_user,
        marking_date=marking_date,
        first_box=first_box,
    )

    # Размер символа — как при печати: модуль из ^BX шаблона, разрешение
    # принтера (Zebra/TSC, по умолчанию 203 dpi).
    module_dots = module_dots_from_zpl(template.print_code)
    printer_type = template.printer.printer_type if template.printer else 'zebra'
    dpi = printer_dpi(printer_type)

    try:
        pdf_bytes = await asyncio.to_thread(
            build_codes_pdf,
            codes,
            module_dots=module_dots,
            dpi=dpi,
            product_name=product.name,
            gtin=product.gtin_unit or product.gtin or '',
        )
    except Exception as e:
        logger.exception('Ошибка формирования PDF с кодами')
        raise HTTPException(
            status_code=500,
            detail=f'Не удалось сформировать PDF: {e}',
        )

    safe_article = (product.article or 'product').replace(' ', '_')
    filename = f'codes_{safe_article}_{len(codes)}.pdf'
    logger.info(
        'Сформирован PDF с %d кодами DataMatrix (%s) пользователем %s',
        len(codes),
        filename,
        current_user.login,
    )
    return Response(
        content=pdf_bytes,
        media_type='application/pdf',
        headers={
            'Content-Disposition': f'attachment; filename="{filename}"',
            'X-Codes-Count': str(len(codes)),
        },
    )


@router.get('/api/printing/codes/txt')
async def download_codes_txt(
    product_id: UUID,
    amount: int = Query(1, ge=1, description='Сколько кодов выгрузить'),
    template_id: Optional[UUID] = Query(
        None,
        description='Шаблон, к которому привязан продукт',
    ),
    marking_date: Optional[date] = Query(
        None,
        description='Дата маркировки для кодов {UIP} (YYYY-MM-DD)',
    ),
    first_box: int = Query(
        1,
        ge=1,
        description='Номер первой коробки для кодов {UIP}',
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Скачать DataMatrix-коды продукта в текстовый файл.

    Один код на строку. Для шаблонов с ``{UIP}`` коды собираются локально;
    для остальных запрашиваются у внешнего сервиса по `Product.external_uuid`
    (как при печати). Вызывается автоматически при запуске печати
    DataMatrix-этикеток.
    """
    ensure_codes_amount(
        amount,
        limit=MAX_CODES_TXT_DOWNLOAD,
        kind='TXT',
    )
    product, template, codes = await _load_codes_for_download(
        db,
        product_id,
        amount=amount,
        template_id=template_id,
        current_user=current_user,
        marking_date=marking_date,
        first_box=first_box,
    )

    text = build_codes_text(codes)
    safe_article = (product.article or 'product').replace(' ', '_')
    filename = f'codes_{safe_article}_{len(codes)}.txt'
    logger.info(
        'Сформирован текстовый файл с %d кодами DataMatrix (%s) пользователем %s',
        len(codes),
        filename,
        current_user.login,
    )

    headers = {
        'Content-Disposition': f'attachment; filename="{filename}"',
        'X-Codes-Count': str(len(codes)),
    }
    # Коды внешнего сервиса выдаются по одному разу — запоминаем эту выдачу,
    # чтобы печать напечатала ровно те коды, которые попали в файл
    # (фронтенд вернёт токен в форме запуска печати).
    if template is not None and '{UIP}' not in (template.print_code or ''):
        headers['X-Codes-Token'] = await store_codes_for_print(
            db,
            codes,
            user_id=current_user.id,
            product_id=product_id,
            template_id=template.id,
            first_box=first_box,
        )
        await db.commit()

    return Response(
        content=text,
        media_type='text/plain; charset=utf-8',
        headers=headers,
    )


async def _build_zpl_response(
    db: AsyncSession,
    product: Product,
    *,
    label_type: str,
    batch_number: str,
    marking_date: Optional[date],
    first_box: int,
    printer_id: Optional[UUID],
    template_id: Optional[UUID] = None,
    expiration_date: Optional[date] = None,
) -> dict:
    """Сборка ответа с ZPL активного шаблона продукта.

    Общая логика для отдачи ZPL по групповому GTIN и по GTIN единицы
    продукции: ищет активный шаблон продукта нужного назначения (`label_type`:
    `unit` — этикетка потребительской упаковки, `group` — этикетка групповой
    упаковки/набора; опционально — на конкретном принтере), подставляет данные
    продукта и query-параметры.

    `template_id` имеет приоритет над `printer_id`: если он передан, берётся
    именно этот активный шаблон продукта с нужным назначением.

    `expiration_date` — срок годности из задания (например, набора). Если не
    передан, вычисляется как marking_date + product.date_expiration.
    """
    if marking_date is None:
        marking_date = date.today()

    if template_id:
        template_query = select(CodeTemplate).where(
            CodeTemplate.id == template_id,
            CodeTemplate.product_id == product.id,
            CodeTemplate.is_active.is_(True),
            CodeTemplate.label_type == label_type,
        )
    else:
        template_query = select(CodeTemplate).where(
            CodeTemplate.product_id == product.id,
            CodeTemplate.is_active.is_(True),
            CodeTemplate.label_type == label_type,
        )
        if printer_id:
            template_query = template_query.where(CodeTemplate.printer_id == printer_id)
        template_query = template_query.order_by(desc(CodeTemplate.created_at)).limit(1)

    template = (await db.execute(template_query)).scalar_one_or_none()
    if not template:
        if template_id:
            raise HTTPException(
                status_code=404,
                detail=(f'Активный шаблон с указанным template_id не найден (назначение: {label_type})'),
            )
        raise HTTPException(
            status_code=404,
            detail=f'Активный шаблон для продукта не найден (назначение: {label_type})',
        )

    expiration_date = expiration_date or (marking_date + timedelta(days=product.date_expiration or 0))

    zpl_code = build_product_zpl(
        template.print_code,
        product=product,
        batch_number=batch_number.strip(),
        marking_date=marking_date,
        expiration_date=expiration_date,
        current_box=first_box,
        uip_include_batch=bool(template.uip_include_batch),
    )

    logger.info(
        'Выдан ZPL: продукт=%s, шаблон=%s, партия=%s, коробка=%d',
        product.name,
        template.name,
        batch_number,
        first_box,
    )

    return {
        'gtin': product.gtin,
        'gtin_unit': product.gtin_unit,
        'product_id': str(product.id),
        'product_name': product.name,
        'template_id': str(template.id),
        'template_name': template.name,
        'label_type': template.label_type,
        'printer_id': str(template.printer_id),
        'batch_number': batch_number.strip(),
        'marking_date': marking_date.isoformat(),
        'expiration_date': expiration_date.isoformat(),
        'zpl_code': zpl_code,
    }


@router.get('/api/printing/templates-for-gtin')
async def get_templates_by_gtin(
    gtin: str = Query(..., description='GTIN групповой упаковки или единицы продукции'),
    label_type: str = Query('group', description='Назначение: group или unit'),
    db: AsyncSession = Depends(get_db),
):
    """Публичный список активных шаблонов продукта по GTIN.

    Нужен терминалу, чтобы предложить оператору выбор шаблона, если у продукта
    несколько активных шаблонов нужного назначения. Авторизация не требуется,
    как и у публичных методов выдачи ZPL.
    """
    try:
        normalized_type = normalize_label_type(label_type)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail='label_type должен быть group или unit.',
        )

    if normalized_type == 'unit':
        product = await product_crud.get_by_gtin_unit(db, gtin)
    else:
        product = await product_crud.get_by_gtin(db, gtin)
    if not product:
        raise HTTPException(status_code=404, detail='Продукт с таким GTIN не найден')

    templates = (
        (
            await db.execute(
                select(CodeTemplate)
                .options(selectinload(CodeTemplate.printer))
                .where(
                    CodeTemplate.product_id == product.id,
                    CodeTemplate.is_active.is_(True),
                    CodeTemplate.label_type == normalized_type,
                )
                .order_by(desc(CodeTemplate.created_at), CodeTemplate.name)
            )
        )
        .scalars()
        .all()
    )

    return {
        'product_id': str(product.id),
        'gtin': product.gtin if normalized_type == 'group' else product.gtin_unit,
        'label_type': normalized_type,
        'templates': [_template_list_item(template) for template in templates],
    }


def _has_set_datamatrix(print_code: str) -> bool:
    """Есть ли в шаблоне DataMatrix для кода набора.

    Подходит плейсхолдер `{datamatrix_s}` или готовое поле `^BXN`/`^BXR`:
    терминал заменит образец кода в поле на реальный КИН.
    """
    code = print_code or ''
    return '{datamatrix_s}' in code or '^BXN' in code or '^BXR' in code


def _template_list_item(template: CodeTemplate) -> dict:
    """Строка списка шаблонов для выбора (терминал/внешняя интеграция)."""
    return {
        'id': str(template.id),
        'name': template.name,
        'printer_id': str(template.printer_id),
        'printer_name': (template.printer.name if template.printer else 'Неизвестный принтер'),
        'created_at': (template.created_at.isoformat() if template.created_at else None),
        # Для набора: шаблон должен содержать DataMatrix набора.
        'has_datamatrix_s': _has_set_datamatrix(template.print_code),
    }


@router.get('/api/printing/zpl')
async def get_zpl_by_gtin(
    gtin: str = Query(..., description='GTIN групповой упаковки'),
    batch_number: str = Query('01', description='Номер партии'),
    marking_date: Optional[date] = Query(None, description='Дата маркировки (YYYY-MM-DD), по умолчанию — сегодня'),
    expiration_date: Optional[date] = Query(
        None,
        description='Срок годности (YYYY-MM-DD); если не передан — marking_date + срок продукта',
    ),
    first_box: int = Query(1, ge=1, description='Номер первой коробки'),
    printer_id: Optional[UUID] = Query(None, description='id принтера, если у продукта несколько активных шаблонов'),
    template_id: Optional[UUID] = Query(None, description='id шаблона; имеет приоритет над printer_id'),
    db: AsyncSession = Depends(get_db),
):
    """ZPL-код активного шаблона назначения `group` по GTIN групповой упаковки (публичный API).

    Берётся активный шаблон продукта с назначением `group` (этикетка групповой
    упаковки/набора; у продукта может быть и второй шаблон — `unit` для
    потребительской упаковки). Данные, которые есть в продукте (GTIN, GTIN
    единицы, артикул, срок годности), подставляются из БД. Данные, которых в
    продукте нет (партия, дата маркировки, номер коробки), передаются
    query-параметрами. Срок годности по умолчанию вычисляется как дата
    маркировки + срок годности продукта; `expiration_date` позволяет передать
    срок из задания (например, набора). Партия (по умолчанию '01') и дата
    маркировки (по умолчанию — сегодня) необязательны. Авторизация не
    требуется — метод рассчитан на внешнюю интеграцию.
    """
    product = await product_crud.get_by_gtin(db, gtin)
    if not product:
        raise HTTPException(status_code=404, detail='Продукт с таким GTIN не найден')

    return await _build_zpl_response(
        db,
        product,
        label_type='group',
        batch_number=batch_number,
        marking_date=marking_date,
        first_box=first_box,
        printer_id=printer_id,
        template_id=template_id,
        expiration_date=expiration_date,
    )


@router.get('/api/printing/zpl-unit')
async def get_zpl_by_gtin_unit(
    gtin_unit: str = Query(..., description='GTIN единицы продукции'),
    batch_number: str = Query('01', description='Номер партии'),
    marking_date: Optional[date] = Query(None, description='Дата маркировки (YYYY-MM-DD), по умолчанию — сегодня'),
    expiration_date: Optional[date] = Query(
        None,
        description='Срок годности (YYYY-MM-DD); если не передан — marking_date + срок продукта',
    ),
    first_box: int = Query(1, ge=1, description='Номер первой коробки'),
    printer_id: Optional[UUID] = Query(None, description='id принтера, если у продукта несколько активных шаблонов'),
    template_id: Optional[UUID] = Query(None, description='id шаблона; имеет приоритет над printer_id'),
    db: AsyncSession = Depends(get_db),
):
    """ZPL-код активного шаблона назначения `unit` по GTIN единицы продукции (публичный API).

    Продукт ищется по GTIN единицы продукции (`products.gtin_unit`), а шаблон
    берётся с назначением `unit` — этикетка потребительской упаковки
    (УИП/DataMatrix). Остальные правила подстановки те же, что у
    `/api/printing/zpl`: данные продукта — из БД, партия/дата маркировки/номер
    коробки — query-параметрами, срок годности вычисляется автоматически или
    берётся из `expiration_date`.
    """
    product = await product_crud.get_by_gtin_unit(db, gtin_unit)
    if not product:
        raise HTTPException(status_code=404, detail='Продукт с таким GTIN единицы продукции не найден')

    return await _build_zpl_response(
        db,
        product,
        label_type='unit',
        batch_number=batch_number,
        marking_date=marking_date,
        first_box=first_box,
        printer_id=printer_id,
        template_id=template_id,
        expiration_date=expiration_date,
    )


__all__ = ['router']
