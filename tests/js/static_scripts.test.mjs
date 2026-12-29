// tests/js/static_scripts.test.mjs
// Тесты статических клиентских скриптов (без браузера и внешних зависимостей).

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

import { FakeDocument, FakeElement, makeLocalStorage } from './dom_stub.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');

function loadScript(relativePath, context) {
    const code = fs.readFileSync(path.join(ROOT, relativePath), 'utf8');
    vm.runInNewContext(code, context, { filename: relativePath });
    return context;
}

function baseContext(document, extras = {}) {
    return Object.assign({
        document,
        window: { event: null, addEventListener() {} },
        console,
        setTimeout,
        clearTimeout,
        setInterval,
        clearInterval,
        alert() {},
        confirm() { return true; },
    }, extras);
}

test('line.js: добавление, редактирование и фильтрация линий', async () => {
    const document = new FakeDocument();
    const modal = document.add('lineFormModal');
    const formTitle = document.add('formTitle');
    const submitText = document.add('formSubmitText');
    const form = document.add('lineForm', 'form');
    const lineId = document.add('lineId', 'input');
    const lineName = document.add('lineName', 'input');
    const workshopId = document.add('workshopId', 'select');
    const submitBtn = document.add('formSubmitBtn', 'button');
    document.add('addLineBtn', 'button');
    const filter = document.add('workshopFilter', 'select');
    const row1 = new FakeElement('tr');
    row1.dataset.workshopId = 'w1';
    const row2 = new FakeElement('tr');
    row2.dataset.workshopId = 'w2';
    document._queryAllMap['#linesTableBody tr'] = [row1, row2];
    const alerts = [];
    const ctx = baseContext(document, { alert: (m) => alerts.push(m) });
    loadScript('static/js/line.js', ctx);

    ctx.openAddLineForm();
    assert.equal(form.action, '/lines');
    assert.equal(lineId.value, '');
    assert.equal(modal.classList.contains('hidden'), false);

    ctx.editLine('line-1', '  Линия А  ', 'w2');
    assert.equal(form.action, '/lines/line-1');
    assert.equal(lineName.value, 'Линия А');
    assert.equal(workshopId.value, 'w2');
    assert.equal(lineName.focused, true);
    assert.equal(formTitle.textContent, '✏️ Редактировать линию');

    filter.value = 'w2';
    ctx.filterLines();
    assert.equal(row1.style.display, 'none');
    assert.equal(row2.style.display, '');

    ctx.closeLineForm();
    assert.equal(modal.classList.contains('hidden'), true);
    assert.equal(submitBtn.disabled, false);

    await document.fire('DOMContentLoaded');
    lineName.value = 'А';
    workshopId.value = 'w1';
    const ev = await form.dispatchEvent('submit');
    assert.equal(ev.defaultPrevented, true);
    assert.ok(alerts[0].includes('2'));

    lineName.value = 'Новая линия';
    const ev2 = await form.dispatchEvent('submit');
    assert.equal(ev2.defaultPrevented, false);
    assert.equal(submitBtn.disabled, true);
});

test('workshop.js: модалка, валидация и удаление цеха', async () => {
    const document = new FakeDocument();
    const modal = document.add('workshopFormModal');
    document.add('formTitle');
    document.add('formSubmitText');
    const form = document.add('workshopForm', 'form');
    const workshopId = document.add('workshopId', 'input');
    const workshopName = document.add('workshopName', 'input');
    const submitBtn = document.add('formSubmitBtn', 'button');
    document.add('addWorkshopBtn', 'button');
    const csrfMeta = new FakeElement('meta');
    csrfMeta.content = 'csrf-token-1';
    document._queryMap['meta[name="csrf-token"]'] = csrfMeta;
    const alerts = [];
    let confirmAnswer = true;
    const ctx = baseContext(document, {
        alert: (m) => alerts.push(m),
        confirm: () => confirmAnswer,
    });
    loadScript('static/js/workshop.js', ctx);

    ctx.openAddForm();
    assert.equal(modal.classList.contains('hidden'), false);
    assert.equal(form.action, '/workshops');

    ctx.editWorkshop('w-1', '  Цех 1  ');
    assert.equal(workshopName.value, 'Цех 1');
    assert.equal(form.action, '/workshops/w-1');

    ctx.deleteWorkshop('w-1', 'Цех 1');
    const submittedForm = document.body.children.find((el) => el.tagName === 'FORM');
    assert.ok(submittedForm);
    assert.equal(submittedForm.action, '/workshops/w-1/delete');
    assert.equal(submittedForm.submitted, 1);
    const csrfInput = submittedForm.children.find((el) => el.name === 'csrf_token');
    assert.equal(csrfInput.value, 'csrf-token-1');

    confirmAnswer = false;
    ctx.deleteWorkshop('w-1', 'Цех 1');
    assert.equal(document.body.children.filter((el) => el.tagName === 'FORM').length, 1);

    await document.fire('DOMContentLoaded');
    workshopName.value = 'X';
    const ev = await form.dispatchEvent('submit');
    assert.equal(ev.defaultPrevented, true);

    workshopName.value = 'Новый цех';
    const ev2 = await form.dispatchEvent('submit');
    assert.equal(ev2.defaultPrevented, false);
    assert.equal(submitBtn.disabled, true);
});

