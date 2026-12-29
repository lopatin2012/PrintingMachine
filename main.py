# main.py

import asyncio
import logging
import os
import subprocess
import sys
from datetime import datetime
from contextlib import asynccontextmanager
from functools import lru_cache

from fastapi import FastAPI, Request, status, Depends
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, FileResponse

from starlette.responses import JSONResponse

import models
from helper import BASE_DIR
from security import get_current_user_optional
from auth_utils import verify_password

# Шаблоны.
from templates_config import templates

# Роутеры.
from routers import (
    auth, workshop, line, printer, product, template,
    workshop_user, user, role, print_job, datamatrix_file
)
# База данных.
from database import init_db, engine, get_db

# Асинхронные сервисы/очереди.
from services.print_queue import PrinterQueue, PrintTask

# Логирование.
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s -%(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Режим работы.
IS_DEBUG = os.getenv("DEBUG", "True").lower() == "true"

# Очередь печати создаёт отдельный воркер на каждый принтер автоматически при
# постановке задания (см. services/print_queue.py) — фиксированного числа
# воркеров и переменной PRINTER_WORKERS больше нет.

favicon_path = 'favicon.ico'

# Очередь печати.
printer_queue = None


def _run_migrations_sync() -> None:
    """Применить миграции БД (alembic) через migrate.py.

    migrate.py — «умная» накатка: создаёт схему на пустой БД и помечает
    alembic на head, «стампит» БД, восстановленную из дампа (без таблицы
    alembic_version), и применяет недостающие миграции в обычном случае.
    Выполняется в отдельном процессе (venv-питоном), чтобы не тащить в
    сервис синхронные psycopg2/alembic и не менять cwd основного процесса.
    """
    result = subprocess.run(
        [sys.executable, str(BASE_DIR / 'migrate.py')],
        capture_output=True,
        text=True,
        timeout=180,
    )
    if result.stdout:
        logger.info('Миграции: %s', result.stdout.strip())
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()
        raise RuntimeError(
            f'Миграции завершились с ошибкой (код {result.returncode}): '
            f'{detail[-500:]}'
        )


async def _run_migrations() -> None:
    """Применить миграции БД без блокировки event loop (в отдельном потоке)."""
    logger.info('Применение миграций базы данных...')
    await asyncio.to_thread(_run_migrations_sync)
    logger.info('Миграции применены (alembic head)')


@asynccontextmanager
async def lifespan(app: FastAPI):
    global printer_queue

    logger.info('Запуск сервиса печати...')

    # Миграции БД выполняются ДО init_db: после alembic схема актуальна,
    # а init_db лишь создаёт базовые роли и администратора.
    await _run_migrations()

    printer_queue = PrinterQueue(db_getter=get_db)
    await printer_queue.start()
    logger.info(
        'Очередь печати запущена (воркер на каждый принтер создаётся автоматически)'
    )

    app.state.printer_queue = printer_queue

    try:
        # Инициализация базовых данных.
        logger.info('Инициализация базы данных...')
        await init_db(engine)
        logger.info('База данных инициализирована!')
    except Exception as e:
        logger.error(f'Ошибка при инициализации базы данных: {e}')
        raise

    # Поднимаем задания, прерванные предыдущим перезапуском сервиса
    # (pending/processing с сохранённым task_payload).
    recovered = await printer_queue.recover_pending()
    if recovered:
        logger.info('Восстановлено прерванных заданий печати: %d', recovered)

    logger.info('Сервис готов к работе!')
    yield

    # Остановка.
    logger.info('Остановка сервиса печати...')
    await printer_queue.stop()
    await engine.dispose()
    logger.info('Подключение к базе данных закрыто')

    logger.info('Сервис печати остановлен!')

# FastAPI.
app = FastAPI(
    title='PrintingMachine',
    description='Микросервис печати',
    version='0.0.1',
    lifespan=lifespan,
    docs_url='/api/docs',
    redoc_url='/api/redoc',
    openapi_url='/api/openapi.json'
)

# Middleware.
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

# Сжатие HTML/JSON: страницы со списками весят 100–200 КБ, gzip уменьшает их
# в 5–10 раз. Статика и PNG меньше порога и не сжимаются.
app.add_middleware(GZipMiddleware, minimum_size=1024)

# Разрешённые домены для CORS (переменная ALLOWED_ORIGINS, через запятую).
# По умолчанию список пуст — CORS отключён, работают только same-origin запросы
# (веб-интерфейс на том же домене CORS не требует).
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv('ALLOWED_ORIGINS', '').split(',')
    if origin.strip()
]

