# templates_config.py

from datetime import datetime
from urllib.parse import urlencode

from fastapi.templating import Jinja2Templates

from helper import BASE_DIR
from helpers.printer_drivers import printer_type_label as _driver_type_label

templates = Jinja2Templates(directory=BASE_DIR / 'templates')


# Совместимость со старым вызовом TemplateResponse(name, context): новый
# Starlette ожидает TemplateResponse(request, name, context) и иначе ругается
# DeprecationWarning. Все роутеры вызывают старую форму — переставляем аргументы
# здесь в одном месте.
_original_template_response = templates.TemplateResponse


def _template_response_compat(*args, **kwargs):
    if args and isinstance(args[0], str):
        name = args[0]
        context = args[1] if len(args) > 1 else kwargs.pop('context', {})
        request = context.get('request') if isinstance(context, dict) else None
        return _original_template_response(request, name, context, **kwargs)
    return _original_template_response(*args, **kwargs)


templates.TemplateResponse = _template_response_compat


# Форматирование даты.
def format_datetime(value: datetime, format: str = '%d.%m.%Y %H:%M'):
    return value.strftime(format) if value else ''


def printer_type_label(value) -> str:
    """Название типа принтера для отображения — из реестра драйверов.

    Неизвестный/пустой тип отображается как есть (или '—').
    """
    return _driver_type_label(value)


def build_pagination_url(page: int, params: dict = None, endpoint: str = 'products') -> str:
    """Генерация ссылок пагинации"""
    query_params = params.copy() if page else {}
    query_params['page'] = page
    query_string = urlencode({k: v for k, v in query_params.items() if v is not None})
    return f'/{endpoint}?{query_string}' if query_string else f'/{endpoint}'


templates.env.filters['format_datetime'] = format_datetime
templates.env.filters['printer_type_label'] = printer_type_label
templates.env.globals['build_pagination_url'] = build_pagination_url

__all__ = ['templates']