test('password.js: переключение видимости пароля', () => {
    const document = new FakeDocument();
    const input = document.add('password', 'input');
    input.type = 'password';
    const button = new FakeElement('button');
    const ctx = baseContext(document);
    loadScript('static/js/password.js', ctx);

    ctx.togglePassword('password', { currentTarget: button });
    assert.equal(input.type, 'text');
    assert.equal(button.innerHTML, '🙈');

    ctx.togglePassword('password', { currentTarget: button });
    assert.equal(input.type, 'password');
    assert.equal(button.innerHTML, '👁️');
});

test('register.js: проверка совпадения и длины пароля', async () => {
    const document = new FakeDocument();
    const form = document.add('registerForm', 'form');
    const password = document.add('password', 'input');
    const confirmPassword = document.add('confirm_password', 'input');
    const submitBtn = document.add('submitBtn', 'button');
    const pwdInputs = [password, confirmPassword];
    pwdInputs.forEach((input) => { input.parentElement = new FakeElement('div'); });
    document._queryAllMap['input[type="password"]'] = pwdInputs;
    const alerts = [];
    const ctx = baseContext(document, { alert: (m) => alerts.push(m) });
    loadScript('static/js/register.js', ctx);

    password.value = 'password1';
    confirmPassword.value = 'password2';
    const ev = await form.dispatchEvent('submit');
    assert.equal(ev.defaultPrevented, true);
    assert.ok(alerts[0].includes('не совпадают'));
    assert.equal(submitBtn.disabled, false);

    password.value = 'short';
    confirmPassword.value = 'short';
    const ev2 = await form.dispatchEvent('submit');
    assert.equal(ev2.defaultPrevented, true);
    assert.ok(alerts[1].includes('8'));

    password.value = 'longpass1';
    confirmPassword.value = 'longpass1';
    const ev3 = await form.dispatchEvent('submit');
    assert.equal(ev3.defaultPrevented, false);
    assert.equal(submitBtn.disabled, true);

    await password.dispatchEvent('focus');
    assert.equal(password.parentElement.classList.contains('focused'), true);
    await password.dispatchEvent('blur');
    assert.equal(password.parentElement.classList.contains('focused'), false);
});