if ALLOWED_ORIGINS:
    allow_credentials = '*' not in ALLOWED_ORIGINS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=ALLOWED_ORIGINS,
        allow_credentials=allow_credentials,
        allow_methods=['*'],
        allow_headers=['*'],
    )
    logger.info(
        'CORS: разрешённые домены: %s (credentials: %s)',
        ALLOWED_ORIGINS, allow_credentials,
    )
else:
    logger.info('CORS не настроен (ALLOWED_ORIGINS пуст) — только same-origin запросы')

if not IS_DEBUG:
    from fastapi.middleware.httpsredirect import HTTPSRedirectMiddleware
    app.add_middleware(HTTPSRedirectMiddleware)

# Статика.
app.mount('/static', StaticFiles(directory=BASE_DIR / 'static'), name='static')

# Роутеры.
app.include_router(workshop.router)
app.include_router(line.router)
app.include_router(printer.router)
app.include_router(product.router)
app.include_router(template.router)
app.include_router(auth.router)
app.include_router(user.router)
app.include_router(workshop_user.router)
app.include_router(print_job.router)
app.include_router(datamatrix_file.router)
app.include_router(role.router)

@app.get('/favicon.ico', include_in_schema=False)
async def favicon():
    return FileResponse(favicon_path)

# Проверка стандартного пароля — дорогая (Argon2), поэтому кешируем результат
# по хешу: на каждый заход на главную страницу повторно хеш не проверяем.
@lru_cache(maxsize=128)
def _is_default_admin_password(password_hash: str) -> bool:
    try:
        return verify_password('admin', password_hash)
    except Exception:
        return False


# Эндпроинты.
@app.get('/', response_class=HTMLResponse, include_in_schema=False)
async def home(
        request: Request,
        current_user: models.User = Depends(get_current_user_optional)
):
    """Главная страница"""
    # Предупреждение, если используется пароль по умолчанию.
    is_default_password = False
    if current_user is not None:
        is_default_password = _is_default_admin_password(current_user.password)

    return templates.TemplateResponse(
        "home.html",
        {
            "request": request,
            'user': current_user,
            'is_default_password': is_default_password
        }
    )

@app.get('/api/health', tags=['System'])
async def health_check():
    """Проверка работоспособности сервиса"""
    return {
        'status': 'OK',
        'service': 'printing_machine',
        'timestamp': datetime.now().isoformat()
    }

@app.get('/api/info', tags=['System'])
async def api_info():
    """Информация о сервисе"""
    return {
        'title': app.title,
        'description': app.description,
        'version': app.version,
        'docs': {
            'swagger': '/api/docs',
            'redoc': '/api/redoc'
        }
    }

# Обработчики ошибок.
@app.exception_handler(status.HTTP_404_NOT_FOUND)
async def not_found_exception_handler(request: Request, exc: Exception):
    """Обработка 404.

    Если маршрут (или зависимость) сам поднял ``HTTPException`` с понятным
    текстом — например, «сервис кодов не вернул коды DataMatrix» — отдаём его
    ``detail`` как есть. Иначе оператор вместо причины видел бы бесполезное
    «Запрошенный ресурс не найден!».
    """
    detail = getattr(exc, 'detail', None)
    if isinstance(detail, str) and detail and detail != 'Not Found':
        logger.warning(f'404 - {detail}: {request.method} {request.url}')
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={'detail': detail},
        )
    logger.warning(f'404 - Ресурс не найден: {request.method} {request.url}')
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={'detail': 'Запрошенный ресурс не найден!'}
    )

@app.exception_handler(status.HTTP_500_INTERNAL_SERVER_ERROR)
async def internal_exception_handler(request: Request, exc: Exception):
    """Обработка 500.

    Понятный текст из ``HTTPException`` маршрута тоже передаём клиенту, чтобы
    вместо «Внутренняя ошибка сервера» было видно, что именно не получилось.
    """
    detail = getattr(exc, 'detail', None)
    logger.error(f'500 - Внутренняя ошибка: {request.method} {request.url}', exc_info=True)
    if isinstance(detail, str) and detail and detail != 'Internal Server Error':
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={'detail': detail},
        )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={'detail': 'Внутренняя ошибка сервера'}
    )

if __name__ == '__main__':
    import uvicorn

    HOST = os.getenv('SERVICE_HOST', '0.0.0.0')
    PORT = os.getenv('SERVICE_PORT', 8000)

    logger.info(f'Запуск сервера на http://{HOST}:{PORT}')
    logger.info(f'Документация: http://{HOST}:{PORT}/api/docs')

    uvicorn.run(
        app=app,
        host=HOST,
        port=PORT,
        log_level='info',
        reload=True # В режиме разработки True, иначе False
    )
