// Minimal DOM stand-ins so the panel module loads in Node (no rendering).
globalThis.HTMLElement = class { attachShadow() { this.shadowRoot = { addEventListener() {}, removeEventListener() {}, querySelector() { return null; }, querySelectorAll() { return []; }, activeElement: null }; return this.shadowRoot; } dispatchEvent() {} };
globalThis.customElements = { get: () => undefined, define() {} };
globalThis.requestAnimationFrame = () => 0;
globalThis.cancelAnimationFrame = () => {};
globalThis.window = { confirm: () => true, open() {}, scrollTo() {}, addEventListener() {}, removeEventListener() {}, scrollX: 0, scrollY: 0 };
