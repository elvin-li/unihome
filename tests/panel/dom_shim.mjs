// Minimal DOM stand-ins so the panel module loads in Node (no rendering).
globalThis.HTMLElement = class { attachShadow() { this.shadowRoot = { addEventListener() {}, querySelector() { return null; }, activeElement: null }; return this.shadowRoot; } dispatchEvent() {} };
globalThis.customElements = { get: () => undefined, define() {} };
globalThis.requestAnimationFrame = () => 0;
globalThis.window = { confirm: () => true, open() {}, scrollTo() {} };
