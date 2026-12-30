// tests/js/templates_logic.test.mjs
// Тесты JS-логики инлайн-скриптов страниц (редактор шаблонов и печать).

import assert from 'node:assert/strict';
import test from 'node:test';
import vm from 'node:vm';

import { FakeDocument, FakeElement } from './dom_stub.mjs';
import { evalTemplateFunctions, readTemplate } from './helpers.mjs';

test('templates.html: форматирование и конвертация дат', () => {
    const ctx = evalTemplateFunctions('templates.html', [
        'formatDateForInput', 'formatDateDDMMYY', 'convertToYYMMDD',
    ]);
    const date = new Date(2026, 11, 9);
    assert.equal(ctx.formatDateForInput(date), '2026-12-09');
    assert.equal(ctx.formatDateDDMMYY(date), '09.12.26');
    assert.equal(ctx.convertToYYMMDD('2026-12-09'), '091226');
    assert.equal(ctx.convertToYYMMDD(''), '');
    assert.equal(ctx.convertToYYMMDD('09.12.2026'), '');
    assert.equal(ctx.convertToYYMMDD(null), '');
});

test('templates.html: regex DataMatrix-поля и ограничение координат', () => {
    const ctx = evalTemplateFunctions('templates.html', [
        'dmFieldRegex', 'clampFieldCoord',
    ]);
    const zpl = '^XA^FO10,20^BXN,4,200^FDcode^FS^FO30,40^BXN,6,200^FDcode2^FS^XZ';
    const matches = [...zpl.matchAll(ctx.dmFieldRegex())];
    assert.equal(matches.length, 2);
    assert.equal(matches[0][1], '10');
    assert.equal(matches[0][2], '20');
    assert.equal(matches[1][1], '30');
    assert.equal(matches[1][2], '40');

    assert.equal(ctx.clampFieldCoord(50, 0, 600, 100), 50);
    assert.equal(ctx.clampFieldCoord(700, 0, 600, 100), 500);
    assert.equal(Math.abs(ctx.clampFieldCoord(-10, 0, 600, 100)), 0);
    assert.equal(ctx.clampFieldCoord(50, 20, 600, 100), 50);
    assert.equal(ctx.clampFieldCoord(-50, 20, 600, 100), -20);
    // Этикетка меньше поля — возвращаем минимальную координату (0 или -0).
    assert.equal(Math.abs(ctx.clampFieldCoord(10, 0, 50, 100)), 0);
});

test('templates.html: имя файла .zpl из названия шаблона', () => {
    const doc = new FakeDocument();
    const input = doc.add('templateName', 'input');
    const ctx = evalTemplateFunctions('templates.html', ['buildZplFileName'], { document: doc });

    input.value = 'Этикетка <тест> 2026';
    assert.equal(ctx.buildZplFileName(), 'Этикетка _тест_ 2026.zpl');

    input.value = '  ...  ';
    assert.equal(ctx.buildZplFileName(), 'template.zpl');

    input.value = 'CON';
    assert.equal(ctx.buildZplFileName(), '_CON.zpl');

    input.value = 'a'.repeat(200);
    assert.equal(ctx.buildZplFileName().length, 124);
    assert.ok(ctx.buildZplFileName().endsWith('.zpl'));
});

test('print_jobs.html: detailToMessage разбирает строку, массив и объект', () => {
    const ctx = evalTemplateFunctions('print_jobs.html', ['detailToMessage']);

    assert.equal(ctx.detailToMessage('Ошибка сервиса', 'fallback'), 'Ошибка сервиса');
    assert.equal(
        ctx.detailToMessage([{ msg: 'Поле обязательно' }, 'Второе'], 'fallback'),
        'Поле обязательно; Второе',
    );
    assert.equal(ctx.detailToMessage({ message: 'Нет кодов' }, 'fallback'), 'Нет кодов');
    assert.equal(ctx.detailToMessage({ detail: 'Нет доступа' }, 'fallback'), 'Нет доступа');
    assert.equal(ctx.detailToMessage({ code: 1 }, 'fallback'), '{"code":1}');
    assert.equal(ctx.detailToMessage(null, 'fallback'), 'fallback');
    assert.equal(ctx.detailToMessage('', ''), 'Ошибка запроса');
});

