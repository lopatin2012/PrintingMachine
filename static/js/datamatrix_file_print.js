// static/js/datamatrix_file_print.js
// Печать DataMatrix из файла: загрузка кодов, локальное превью, тест и полная печать.
// Коды хранятся в памяти страницы и отправляются на сервер только для превью/печати.

(function () {
    'use strict';

    const app = document.getElementById('dmfApp');
    if (!app) return; // нет доступа к принтерам — страница показывает предупреждение

    let printers = [];
    try {
        printers = JSON.parse(app.dataset.printers || '[]');
    } catch (e) {
        printers = [];
    }

    const SETTINGS_STORAGE_KEY = 'datamatrix_file_print_settings_v1';

    const state = {
        codes: [],
        fileName: '',
        // sent — коды, уже отправленные на печать (тест или полный файл);
        // testCodes — из них тестовые: их можно вернуть кнопкой сброса.
        sent: new Set(),
        testCodes: new Set(),
        previewIndex: 0,
        previewToken: 0,
        previewTimer: null,
        settingsTimer: null,
        busy: false,
        jobsAutoOpened: false,
    };

    const el = {
        dropZone: document.getElementById('dmDropZone'),
        fileInput: document.getElementById('dmFileInput'),
        fileSummary: document.getElementById('dmFileSummary'),
        fileName: document.getElementById('dmFileName'),
        fileMeta: document.getElementById('dmFileMeta'),
        changeFile: document.getElementById('dmChangeFile'),
        warnings: document.getElementById('dmFileWarnings'),
        codesPeek: document.getElementById('dmCodesPeek'),
        codesList: document.getElementById('dmCodesList'),

        printer: document.getElementById('dmPrinter'),
        printerHint: document.getElementById('dmPrinterHint'),
        settingsSummary: document.getElementById('dmSettingsSummary'),
        width: document.getElementById('dmWidth'),
        height: document.getElementById('dmHeight'),
        module: document.getElementById('dmModule'),
        moduleHint: document.getElementById('dmModuleHint'),
        offsetX: document.getElementById('dmOffsetX'),
        offsetY: document.getElementById('dmOffsetY'),
        offsetXValue: document.getElementById('dmOffsetXValue'),
        offsetYValue: document.getElementById('dmOffsetYValue'),
        resetOffsets: document.getElementById('dmResetOffsets'),

        total: document.getElementById('dmTotalCount'),
        used: document.getElementById('dmUsedCount'),
        left: document.getElementById('dmLeftCount'),
        testCount: document.getElementById('dmTestCount'),
        testBtn: document.getElementById('dmTestBtn'),
        printBtn: document.getElementById('dmPrintBtn'),
        testNote: document.getElementById('dmTestNote'),
        resetTest: document.getElementById('dmResetTest'),

        previewImage: document.getElementById('dmPreviewImage'),
        previewEmpty: document.getElementById('dmPreviewEmpty'),
        previewDims: document.getElementById('dmPreviewDims'),
        previewError: document.getElementById('dmPreviewError'),
        prevCode: document.getElementById('dmPrevCode'),
        nextCode: document.getElementById('dmNextCode'),
        codeIndex: document.getElementById('dmCodeIndex'),
        codeText: document.getElementById('dmCodeText'),

        alert: document.getElementById('dmAlert'),
        jobs: document.getElementById('dmJobsList'),
        jobsSection: document.getElementById('dmJobsSection'),
        jobsCount: document.getElementById('dmJobsCount'),
    };

    // ── Утилиты ─────────────────────────────────────────────────────────────

    function escapeHtml(value) {
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function numberValue(input, fallback) {
        const value = parseFloat(String(input.value || '').replace(',', '.'));
        return Number.isFinite(value) ? value : fallback;
    }

    function clamp(value, min, max) {
        return Math.min(max, Math.max(min, value));
    }

    function setHidden(node, hidden) {
        if (!node) return;
        node.hidden = hidden;
        node.classList.toggle('hidden', hidden);
    }

    function formatCode(code) {
        return String(code || '')
            .replace(/\u001d/g, '␝')
            .replace(/[\u0000-\u001f]/g, '·');
    }

    function truncate(value, max) {
        const text = String(value || '');
        return text.length > max ? text.slice(0, max - 1) + '…' : text;
    }

    function encodingLabel(encoding) {
        const value = String(encoding || '').toLowerCase();
        if (value.indexOf('1251') !== -1) return 'Windows-1251';
        if (value.indexOf('utf-8') !== -1) return 'UTF-8';
        return encoding || '—';
    }

    function currentPrinter() {
        const option = el.printer.options[el.printer.selectedIndex];
        if (!option || !option.value) return null;
        return {
            id: option.value,
            name: option.dataset.name || option.textContent.trim(),
            dpi: parseInt(option.dataset.dpi || '203', 10) || 203,
            type: option.dataset.type || '',
        };
    }

    function getSettings() {
        return {
            width_mm: numberValue(el.width, 58),
            height_mm: numberValue(el.height, 40),
            module_dots: Math.round(numberValue(el.module, 6)),
            offset_x_mm: numberValue(el.offsetX, 0),
            offset_y_mm: numberValue(el.offsetY, 0),
        };
    }

    function settingsValid() {
        const s = getSettings();
        return s.width_mm >= 5 && s.width_mm <= 400
            && s.height_mm >= 5 && s.height_mm <= 400
            && s.module_dots >= 1 && s.module_dots <= 20;
    }

    function readSavedSettings() {
        let raw = null;
        try {
            raw = window.localStorage.getItem(SETTINGS_STORAGE_KEY);
        } catch (e) {
            return null;
        }
        if (!raw) return null;
        try {
            const data = JSON.parse(raw);
            return data && typeof data === 'object' ? data : null;
        } catch (e) {
            return null;
        }
    }

    function setSavedNumber(input, value, round) {
        const text = String(value == null ? '' : value).trim().replace(',', '.');
        if (!text) return;
        let parsed = parseFloat(text);
        if (!Number.isFinite(parsed)) return;
        if (round) parsed = Math.round(parsed);
        const min = parseFloat(input.min || '0');
        const max = parseFloat(input.max || '0');
        input.value = String(clamp(parsed, min, max));
    }

    function restoreSettings() {
        const saved = readSavedSettings();
        if (!saved) return;

        if (typeof saved.printer_id === 'string' && saved.printer_id) {
            for (let i = 0; i < el.printer.options.length; i += 1) {
                if (el.printer.options[i].value === saved.printer_id) {
                    el.printer.selectedIndex = i;
                    break;
                }
            }
        }

        setSavedNumber(el.width, saved.width_mm);
        setSavedNumber(el.height, saved.height_mm);
        setSavedNumber(el.module, saved.module_dots, true);
        setSavedNumber(el.offsetX, saved.offset_x_mm);
        setSavedNumber(el.offsetY, saved.offset_y_mm);
    }

    function inputsFilled() {
        return [el.width, el.height, el.module].every(function (input) {
            const text = String(input.value || '').trim().replace(',', '.');
            return text !== '' && Number.isFinite(parseFloat(text));
        });
    }

    function persistSettingsNow() {
        if (!inputsFilled() || !settingsValid()) return;
        const printer = currentPrinter();
        const settings = getSettings();
        const payload = {
            printer_id: printer ? printer.id : '',
            width_mm: settings.width_mm,
            height_mm: settings.height_mm,
            module_dots: settings.module_dots,
            offset_x_mm: settings.offset_x_mm,
            offset_y_mm: settings.offset_y_mm,
        };
        try {
            window.localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(payload));
        } catch (e) {
            // localStorage может быть недоступен (приватный режим/ограничения браузера).
        }
    }

    function scheduleSaveSettings() {
        clearTimeout(state.settingsTimer);
        state.settingsTimer = setTimeout(persistSettingsNow, 250);
    }

    function showAlert(message, kind) {
        if (!el.alert) return;
        if (!message) {
            setHidden(el.alert, true);
            el.alert.textContent = '';
            return;
        }
        el.alert.className = 'alert ' + (kind === 'success' ? 'success' : 'error');
        el.alert.textContent = message;
        setHidden(el.alert, false);
    }

    async function api(url, options) {
        const response = await fetch(url, options);
        let data = null;
        try {
            data = await response.json();
        } catch (e) {
            data = null;
        }
        if (!response.ok || (data && data.success === false)) {
            const message = (data && (data.error || data.detail)) || ('Ошибка запроса: ' + response.status);
            throw new Error(message);
        }
        return data || {};
    }

    // ── Статистика и состояние кнопок ───────────────────────────────────────

    function unusedIndices() {
        const result = [];
        for (let i = 0; i < state.codes.length; i += 1) {
            if (!state.sent.has(i)) result.push(i);
        }
        return result;
    }

    function firstUnusedIndex() {
        for (let i = 0; i < state.codes.length; i += 1) {
            if (!state.sent.has(i)) return i;
        }
        return -1;
    }

    function updateStats() {
        const sent = Math.min(state.sent.size, state.codes.length);
        const test = Math.min(state.testCodes.size, state.codes.length);
        const left = Math.max(0, state.codes.length - sent);
        el.total.textContent = String(state.codes.length);
        el.used.textContent = String(test);
        el.left.textContent = String(left);
        return left;
    }

    function updateButtons() {
        const ready = state.codes.length > 0 && !!currentPrinter() && settingsValid() && !state.busy;
        const left = updateStats();
        el.testBtn.disabled = !ready || left === 0;
        el.printBtn.disabled = !ready || left === 0;
        el.printBtn.textContent = left > 0
            ? '🖨️ Напечатать оставшиеся (' + left + ')'
            : '🖨️ Все коды напечатаны';

        setHidden(el.resetTest, state.testCodes.size === 0);
        if (state.testCodes.size > 0) {
            el.testNote.textContent = 'Тестовые коды (' + state.testCodes.size
                + ') исключены из полной печати.';
        } else if (state.sent.size > 0) {
            el.testNote.textContent = 'Коды отправлены на печать — повторно они не отправятся.';
        } else {
            el.testNote.textContent = 'Тестовые коды исключаются из полной печати автоматически.';
        }
    }

    function formatMm(value) {
        return String(Math.round(value * 10) / 10).replace('.', ',');
    }

    function formatOffset(value) {
        return (value > 0 ? '+' : '') + String(Math.round(value * 10) / 10).replace('.', ',');
    }

    function updateSettingsSummary() {
        if (!el.settingsSummary) return;
        const printer = currentPrinter();
        if (!printer) {
            el.settingsSummary.textContent = 'Выберите принтер и размер этикетки';
            return;
        }
        const settings = getSettings();
        const parts = [
            printer.name,
            formatMm(settings.width_mm) + ' × ' + formatMm(settings.height_mm) + ' мм',
            'модуль ' + settings.module_dots,
        ];
        if (settings.offset_x_mm !== 0 || settings.offset_y_mm !== 0) {
            parts.push('смещение ' + formatOffset(settings.offset_x_mm) + ' / '
                + formatOffset(settings.offset_y_mm) + ' мм');
        }
        el.settingsSummary.textContent = parts.join(' · ');
    }

    function updateOffsetLabels() {
        const x = numberValue(el.offsetX, 0);
        const y = numberValue(el.offsetY, 0);
        el.offsetXValue.textContent = (x > 0 ? '+' : '') + x.toFixed(1).replace('.0', '') + ' мм';
        el.offsetYValue.textContent = (y > 0 ? '+' : '') + y.toFixed(1).replace('.0', '') + ' мм';
        updateSettingsSummary();
    }

    function updateModuleHint() {
        const printer = currentPrinter();
        const module = Math.round(numberValue(el.module, 6));
        updateSettingsSummary();
        if (!printer) {
            el.moduleHint.textContent = 'Размер модуля в точках принтера';
            return;
        }
        const mm = module * 25.4 / printer.dpi;
        el.moduleHint.textContent = module + ' точек ≈ ' + mm.toFixed(2).replace('.', ',') + ' мм при ' + printer.dpi + ' dpi';
    }

    // ── Превью ──────────────────────────────────────────────────────────────

    function renderCodeCaption() {
        if (!state.codes.length) {
            el.codeIndex.textContent = 'Код —';
            el.codeText.textContent = '';
            el.prevCode.disabled = true;
            el.nextCode.disabled = true;
            return;
        }
        const index = clamp(state.previewIndex, 0, state.codes.length - 1);
        state.previewIndex = index;
        let suffix = '';
        if (state.testCodes.has(index)) suffix = ' · уже в тесте';
        else if (state.sent.has(index)) suffix = ' · отправлен на печать';
        el.codeIndex.textContent = 'Код ' + (index + 1) + ' из ' + state.codes.length + suffix;
        el.codeText.textContent = formatCode(state.codes[index]);
        el.prevCode.disabled = state.codes.length < 2;
        el.nextCode.disabled = state.codes.length < 2;
    }

    function showPreviewPlaceholder(message) {
        setHidden(el.previewImage, true);
        el.previewImage.removeAttribute('src');
        setHidden(el.previewEmpty, false);
        const text = el.previewEmpty.querySelector('p');
        if (text) text.textContent = message;
        el.previewDims.textContent = '—';
    }

    function schedulePreview() {
        renderCodeCaption();
        updateButtons();
        clearTimeout(state.previewTimer);
        state.previewTimer = setTimeout(loadPreview, 250);
    }

    async function loadPreview() {
        const printer = currentPrinter();
        if (!state.codes.length) {
            showPreviewPlaceholder('Загрузите файл с кодами');
            setHidden(el.previewError, true);
            return;
        }
        if (!printer) {
            showPreviewPlaceholder('Выберите принтер');
            setHidden(el.previewError, true);
            return;
        }
        if (!settingsValid()) {
            showPreviewPlaceholder('Проверьте размеры этикетки и модуля');
            setHidden(el.previewError, true);
            return;
        }

        const token = ++state.previewToken;
        setHidden(el.previewError, true);
        const index = clamp(state.previewIndex, 0, state.codes.length - 1);
        const payload = Object.assign({
            printer_id: printer.id,
            code: state.codes[index],
        }, getSettings());

        try {
            const data = await api('/api/datamatrix/preview', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            if (token !== state.previewToken) return;

            el.previewImage.src = data.image;
            setHidden(el.previewImage, false);
            setHidden(el.previewEmpty, true);

            const geometry = data.geometry || {};
            const settings = getSettings();
            el.previewDims.textContent = settings.width_mm + ' × ' + settings.height_mm + ' мм';
            updateModuleHint();
            if (geometry.offset_x_mm !== undefined) {
                const actualX = geometry.offset_x_mm;
                const actualY = geometry.offset_y_mm;
                if (Math.abs(actualX - settings.offset_x_mm) > 0.2
                    || Math.abs(actualY - settings.offset_y_mm) > 0.2) {
                    el.offsetXValue.textContent = (actualX > 0 ? '+' : '')
                        + actualX.toFixed(1).replace('.0', '') + ' мм';
                    el.offsetYValue.textContent = (actualY > 0 ? '+' : '')
                        + actualY.toFixed(1).replace('.0', '') + ' мм';
                    updateSettingsSummary();
                }
            }
        } catch (error) {
            if (token !== state.previewToken) return;
            showPreviewPlaceholder('Превью недоступно');
            el.previewError.textContent = error.message;
            setHidden(el.previewError, false);
        }
    }

    // ── Загрузка файла ──────────────────────────────────────────────────────

    function renderWarnings(data) {
        const messages = [];
        if (data.header_skipped) {
            messages.push('Строка-заголовок пропущена (это не код).');
        }
        if (data.invalid_count > 0) {
            const sample = (data.invalid || []).slice(0, 3).join(', ');
            messages.push('Пропущено слишком длинных/некорректных строк: '
                + data.invalid_count + (sample ? ' (' + sample + '…)' : '') + '.');
        }
        if (data.duplicates > 0) {
            messages.push('Повторяющихся кодов: ' + data.duplicates
                + ' — они будут напечатаны как отдельные этикетки.');
        }
        if (!messages.length) {
            setHidden(el.warnings, true);
            el.warnings.textContent = '';
            return;
        }
        setHidden(el.warnings, false);
        el.warnings.textContent = '';
        messages.forEach(function (message) {
            const line = document.createElement('div');
            line.className = 'dmf-warning';
            line.textContent = '⚠ ' + message;
            el.warnings.appendChild(line);
        });
    }

    function renderCodesPeek() {
        el.codesList.textContent = '';
        if (el.codesPeek) el.codesPeek.open = false;
        if (!state.codes.length) {
            setHidden(el.codesPeek, true);
            return;
        }
        setHidden(el.codesPeek, false);
        state.codes.slice(0, 5).forEach(function (code, index) {
            const item = document.createElement('li');
            const num = document.createElement('span');
            num.className = 'dmf-peek-num';
            num.textContent = String(index + 1);
            const text = document.createElement('code');
            text.textContent = truncate(formatCode(code), 90);
            item.appendChild(num);
            item.appendChild(text);
            el.codesList.appendChild(item);
        });
        if (state.codes.length > 5) {
            const item = document.createElement('li');
            item.className = 'dmf-peek-more';
            item.textContent = '… и ещё ' + (state.codes.length - 5);
            el.codesList.appendChild(item);
        }
    }

    function applyParsedFile(file, data) {
        state.codes = Array.isArray(data.codes) ? data.codes : [];
        state.fileName = data.filename || (file && file.name) || 'DataMatrix';
        state.sent.clear();
        state.testCodes.clear();
        state.previewIndex = 0;

        const meta = [];
        meta.push(state.codes.length + ' кодов');
        meta.push('кодировка: ' + encodingLabel(data.encoding));
        if (data.skipped_empty > 0) meta.push('пустых строк: ' + data.skipped_empty);
        el.fileName.textContent = state.fileName;
        el.fileMeta.textContent = meta.join(' · ');
        setHidden(el.fileSummary, false);
        setHidden(el.dropZone, true);

        renderWarnings(data);
        renderCodesPeek();
        showAlert('');
        updateStats();
        schedulePreview();
    }

    async function uploadFile(file) {
        if (!file) return;
        showAlert('');
        el.dropZone.classList.add('loading');
        state.busy = true;
        updateButtons();
        try {
            const formData = new FormData();
            formData.append('file', file);
            const data = await api('/api/datamatrix/parse', { method: 'POST', body: formData });
            applyParsedFile(file, data);
        } catch (error) {
            showAlert(error.message, 'error');
        } finally {
            state.busy = false;
            el.dropZone.classList.remove('loading');
            updateButtons();
        }
    }

    el.dropZone.addEventListener('click', function (event) {
        // Клик по самому input (в том числе программный) не должен открывать
        // диалог повторно: событие всплывает от input к dropzone.
        if (event.target === el.fileInput) return;
        el.fileInput.click();
    });
    el.dropZone.addEventListener('keydown', function (event) {
        if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            el.fileInput.click();
        }
    });
    el.changeFile.addEventListener('click', function () {
        el.fileInput.click();
    });
    el.fileInput.addEventListener('change', function () {
        const file = el.fileInput.files && el.fileInput.files[0];
        el.fileInput.value = '';
        uploadFile(file);
    });

    let dragDepth = 0;
    ['dragenter', 'dragover'].forEach(function (eventName) {
        el.dropZone.addEventListener(eventName, function (event) {
            event.preventDefault();
            event.stopPropagation();
            if (eventName === 'dragenter') dragDepth += 1;
            el.dropZone.classList.add('dragover');
        });
    });
    ['dragleave', 'drop'].forEach(function (eventName) {
        el.dropZone.addEventListener(eventName, function (event) {
            event.preventDefault();
            event.stopPropagation();
            if (eventName === 'dragleave') dragDepth = Math.max(0, dragDepth - 1);
            else dragDepth = 0;
            if (dragDepth === 0) el.dropZone.classList.remove('dragover');
        });
    });
    el.dropZone.addEventListener('drop', function (event) {
        const files = event.dataTransfer && event.dataTransfer.files;
        if (files && files.length) uploadFile(files[0]);
    });

    // ── Настройки и превью ──────────────────────────────────────────────────

    el.printer.addEventListener('change', function () {
        updateModuleHint();
        schedulePreview();
        persistSettingsNow();
    });

    [el.width, el.height, el.module].forEach(function (input) {
        input.addEventListener('input', function () {
            updateModuleHint();
            schedulePreview();
            scheduleSaveSettings();
        });
        input.addEventListener('change', function () {
            const min = parseFloat(input.min || '1');
            const max = parseFloat(input.max || '400');
            input.value = String(clamp(numberValue(input, min), min, max));
            updateModuleHint();
            schedulePreview();
            persistSettingsNow();
        });
    });

    function onOffsetInput() {
        updateOffsetLabels();
        schedulePreview();
        scheduleSaveSettings();
    }
    el.offsetX.addEventListener('input', onOffsetInput);
    el.offsetY.addEventListener('input', onOffsetInput);
    [el.offsetX, el.offsetY].forEach(function (input) {
        input.addEventListener('change', function () {
            updateOffsetLabels();
            persistSettingsNow();
        });
    });

    document.querySelectorAll('.dmf-nudge').forEach(function (button) {
        button.addEventListener('click', function () {
            const axis = button.dataset.axis;
            const delta = parseFloat(button.dataset.delta || '0');
            const input = axis === 'x' ? el.offsetX : el.offsetY;
            const min = parseFloat(input.min || '-30');
            const max = parseFloat(input.max || '30');
            input.value = String(clamp(numberValue(input, 0) + delta, min, max));
            onOffsetInput();
            persistSettingsNow();
        });
    });

    el.resetOffsets.addEventListener('click', function () {
        el.offsetX.value = '0';
        el.offsetY.value = '0';
        onOffsetInput();
        persistSettingsNow();
    });

    el.prevCode.addEventListener('click', function () {
        if (!state.codes.length) return;
        state.previewIndex = (state.previewIndex - 1 + state.codes.length) % state.codes.length;
        schedulePreview();
    });
    el.nextCode.addEventListener('click', function () {
        if (!state.codes.length) return;
        state.previewIndex = (state.previewIndex + 1) % state.codes.length;
        schedulePreview();
    });

    // ── Печать ──────────────────────────────────────────────────────────────

    async function startPrint(indices, isTest) {
        if (!indices.length) {
            showAlert('Нет кодов для печати.', 'error');
            return;
        }
        const printer = currentPrinter();
        if (!printer) {
            showAlert('Выберите принтер.', 'error');
            return;
        }
        if (!settingsValid()) {
            showAlert('Проверьте размеры этикетки и модуля.', 'error');
            return;
        }

        const question = isTest
            ? 'Напечатать ' + indices.length + ' тестовых этикеток на «' + printer.name + '»?\n\n'
              + 'Эти коды будут исключены из полной печати.'
            : 'Напечатать ' + indices.length + ' этикеток на «' + printer.name + '»?\n\n'
              + 'Если позиционирование ещё не проверено, сначала сделайте тестовую печать.';
        if (!window.confirm(question)) return;

        state.busy = true;
        updateButtons();
        const button = isTest ? el.testBtn : el.printBtn;
        button.textContent = 'Отправка в очередь…';

        try {
            const payload = Object.assign({
                printer_id: printer.id,
                codes: indices.map(function (index) { return state.codes[index]; }),
                file_name: state.fileName,
                test: isTest,
            }, getSettings());

            const data = await api('/api/datamatrix/print', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });

            indices.forEach(function (index) { state.sent.add(index); });
            if (isTest) {
                indices.forEach(function (index) { state.testCodes.add(index); });
                const next = firstUnusedIndex();
                if (next !== -1) state.previewIndex = next;
                schedulePreview();
                showAlert('Тестовая печать запущена: ' + data.codes_count
                    + ' эт. Эти коды исключены из полной печати.', 'success');
            } else {
                schedulePreview();
                showAlert('Печать запущена: ' + data.codes_count + ' эт. на «'
                    + data.printer_name + '». Прогресс — в списке заданий ниже.', 'success');
            }
            if (el.jobsSection) {
                el.jobsSection.open = true;
                state.jobsAutoOpened = true;
            }
            refreshJobs();
        } catch (error) {
            showAlert(error.message, 'error');
        } finally {
            state.busy = false;
            updateButtons();
        }
    }

    el.testBtn.addEventListener('click', function () {
        const count = clamp(Math.round(numberValue(el.testCount, 2)), 1, 20);
        el.testCount.value = String(count);
        startPrint(unusedIndices().slice(0, count), true);
    });

    el.printBtn.addEventListener('click', function () {
        startPrint(unusedIndices(), false);
    });

    el.resetTest.addEventListener('click', function () {
        if (!state.testCodes.size) return;
        if (!window.confirm('Вернуть тестовые коды в общую печать?')) return;
        state.testCodes.forEach(function (index) { state.sent.delete(index); });
        state.testCodes.clear();
        state.previewIndex = firstUnusedIndex();
        if (state.previewIndex === -1) state.previewIndex = 0;
        schedulePreview();
        showAlert('Тестовые коды возвращены в общую печать.', 'success');
    });

    // ── Последние задания ───────────────────────────────────────────────────

    function statusEmoji(status) {
        return {
            pending: '⏳',
            processing: '⚙️',
            completed: '✅',
            failed: '❌',
            cancelled: '⏸️',
        }[status] || '?';
    }

    function renderJobs(jobs) {
        if (!el.jobs) return;
        if (el.jobsCount) el.jobsCount.textContent = String(jobs.length);
        if (!jobs.length) {
            el.jobs.innerHTML = '<div class="dmf-jobs-empty">Заданий пока нет — запустите тестовую или полную печать.</div>';
            return;
        }

        const hasActive = jobs.some(function (job) {
            return job.status === 'pending' || job.status === 'processing';
        });
        if (hasActive && !state.jobsAutoOpened && el.jobsSection) {
            el.jobsSection.open = true;
            state.jobsAutoOpened = true;
        }

        el.jobs.innerHTML = jobs.slice(0, 8).map(function (job) {
            const status = job.status || 'pending';
            const stop = (status === 'pending' || status === 'processing')
                ? '<button class="btn-stop-job" onclick="stopDmJob(\'' + escapeHtml(job.id) + '\', this)">⏹ Стоп</button>'
                : '';
            const first = job.first_box || '';
            const last = job.last_box || '';
            const range = first && last ? first + '–' + last : '—';
            const product = job.product_name || 'Печать из файла';
            const batch = job.batch_number || '—';

            let extra = '';
            if (status === 'processing' || status === 'pending') {
                const total = job.boxes_count || 0;
                const printed = job.printed_count || 0;
                const percent = total > 0 ? Math.min(100, Math.round(printed / total * 100)) : 0;
                extra = '<div class="compact-job-progress">'
                    + '<div class="progress-bar"><div class="progress-fill" style="width:' + percent + '%"></div></div>'
                    + '<span class="progress-text">' + printed + '/' + total + '</span>'
                    + '</div>';
            } else if (status === 'completed') {
                extra = '<div class="compact-job-completed">✅ ' + (job.boxes_count || 0) + '/'
                    + (job.boxes_count || 0) + '</div>';
            } else if (status === 'failed') {
                extra = '<div class="compact-job-error" title="' + escapeHtml(job.error_message || '') + '">'
                    + '❌ ' + escapeHtml(truncate(job.error_message || 'Ошибка печати', 160)) + '</div>';
            } else if (status === 'cancelled') {
                extra = '<div class="compact-job-error">⏸️ Остановлено</div>';
            }

            const created = job.created_at
                ? new Date(job.created_at).toLocaleString('ru-RU', {
                    day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit',
                })
                : '—';

            return '<div class="compact-job-card" data-job-id="' + escapeHtml(job.id) + '">'
                + '<div class="compact-job-main">'
                + '<div class="compact-job-status ' + escapeHtml(status) + '">' + statusEmoji(status) + '</div>'
                + '<div class="compact-job-info">'
                + '<div class="compact-job-product" title="' + escapeHtml(product) + '">' + escapeHtml(product) + '</div>'
                + '<div class="compact-job-meta">'
                + '<span class="compact-job-batch">Партия: ' + escapeHtml(batch) + '</span>'
                + '<span class="compact-job-boxes">' + range + ' (' + (job.boxes_count || 0) + ')</span>'
                + '</div>'
                + '</div>'
                + '<div class="compact-job-time">' + escapeHtml(created) + '</div>'
                + stop
                + '</div>'
                + extra
                + '</div>';
        }).join('');
    }

    async function refreshJobs() {
        try {
            const data = await api('/api/printing/jobs/user');
            renderJobs(Array.isArray(data.jobs) ? data.jobs : []);
        } catch (error) {
            // Тихо: список заданий вспомогательный, печать от него не зависит.
        }
    }

    window.stopDmJob = async function (jobId, button) {
        if (!window.confirm('Остановить печать? Текущая этикетка будет напечатана до конца.')) return;
        button.disabled = true;
        const previousText = button.textContent;
        button.textContent = 'Остановка…';
        try {
            const data = await api('/api/printing/jobs/' + encodeURIComponent(jobId) + '/stop', {
                method: 'POST',
            });
            if (data && data.success === false) {
                throw new Error(data.message || 'Не удалось остановить задание');
            }
            button.textContent = '⏸️ Остановлено';
            refreshJobs();
        } catch (error) {
            showAlert(error.message, 'error');
            button.disabled = false;
            button.textContent = previousText;
        }
    };

    // ── Инициализация ───────────────────────────────────────────────────────

    restoreSettings();
    if (!el.printer.value && el.printer.options.length === 2) {
        el.printer.selectedIndex = 1; // единственный принтер — выбрать сразу
    }
    updateOffsetLabels();
    updateModuleHint();
    updateButtons();
    renderCodeCaption();
    showPreviewPlaceholder(currentPrinter()
        ? 'Загрузите файл с кодами'
        : 'Загрузите файл и выберите принтер');
    window.addEventListener('pagehide', persistSettingsNow);
    refreshJobs();
    setInterval(function () {
        if (!document.hidden) refreshJobs();
    }, 4000);
}());