test('datamatrix_file_print.js: настройки, загрузка файла, тестовая и полная печать', async () => {
    const template = fs.readFileSync(
        path.join(ROOT, 'templates/datamatrix_file_print.html'),
        'utf8',
    );
    const document = new FakeDocument();
    for (const match of template.matchAll(/\sid="([^"]+)"/g)) {
        document.add(match[1]);
    }
    const app = document.getElementById('dmfApp') || document.add('dmfApp');
    app.dataset.printers = JSON.stringify([
        { id: 'p1', name: 'Zebra 1', dpi: 203, type: 'zebra' },
        { id: 'p2', name: 'TSC 2', dpi: 300, type: 'tsc' },
    ]);

    const printer = document.getElementById('dmPrinter') || document.add('dmPrinter', 'select');
    printer.options = [
        { value: '', textContent: 'Выберите принтер', dataset: {} },
        { value: 'p1', textContent: 'Zebra 1', dataset: { name: 'Zebra 1', dpi: '203', type: 'zebra' } },
        { value: 'p2', textContent: 'TSC 2', dataset: { name: 'TSC 2', dpi: '300', type: 'tsc' } },
    ];
    printer.selectedIndex = 0;
    printer.value = '';

    const width = document.getElementById('dmWidth');
    width.value = '58';
    width.min = '5';
    width.max = '400';
    const height = document.getElementById('dmHeight');
    height.value = '40';
    height.min = '5';
    height.max = '400';
    const moduleInput = document.getElementById('dmModule');
    moduleInput.value = '6';
    moduleInput.min = '1';
    moduleInput.max = '20';
    const offsetX = document.getElementById('dmOffsetX');
    offsetX.value = '0';
    offsetX.min = '-30';
    offsetX.max = '30';
    const offsetY = document.getElementById('dmOffsetY');
    offsetY.value = '0';
    offsetY.min = '-30';
    offsetY.max = '30';
    const testCount = document.getElementById('dmTestCount');
    testCount.value = '2';

    const previewEmpty = document.getElementById('dmPreviewEmpty');
    const previewText = new FakeElement('p');
    previewEmpty._querySelectorMap['p'] = previewText;

    const nudge = new FakeElement('button');
    nudge.dataset.axis = 'x';
    nudge.dataset.delta = '0.5';
    document._queryAllMap['.dmf-nudge'] = [nudge];

    const localStorage = makeLocalStorage({
        datamatrix_file_print_settings_v1: JSON.stringify({
            printer_id: 'p2',
            width_mm: 70,
            height_mm: 50,
            module_dots: 8,
            offset_x_mm: 2.5,
            offset_y_mm: -1.5,
        }),
    });

    const windowListeners = {};
    const printPayloads = [];
    const fetch = async (url, options = {}) => {
        const u = String(url);
        if (u.includes('/api/printing/jobs/user')) {
            return { ok: true, status: 200, json: async () => ({ jobs: [] }) };
        }
        if (u.includes('/api/datamatrix/parse')) {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    codes: ['C1', 'C2', 'C3'],
                    filename: 'codes.txt',
                    encoding: 'utf-8',
                    skipped_empty: 0,
                    invalid: [],
                    duplicate_count: 0,
                    duplicates: 0,
                    header_skipped: false,
                }),
            };
        }
        if (u.includes('/api/datamatrix/print')) {
            const payload = JSON.parse(options.body);
            printPayloads.push(payload);
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    codes_count: payload.codes.length,
                    printer_name: 'TSC 2',
                }),
            };
        }
        throw new Error('unexpected fetch: ' + u);
    };
    const window = {
        localStorage,
        confirm: () => true,
        addEventListener(type, fn) { windowListeners[type] = fn; },
        event: null,
        innerWidth: 1024,
        innerHeight: 768,
    };
    class FakeFormData {
        constructor() { this.fields = []; }
        append(name, value) { this.fields.push([name, value]); }
    }
    const ctx = baseContext(document, {
        window,
        fetch,
        FormData: FakeFormData,
        URL: { createObjectURL: () => 'blob:test', revokeObjectURL() {} },
        Blob: class {},
        alert() {},
        setTimeout: () => 1,
        clearTimeout() {},
        setInterval: () => 1,
        clearInterval() {},
        console: { log() {}, warn() {}, error() {} },
    });
    loadScript('static/js/datamatrix_file_print.js', ctx);
    await new Promise((resolve) => setTimeout(resolve, 0));

    // Сохранённые настройки восстановлены из localStorage.
    assert.equal(printer.selectedIndex, 2);
    assert.equal(width.value, '70');
    assert.equal(height.value, '50');
    assert.equal(moduleInput.value, '8');
    assert.equal(offsetX.value, '2.5');
    assert.equal(offsetY.value, '-1.5');
    const summary = document.getElementById('dmSettingsSummary').textContent;
    assert.ok(summary.includes('TSC 2'));
    assert.ok(summary.includes('70 × 50 мм'));

    // Загружаем файл: 3 кода, кнопки печати доступны.
    const fileInput = document.getElementById('dmFileInput');
    fileInput.files = [{ name: 'codes.txt' }];
    await fileInput.dispatchEvent('change');
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(document.getElementById('dmTotalCount').textContent, '3');
    assert.equal(document.getElementById('dmLeftCount').textContent, '3');
    assert.equal(document.getElementById('dmFileName').textContent, 'codes.txt');
    assert.equal(document.getElementById('dmPrintBtn').disabled, false);
    assert.equal(document.getElementById('dmTestBtn').disabled, false);

    // Тестовая печать двух кодов исключает их из полной.
    await document.getElementById('dmTestBtn').click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(printPayloads.length, 1);
    assert.equal(printPayloads[0].test, true);
    assert.deepEqual(printPayloads[0].codes, ['C1', 'C2']);
    assert.equal(document.getElementById('dmUsedCount').textContent, '2');
    assert.equal(document.getElementById('dmLeftCount').textContent, '1');
    assert.equal(document.getElementById('dmResetTest').hidden, false);

    // Полная печать отправляет только оставшийся код C3.
    await document.getElementById('dmPrintBtn').click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(printPayloads.length, 2);
    assert.equal(printPayloads[1].test, false);
    assert.deepEqual(printPayloads[1].codes, ['C3']);
    assert.equal(document.getElementById('dmLeftCount').textContent, '0');
    assert.equal(document.getElementById('dmPrintBtn').disabled, true);

    // Сброс тестовых кодов возвращает их в общую печать.
    await document.getElementById('dmResetTest').click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(document.getElementById('dmLeftCount').textContent, '2');
    assert.equal(document.getElementById('dmResetTest').hidden, true);
});
