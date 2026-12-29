# tests/test_home_ui.py
"""Тесты разметки рабочего стола и навигации (Jinja-шаблоны)."""

from types import SimpleNamespace

from templates_config import templates


def _role(*, admin=False, editor=False):
    return SimpleNamespace(
        name='admin' if admin else ('editor' if editor else 'user'),
        is_admin=admin,
        is_editor=editor,
    )


def _user(login, role):
    return SimpleNamespace(login=login, role=role)


def _render_home(user, *, path='/', default_password=False):
    request = SimpleNamespace(url=SimpleNamespace(path=path))
    return templates.env.get_template('home.html').render(
        request=request,
        user=user,
        is_default_password=default_password,
    )


def test_guest_home_has_no_sidebar_and_shows_login():
    html = _render_home(None)
    assert '<h1>Производственная печать</h1>' in html
    assert 'app-sidebar' not in html
    assert 'app-shell' not in html
    assert 'href="/user_login"' in html


def test_admin_home_has_grouped_navigation_without_role_duplicates():
    html = _render_home(
        _user('admin', _role(admin=True, editor=True)),
        default_password=True,
    )
    assert '<h1>Производственная печать</h1>' in html
    assert 'class="header-center"' in html
    assert 'app-sidebar' in html
    assert 'href="/workshops"' in html
    assert 'href="/lines"' in html
    assert 'href="/printers"' in html
    assert 'href="/printers/control"' in html
    assert 'href="/products"' in html
    assert 'href="/templates"' in html
    assert 'href="/users"' in html
    assert 'href="/workshop-users"' in html
    assert 'href="/roles"' in html
    # Основные действия печати продублированы только в сайдбаре и карточке.
    assert html.count('class="action-button success primary-cta"') == 2
    assert 'class="nav-link active"' in html
    # Блоки «Редактор»/«Пользователь» больше не дублируют админский дашборд.
    assert 'dashboard-role' in html
    assert 'Справочники' in html
    assert 'Производство' in html
    assert 'Доступ' in html
    # Предупреждение о пароле стало actionable.
    assert 'class="warning-banner"' in html
    assert 'class="warning-action"' in html
    assert 'href="/users"' in html


def test_editor_home_shows_print_and_templates_only():
    html = _render_home(_user('editor', _role(editor=True)))
    assert 'app-sidebar' in html
    assert 'href="/templates"' in html
    assert 'href="/printing"' in html
    assert 'href="/datamatrix-print"' in html
    # Административных разделов нет.
    assert 'href="/users"' not in html
    assert 'href="/workshops"' not in html
    assert 'href="/roles"' not in html
    assert html.count('class="action-button success primary-cta"') == 2


def test_user_home_shows_only_print_actions():
    html = _render_home(_user('operator', _role()))
    assert 'app-sidebar' in html
    assert 'href="/printing"' in html
    assert 'href="/datamatrix-print"' in html
    assert 'href="/templates"' not in html
    assert 'href="/products"' not in html
    assert 'href="/users"' not in html
    assert html.count('class="action-button success primary-cta"') == 2