test('print_jobs.html: подписи и вид статуса УИП', () => {
    const ctx = evalTemplateFunctions('print_jobs.html', [
        'uipTooltipStatusKind', 'uipTooltipStatusText',
    ]);

    assert.equal(ctx.uipTooltipStatusKind({ state: 'error' }), 'error');
    assert.equal(ctx.uipTooltipStatusKind({ state: 'not_found' }), 'error');
    assert.equal(ctx.uipTooltipStatusKind({ state: 'ok', status: 'draft' }), 'draft');
    assert.equal(ctx.uipTooltipStatusKind({ state: 'ok', status: 'registered' }), 'success');
    assert.equal(ctx.uipTooltipStatusKind({ state: 'ok', status: 'closed' }), 'error');
    assert.equal(ctx.uipTooltipStatusKind({ state: 'ok', status: 'unknown' }), 'warning');

    assert.equal(ctx.uipTooltipStatusText({ state: 'error', message: 'Нет связи' }), 'Нет связи');
    assert.equal(ctx.uipTooltipStatusText({ state: 'error' }), 'Не удалось проверить статус УИП');
    assert.equal(ctx.uipTooltipStatusText({ state: 'not_found' }), 'УИП не найден в системе');
    assert.equal(
        ctx.uipTooltipStatusText({ state: 'ok', status_label: 'Зарегистрирован' }),
        'Зарегистрирован',
    );
});

test('print_jobs.html: detectTemplateRequirements определяет нужные поля по плейсхолдерам', () => {
    const ctx = evalTemplateFunctions('print_jobs.html', ['detectTemplateRequirements']);
    const req = (code, flag = true) => ({ ...ctx.detectTemplateRequirements(code, flag) });

    assert.deepEqual(req('^XA^FDстатичный текст^FS^XZ'), {
        batch: false, marking_date: false, box_number: false, expiration: false,
    });
    assert.deepEqual(req('^FD{batch_number}^FS'), {
        batch: true, marking_date: false, box_number: false, expiration: false,
    });
    assert.deepEqual(req('^FD{marking_date_str}^FS'), {
        batch: false, marking_date: true, box_number: false, expiration: false,
    });
    assert.deepEqual(req('^FD{expiration_date_str}^FS'), {
        batch: false, marking_date: true, box_number: false, expiration: true,
    });
    assert.deepEqual(req('^FD{gs1_128_batch}^FS'), {
        batch: false, marking_date: true, box_number: false, expiration: false,
    });
    assert.deepEqual(req('^FD{current_box}^FS'), {
        batch: false, marking_date: false, box_number: true, expiration: false,
    });
    assert.deepEqual(req('^FD{UIP}^FS'), {
        batch: false, marking_date: true, box_number: true, expiration: false,
    });
    assert.deepEqual(req('^FD{uip_batch}^FS', true), {
        batch: true, marking_date: false, box_number: false, expiration: false,
    });
    assert.deepEqual(req('^FD{uip_batch}^FS', false), {
        batch: false, marking_date: false, box_number: false, expiration: false,
    });
});

test('print_jobs.html: при шаблоне без номера коробки используется количество', () => {
    const document = new FakeDocument();
    const templateSelect = document.add('templateSelect', 'select');
    templateSelect.options = [{ value: 't1', dataset: { needsBoxNumber: 'false' } }];
    templateSelect.selectedIndex = 0;
    templateSelect.value = 't1';
    const quantity = document.add('printQuantity', 'input');
    quantity.value = '5';
    document.add('firstBox', 'input');
    document.add('lastBox', 'input');

    const ctx = evalTemplateFunctions('print_jobs.html', [
        'detectTemplateRequirements', 'getSelectedTemplateRequirements', 'getBoxRange',
    ], { document });
    const range = ctx.getBoxRange();
    assert.equal(range.firstBox, 1);
    assert.equal(range.lastBox, 5);
    assert.equal(range.boxesCount, 5);
    assert.equal(range.quantityMode, true);
});

test('print_jobs.html: detectTemplateProductRequirements проверяет поля продукта', () => {
    const ctx = evalTemplateFunctions('print_jobs.html', ['detectTemplateProductRequirements']);
    const req = (code) => ({ ...ctx.detectTemplateProductRequirements(code) });

    assert.deepEqual(req('^FD{datamatrix}^FS'), {
        external_uuid: true, gtin_unit: false, article: false,
    });
    assert.deepEqual(req('^FD{UIP}^FS'), {
        external_uuid: false, gtin_unit: true, article: true,
    });
    assert.deepEqual(req('^FD{uip_gtin} {uip_article}^FS'), {
        external_uuid: false, gtin_unit: true, article: true,
    });
    assert.deepEqual(req('^FDстатичный текст^FS'), {
        external_uuid: false, gtin_unit: false, article: false,
    });
});

