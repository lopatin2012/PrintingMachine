// tests/js/dom_stub.mjs
// Минимальный DOM-стаб для тестов фронтенд-скриптов в Node (без jsdom).

export class FakeClassList {
    constructor() {
        this._set = new Set();
    }
    add(...names) { names.forEach((n) => n && this._set.add(n)); }
    remove(...names) { names.forEach((n) => this._set.delete(n)); }
    contains(name) { return this._set.has(name); }
    toggle(name, force) {
        if (force === undefined) {
            if (this._set.has(name)) { this._set.delete(name); return false; }
            this._set.add(name);
            return true;
        }
        if (force) { this._set.add(name); return true; }
        this._set.delete(name);
        return false;
    }
}

export class FakeTextNode {
    constructor(text) {
        this.textContent = String(text);
        this.children = [];
    }
}

export class FakeElement {
    constructor(tag = 'div', id = '') {
        this.tagName = String(tag).toUpperCase();
        this.id = id;
        this.className = '';
        this.classList = new FakeClassList();
        this.style = {};
        this.dataset = {};
        this.attributes = {};
        this.children = [];
        this.listeners = {};
        this.value = '';
        this.hidden = false;
        this.disabled = false;
        this.checked = false;
        this.files = null;
        this.options = [];
        this.selectedIndex = 0;
        this.min = '';
        this.max = '';
        this.textContent = '';
        this.innerHTML = '';
        this.parentElement = null;
        this.focused = false;
        this.clicked = 0;
        this.submitted = 0;
        this._querySelectorMap = {};
    }

    get options() { return this._options || (this._options = []); }
    set options(v) { this._options = v; }

    appendChild(child) {
        if (child && typeof child === 'object') {
            child.parentElement = this;
        }
        this.children.push(child);
        return child;
    }

    removeChild(child) {
        const idx = this.children.indexOf(child);
        if (idx !== -1) this.children.splice(idx, 1);
        return child;
    }

    addEventListener(type, fn) {
        (this.listeners[type] || (this.listeners[type] = [])).push(fn);
    }

    async dispatchEvent(type, props = {}) {
        const event = Object.assign({
            type,
            target: this,
            currentTarget: this,
            defaultPrevented: false,
            preventDefault() { this.defaultPrevented = true; },
            stopPropagation() { this.stopped = true; },
        }, props);
        const handlers = this.listeners[type] || [];
        const results = [];
        for (const fn of handlers) {
            results.push(fn.call(this, event));
        }
        await Promise.all(results.map((r) => Promise.resolve(r)));
        return event;
    }

    click() {
        this.clicked += 1;
        return this.dispatchEvent('click');
    }

    submit() { this.submitted += 1; }
    focus() { this.focused = true; }
    blur() { this.focused = false; }

    setAttribute(name, value) {
        this.attributes[name] = String(value);
        if (name === 'id') this.id = String(value);
        if (name === 'class') this.className = String(value);
    }
    getAttribute(name) { return this.attributes[name] ?? null; }
    removeAttribute(name) {
        delete this.attributes[name];
        if (name === 'src') this.src = '';
    }

    querySelector(selector) {
        if (Object.prototype.hasOwnProperty.call(this._querySelectorMap, selector)) {
            return this._querySelectorMap[selector];
        }
        return null;
    }
    querySelectorAll() { return []; }
    closest() { return null; }
    getBoundingClientRect() { return { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
}

export class FakeDocument {
    constructor() {
        this._elements = new Map();
        this._queryMap = {};
        this._queryAllMap = {};
        this._listeners = {};
        this.hidden = false;
        this.body = new FakeElement('body');
    }

    add(id, tag = 'div') {
        const el = new FakeElement(tag, id);
        this._elements.set(id, el);
        return el;
    }

    getElementById(id) {
        return this._elements.get(id) || null;
    }

    querySelector(selector) {
        return this._queryMap[selector] ?? null;
    }

    querySelectorAll(selector) {
        return this._queryAllMap[selector] || [];
    }

    createElement(tag) {
        return new FakeElement(tag);
    }

    createTextNode(text) {
        return new FakeTextNode(text);
    }

    addEventListener(type, fn) {
        (this._listeners[type] || (this._listeners[type] = [])).push(fn);
    }

    async fire(type, props = {}) {
        const event = Object.assign({ type, preventDefault() {} }, props);
        for (const fn of (this._listeners[type] || [])) {
            await fn(event);
        }
        return event;
    }
}

export function makeLocalStorage(initial = {}) {
    const data = new Map(Object.entries(initial));
    return {
        getItem(key) { return data.has(key) ? data.get(key) : null; },
        setItem(key, value) { data.set(String(key), String(value)); },
        removeItem(key) { data.delete(key); },
        clear() { data.clear(); },
        dump() { return Object.fromEntries(data.entries()); },
    };
}
