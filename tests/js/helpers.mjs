// tests/js/helpers.mjs
// Извлечение отдельных JS-функций из HTML-шаблонов для юнит-тестов.

import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');

export function readTemplate(name) {
    return fs.readFileSync(path.join(ROOT, 'templates', name), 'utf8');
}

/** Достать исходник функции по имени (с учётом вложенных скобок). */
export function extractFunction(source, name) {
    let start = source.indexOf(`function ${name}(`);
    if (start === -1) throw new Error(`function ${name} not found`);
    if (source.slice(start - 6, start) === 'async ') start -= 6;
    const braceStart = source.indexOf('{', start);
    let depth = 0;
    let quote = null;
    let prevSig = '';
    let prevWord = '';
    const regexAllowAfter = new Set([
        '', '(', '[', '{', ',', ';', ':', '=', '!', '&', '|', '?',
        '+', '-', '*', '%', '<', '>', '~', '^',
    ]);
    for (let i = braceStart; i < source.length; i += 1) {
        const ch = source[i];
        if (quote) {
            if (ch === '\\') { i += 1; continue; }
            if (ch === quote) quote = null;
            continue;
        }
        if (ch === '/' && source[i + 1] === '/') {
            i = source.indexOf('\n', i);
            if (i === -1) break;
            continue;
        }
        if (ch === '/' && source[i + 1] === '*') {
            i = source.indexOf('*/', i + 2);
            if (i === -1) break;
            i += 1;
            continue;
        }
        if (ch === '/' && (regexAllowAfter.has(prevSig) || ['return', 'typeof', 'case'].includes(prevWord))) {
            i += 1;
            let inClass = false;
            while (i < source.length) {
                const rc = source[i];
                if (rc === '\\') { i += 2; continue; }
                if (rc === '[') inClass = true;
                else if (rc === ']') inClass = false;
                else if (rc === '/' && !inClass) break;
                i += 1;
            }
            prevSig = '/';
            prevWord = '';
            continue;
        }
        if (ch === '"' || ch === "'" || ch === '`') {
            quote = ch;
            prevSig = ch;
            prevWord = '';
            continue;
        }
        if (ch === '{') depth += 1;
        else if (ch === '}') {
            depth -= 1;
            if (depth === 0) {
                return source.slice(start, i + 1);
            }
        }
        if (/[A-Za-z0-9_$]/.test(ch)) {
            prevWord += ch;
            prevSig = ch;
            if (prevWord.length > 20) prevWord = prevWord.slice(-20);
        } else if (!/\s/.test(ch)) {
            prevWord = '';
            prevSig = ch;
        }
    }
    throw new Error(`unclosed function ${name}`);
}

export function evalTemplateFunctions(templateName, names, context = {}) {
    const source = readTemplate(templateName);
    const code = names.map((name) => extractFunction(source, name)).join('\n');
    const ctx = Object.assign({
        console: { log() {}, warn() {}, error() {} },
        URLSearchParams,
    }, context);
    vm.createContext(ctx);
    vm.runInContext(code, ctx, { filename: `${templateName}#extracted` });
    return ctx;
}