test('print_jobs.html: незаполненные поля продукта определяются для шаблона', () => {
    const document = new FakeDocument();
    const templateSelect = document.add('templateSelect', 'select');
    templateSelect.options = [{ value: 't1', dataset: { printCode: '^FD{datamatrix}^FS' } }];
    templateSelect.selectedIndex = 0;
    templateSelect.value = 't1';
    const externalUuid = document.add('selectedExternalUuid', 'input');
    const gtinUnit = document.add('selectedGtinUnit', 'input');
    const article = document.add('selectedArticle', 'input');
    externalUuid.value = '';
    gtinUnit.value = '';
    article.value = 'ART-1';

    const ctx = evalTemplateFunctions('print_jobs.html', [
        'detectTemplateProductRequirements',
        'getSelectedTemplateProductRequirements',
        'getTemplateProductIssues',
    ], { document });
    let issues = ctx.getTemplateProductIssues();
    assert.ok(issues.some((item) => item.includes('UUID внешнего сервиса кодов')));
    assert.ok(!issues.some((item) => item.includes('GTIN единицы продукции')));

    externalUuid.value = 'uuid-1';
    templateSelect.options = [{ value: 't1', dataset: { printCode: '^FD{UIP}^FS' } }];
    issues = ctx.getTemplateProductIssues();
    assert.ok(issues.some((item) => item.includes('GTIN единицы продукции')));
    assert.ok(!issues.some((item) => item.includes('UUID внешнего сервиса кодов')));
});

test('print_jobs.html: скрываются поля, не нужные шаблону', () => {
    const document = new FakeDocument();
    const templateSelect = document.add('templateSelect', 'select');
    templateSelect.options = [{
        value: 't1',
        dataset: {
            needsBatch: 'false',
            needsMarkingDate: 'false',
            needsBoxNumber: 'false',
            needsExpiration: 'false',
        },
    }];
    templateSelect.selectedIndex = 0;
    templateSelect.value = 't1';
    for (const id of ['batchGroup', 'markingDateGroup', 'batchDateRow', 'expirationGroup', 'boxRangeRow', 'quantityRow']) {
        document.add(id);
    }
    const batch = document.add('batchNumber', 'input');
    const date = document.add('markingDate', 'input');
    const first = document.add('firstBox', 'input');
    const last = document.add('lastBox', 'input');
    const quantity = document.add('printQuantity', 'input');

    const ctx = evalTemplateFunctions('print_jobs.html', [
        'detectTemplateRequirements', 'getSelectedTemplateRequirements',
        'applyTemplateFieldVisibility',
    ], { document });
    ctx.applyTemplateFieldVisibility();

    assert.equal(document.getElementById('batchGroup').classList.contains('hidden'), true);
    assert.equal(document.getElementById('markingDateGroup').classList.contains('hidden'), true);
    assert.equal(document.getElementById('batchDateRow').classList.contains('hidden'), true);
    assert.equal(document.getElementById('expirationGroup').classList.contains('hidden'), true);
    assert.equal(document.getElementById('boxRangeRow').classList.contains('hidden'), true);
    assert.equal(document.getElementById('quantityRow').classList.contains('hidden'), false);
    assert.equal(batch.disabled, true);
    assert.equal(date.disabled, true);
    assert.equal(first.disabled, true);
    assert.equal(last.disabled, true);
    assert.equal(quantity.disabled, false);
    assert.equal(quantity.required, true);
    assert.equal(quantity.value, '1');
});

test('print_jobs.html: downloadCodesTxt сохраняет токен и скачивает файл', async () => {
    const document = new FakeDocument();
    const product = document.add('selectedProductId', 'input');
    product.value = 'product-1';
    const first = document.add('firstBox', 'input');
    first.value = '2';
    const last = document.add('lastBox', 'input');
    last.value = '4';
    const templateSelect = document.add('templateSelect', 'select');
    templateSelect.value = 'template-1';
    const markingDate = document.add('markingDate', 'input');
    markingDate.value = '2026-12-29';
    const tokenInput = document.add('codesToken', 'input');
    const alerts = [];
    const fetched = [];
    const createdLinks = [];
    const model = {
        document,
        alert: (msg) => alerts.push(msg),
        currentTemplateId: null,
        fetch: async (url) => {
            fetched.push(String(url));
            return {
                ok: true,
                status: 200,
                blob: async () => ({ type: 'text/plain' }),
                headers: {
                    get(name) {
                        if (name === 'Content-Disposition') {
                            return 'attachment; filename="codes_product-1_3.txt"';
                        }
                        if (name === 'X-Codes-Token') return 'token-abc';
                        return '';
                    },
                },
            };
        },
        URL: { createObjectURL: () => 'blob:url', revokeObjectURL() {} },
    };
    const originalCreate = document.createElement.bind(document);
    document.createElement = (tag) => {
        const el = originalCreate(tag);
        if (tag === 'a') createdLinks.push(el);
        return el;
    };
    const ctx = evalTemplateFunctions(
        'print_jobs.html',
        [
            'detailToMessage', 'detectTemplateRequirements',
            'getSelectedTemplateRequirements', 'getBoxRange', 'downloadCodesTxt',
        ],
        model,
    );

    const ok = await ctx.downloadCodesTxt();
    assert.equal(ok, true);
    assert.equal(tokenInput.value, 'token-abc');
    assert.equal(fetched.length, 1);
    assert.match(fetched[0], /^\/api\/printing\/codes\/txt\?/);
    const params = new URL(fetched[0], 'http://localhost').searchParams;
    assert.equal(params.get('product_id'), 'product-1');
    assert.equal(params.get('amount'), '3');
    assert.equal(params.get('template_id'), 'template-1');
    assert.equal(params.get('first_box'), '2');
    assert.equal(params.get('marking_date'), '2026-12-29');
    assert.equal(createdLinks.length, 1);
    assert.equal(createdLinks[0].download, 'codes_product-1_3.txt');
    assert.equal(createdLinks[0].clicked, 1);
});

