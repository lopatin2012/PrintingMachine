"""Глобальные обработчики ошибок (main.py) не должны затирать причину.

Регрессия: маршрут выгрузки кодов поднимал ``HTTPException(404)`` с текстом
«в сервисе кодов нет свободных кодов DataMatrix…», а общий обработчик 404
подменял его на «Запрошенный ресурс не найден!» — оператор видел
бесполезное сообщение вместо причины.
"""

import asyncio
import json

from fastapi import HTTPException

from main import internal_exception_handler, not_found_exception_handler


class _FakeRequest:
    method = 'GET'
    url = 'http://test/api/printing/codes/pdf?product_id=x'


def _call(handler, exc):
    return asyncio.run(handler(_FakeRequest(), exc))


def _detail(response) -> str:
    return json.loads(response.body)['detail']


def test_404_keeps_route_detail():
    exc = HTTPException(
        status_code=404,
        detail='В сервисе кодов нет свободных кодов DataMatrix для продукта "X"',
    )
    response = _call(not_found_exception_handler, exc)
    assert response.status_code == 404
    assert 'нет свободных кодов' in _detail(response)


def test_404_uses_generic_text_for_plain_not_found():
    exc = HTTPException(status_code=404, detail='Not Found')
    response = _call(not_found_exception_handler, exc)
    assert response.status_code == 404
    assert _detail(response) == 'Запрошенный ресурс не найден!'


def test_404_without_detail_uses_generic_text():
    response = _call(not_found_exception_handler, Exception('boom'))
    assert _detail(response) == 'Запрошенный ресурс не найден!'


def test_500_keeps_route_detail():
    exc = HTTPException(status_code=500, detail='Не удалось сформировать PDF: X')
    response = _call(internal_exception_handler, exc)
    assert response.status_code == 500
    assert _detail(response) == 'Не удалось сформировать PDF: X'


def test_500_without_detail_uses_generic_text():
    response = _call(internal_exception_handler, Exception('boom'))
    assert response.status_code == 500
    assert _detail(response) == 'Внутренняя ошибка сервера'
