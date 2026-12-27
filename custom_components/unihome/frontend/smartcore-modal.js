import { esc as _esc } from "./i18n.js";

export async function _confirmModal(panel, { title, body, okLabel, cancelLabel }) {
  const sr = panel?.shadowRoot;
  if (
    !sr
    || typeof sr.appendChild !== "function"
    || typeof document === "undefined"
    || typeof document.createElement !== "function"
  ) {
    return typeof window !== "undefined" && typeof window.confirm === "function"
      ? !!window.confirm(`${title}\n\n${body}`)
      : false;
  }
  const prev = sr.querySelector?.("dialog.sc-dlg");
  if (prev) {
    try { prev.close?.("cancel"); } catch { /* ignore already-closed dialog */ }
    prev.remove?.();
  }
  const dlg = document.createElement("dialog");
  dlg.className = "sc-dlg";
  dlg.setAttribute("aria-labelledby", "sc-dlg-title");
  dlg.innerHTML = `<h3 id="sc-dlg-title">${_esc(title)}</h3>
    <p>${_esc(body)}</p>
    <form method="dialog" class="sc-dlg-acts">
      <button value="cancel" class="btn sm" autofocus>${_esc(cancelLabel)}</button>
      <button value="confirm" class="btn sm pri">${_esc(okLabel)}</button>
    </form>`;
  if (typeof dlg.showModal !== "function") {
    return typeof window !== "undefined" && typeof window.confirm === "function"
      ? !!window.confirm(`${title}\n\n${body}`)
      : false;
  }
  sr.appendChild(dlg);
  return await new Promise((resolve) => {
    dlg.addEventListener(
      "close",
      () => {
        const rv = dlg.returnValue;
        dlg.returnValue = "";
        dlg.remove?.();
        resolve(rv === "confirm");
      },
      { once: true },
    );
    try {
      dlg.showModal();
    } catch {
      dlg.remove?.();
      resolve(
        typeof window !== "undefined" && typeof window.confirm === "function"
          ? !!window.confirm(`${title}\n\n${body}`)
          : false,
      );
    }
  });
}