test('base.html: мобильное меню открывается и закрывается', async () => {
    const template = readTemplate('base.html');
    const script = template.match(/<script>([\s\S]*?)<\/script>/)[1];
    const document = new FakeDocument();
    const shell = document.add('appShell');
    document.add('appSidebar');
    const toggle = document.add('sidebarToggle', 'button');
    toggle.setAttribute('aria-expanded', 'false');
    const closeBtn = document.add('sidebarClose', 'button');
    const backdrop = document.add('sidebarBackdrop');
    vm.runInNewContext(script, { document });

    await toggle.click();
    assert.equal(shell.classList.contains('sidebar-open'), true);
    assert.equal(toggle.getAttribute('aria-expanded'), 'true');
    assert.equal(document.body.classList.contains('nav-open'), true);

    await closeBtn.click();
    assert.equal(shell.classList.contains('sidebar-open'), false);
    assert.equal(toggle.getAttribute('aria-expanded'), 'false');

    await toggle.click();
    await backdrop.dispatchEvent('click');
    assert.equal(shell.classList.contains('sidebar-open'), false);

    await toggle.click();
    await document.fire('keydown', { key: 'Escape' });
    assert.equal(shell.classList.contains('sidebar-open'), false);
});

test('base.html: плавный переход показывает индикатор загрузки по внутренней ссылке', async () => {
    const template = readTemplate('base.html');
    const script = template.match(/<script>([\s\S]*?)<\/script>/)[1];
    const document = new FakeDocument();
    document.add('appShell');
    document.add('appSidebar');
    const toggle = document.add('sidebarToggle', 'button');
    toggle.setAttribute('aria-expanded', 'false');
    document.add('sidebarClose');
    document.add('sidebarBackdrop');
    const bar = document.add('pageLoaderBar');

    const link = new FakeElement('a');
    link.setAttribute('href', '/products');
    link.href = 'http://localhost/products';
    link.target = '';
    link.closest = () => link;

    const windowListeners = {};
    const window = {
        location: { href: 'http://localhost/', origin: 'http://localhost', pathname: '/', search: '' },
        addEventListener(type, fn) {
            (windowListeners[type] || (windowListeners[type] = [])).push(fn);
        },
    };
    vm.runInNewContext(script, { document, window, URL });

    await document.fire('click', {
        target: link,
        button: 0,
        metaKey: false,
        ctrlKey: false,
        shiftKey: false,
        altKey: false,
    });
    assert.equal(document.body.classList.contains('page-leaving'), true);
    assert.equal(bar.classList.contains('is-loading'), true);

    for (const fn of windowListeners.pageshow || []) fn();
    assert.equal(document.body.classList.contains('page-leaving'), false);
    assert.equal(bar.classList.contains('is-loading'), false);
});

test('print_jobs.html: downloadCodesTxt возвращает false и показывает ошибку', async () => {
    const document = new FakeDocument();
    document.add('selectedProductId', 'input').value = 'product-1';
    document.add('firstBox', 'input').value = '1';
    document.add('lastBox', 'input').value = '2';
    document.add('templateSelect', 'select');
    document.add('markingDate', 'input');
    document.add('codesToken', 'input');
    const alerts = [];
    const ctx = evalTemplateFunctions(
        'print_jobs.html',
        [
            'detailToMessage', 'detectTemplateRequirements',
            'getSelectedTemplateRequirements', 'getBoxRange', 'downloadCodesTxt',
        ],
        {
            document,
            alert: (msg) => alerts.push(msg),
            currentTemplateId: null,
            fetch: async () => ({
                ok: false,
                status: 422,
                json: async () => ({ detail: [{ msg: 'Поле amount обязательно' }] }),
            }),
            URL: { createObjectURL: () => 'blob:url', revokeObjectURL() {} },
        },
    );

    const ok = await ctx.downloadCodesTxt();
    assert.equal(ok, false);
    assert.equal(alerts.length, 1);
    assert.ok(alerts[0].includes('Поле amount обязательно'));
    assert.equal(document.getElementById('codesToken').value, '');
});
