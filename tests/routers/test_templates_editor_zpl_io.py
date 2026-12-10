"""Экспорт и импорт ZPL в редакторе шаблонов.

Проверяем разметку страницы ``templates/templates.html``: кнопки в тулбаре
редактора, скрытый input для выбора файла и обработчики, которые пишут
скачанный файл с именем шаблона (``buildZplFileName``).
"""

from pathlib import Path

TEMPLATES_HTML = (
    Path(__file__).resolve().parents[2] / 'templates' / 'templates.html'
)


def read_templates_html() -> str:
    return TEMPLATES_HTML.read_text(encoding='utf-8')


def test_editor_has_export_and_import_buttons():
    html = read_templates_html()
    assert 'onclick="exportZplTemplate()"' in html
    assert 'onclick="triggerZplImport()"' in html
    assert '⬇️ Экспорт' in html
    assert '⬆️ Импорт' in html


def test_editor_has_hidden_file_input_for_import():
    html = read_templates_html()
    assert 'id="zplImportInput"' in html
    assert 'accept=".zpl,.txt,text/plain"' in html
    assert 'onchange="handleZplImport(event)"' in html


def test_export_uses_template_name_for_file_name():
    html = read_templates_html()
    assert 'function buildZplFileName()' in html
    # Имя берётся из поля «Наименование шаблона», расширение — .zpl.
    assert "getElementById('templateName')" in html
    assert "return `${base.slice(0, 120)}.zpl`;" in html
    assert 'link.download = buildZplFileName();' in html


def test_import_functions_are_defined():
    html = read_templates_html()
    assert 'function exportZplTemplate()' in html
    assert 'function triggerZplImport()' in html
    assert 'function handleZplImport(event)' in html
