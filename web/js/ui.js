// Small DOM toolkit: element builder, dialogs, menus, toasts, icons.

export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") Object.assign(el.style, v);
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== "list") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}

const PATHS = {
  open: "M2 13V3.5h4l1.5 2H14V13z",
  save: "M8 2v7.5M5 6.8l3 3 3-3M2.5 11v2.5h11V11",
  undo: "M5.5 3 2.5 6l3 3M2.5 6H10a3.5 3.5 0 0 1 0 7H6",
  redo: "m10.5 3 3 3-3 3M13.5 6H6a3.5 3.5 0 0 0 0 7h4",
  find: "M7 2.5a4.5 4.5 0 1 1 0 9 4.5 4.5 0 0 1 0-9M10.3 10.3l3.5 3.5",
  sidebar: "M2 3h12v10H2zM6 3v10",
  zoomin: "M8 3v10M3 8h10",
  zoomout: "M3 8h10",
  fitwidth: "M2 3v10M14 3v10M4.5 8h7M6.5 6l-2 2 2 2M9.5 6l2 2-2 2",
  fitpage: "M4 2h8v12H4zM6.5 5.5 8 4l1.5 1.5M6.5 10.5 8 12l1.5-1.5M8 4v8",
  select: "m4 2 8.5 6.7-4 .5 2.2 4-1.7.9-2.2-4L4 13z",
  edit: "M2.5 4V2.5h7V4M6 2.5v9M4.5 11.5h3M9 13.5l.4-1.8 3.4-3.4 1.4 1.4-3.4 3.4z",
  highlight: "m9.5 2.5 4 4-5.5 5H5l-.8-.8V8zM2 14h12",
  underline: "M4.5 2.5V7a3.5 3.5 0 0 0 7 0V2.5M3 13.5h10",
  strikeout: "M11 4.5C10.500 3 9.300 2.500 8 2.500c-3.500 0-4 3.500-1.500 4.700M2.500 8h11M5 11c.5 1.700 1.700 2.500 3 2.500 3 0 4-2.200 3-4",
  ink: "M2.500 13.500l.8-3.300 7.500-7.500 2.500 2.500-7.500 7.500zM9.300 4.200l2.500 2.500",
  rect: "M2.500 3.500h11v9h-11z",
  ellipse: "M8 3.500c3.300 0 5.800 2 5.800 4.500S11.300 12.500 8 12.500 2.200 10.500 2.200 8 4.700 3.500 8 3.500",
  line: "M3 13 13 3",
  arrow: "M3 13 13 3M7 3h6v6",
  textbox: "M2.500 2.500h11v11h-11zM5.500 6V5h5v1M8 5v6",
  note: "M2.500 3h11v8H8l-3 2.500V11H2.500zM5 6h6M5 8.300h4",
  redact: "M2.500 3h11M2.500 13h11M2.500 6.200h11v3.600h-11z",
  sign: "M2 11c2-6 4-8.500 5-7.500s-2 6-2.500 7.500c1.500-2.500 3-3.500 3.500-3s-.5 2 .3 2.300C9.500 10.700 10.500 8.500 11.500 9s.5 1.300 2.500 1M2 13.800h12",
  image: "M2 3h12v10H2zM2 11l3.500-3.500L8.500 10.500l2-2L14 12M10.500 6h.01",
  ocr: "M2 5V2.500h2.500M11.500 2.500H14V5M14 11v2.500h-2.500M4.500 13.500H2V11M5 5.500h6M8 5.500V11",
  close: "m4 4 8 8M12 4l-8 8",
  up: "m4 10 4-4 4 4",
  down: "m4 6 4 4 4-4",
  rotateleft: "M3 3v3.500h3.500M3.300 6.500a5 5 0 1 1-.2 3",
  rotateright: "M13 3v3.500H9.500M12.700 6.500a5 5 0 1 0 .2 3",
  trash: "M3 4.500h10M6 4.500v-2h4v2M4.500 4.500l.5 9h6l.5-9",
  plus: "M8 3v10M3 8h10",
};

export function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 16 16");
  s.setAttribute("class", "icon");
  s.setAttribute("aria-hidden", "true");
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
  p.setAttribute("d", PATHS[name]);
  s.append(p);
  return s;
}

// ---- toasts ---------------------------------------------------------------------

let toastTimer;
export function toast(message, { error = false, ms = error ? 9000 : 5000 } = {}) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.classList.toggle("error", error);
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, ms);
}
document.getElementById("toast").addEventListener("click", (e) => { e.currentTarget.hidden = true; });

// ---- dialogs --------------------------------------------------------------------

/**
 * Show a modal dialog; resolves to true (OK) or false (cancelled).
 * `check` may return (a promise of) an error message, which keeps the dialog open.
 */
export function dialog({ title, body, ok = "OK", cancel = "Cancel", check, danger = false, wide = false }) {
  return new Promise((resolve) => {
    const error = h("p", { class: "dialog-error", role: "alert", hidden: true });
    const okButton = ok && h("button", { type: "submit", class: danger ? "danger" : "primary" }, ok);
    const form = h("form", { method: "dialog" },
      h("h2", {}, title),
      h("div", { class: "dialog-body" }, body),
      error,
      h("div", { class: "dialog-buttons" },
        cancel && h("button", { type: "button", onclick: () => finish(false) }, cancel), okButton));
    const el = h("dialog", { class: wide ? "wide" : "" }, form);
    let done = false;
    function finish(result) {
      if (done) return;
      done = true;
      el.close();
      el.remove();
      resolve(result);
    }
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      let problem = null;
      if (check) {
        okButton.disabled = true;
        try { problem = await check(); } catch (err) { problem = err.message; }
        okButton.disabled = false;
      }
      error.textContent = problem ?? "";
      error.hidden = !problem;
      if (!problem) finish(true);
    });
    el.addEventListener("cancel", (e) => { e.preventDefault(); finish(false); });
    el.addEventListener("dialog-close", () => finish(false));
    document.body.append(el);
    el.showModal();
    (el.querySelector("[autofocus]") ?? el.querySelector(".dialog-body input, .dialog-body textarea") ?? okButton)?.focus();
  });
}

export const confirmBox = (title, message, ok, danger = false) =>
  dialog({ title, body: h("p", {}, message), ok, danger });

export async function ask(title, label, value = "", { multiline = false, password = false, ok = "OK", required } = {}) {
  const input = multiline ? h("textarea", { rows: 5, value }) : h("input", { type: password ? "password" : "text", value });
  if (multiline) {
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) input.form.requestSubmit();
    });
  }
  const yes = await dialog({
    title, body: h("label", { class: "field" }, label, input), ok,
    check: () => (required && !input.value.trim() ? required : null),
  });
  return yes ? input.value : null;
}

/** Progress box. `run({update, onCancel})` does the work; Cancel calls the given handler. */
export async function progressBox(title, run) {
  const bar = h("progress", { max: 1 });
  const text = h("p", {}, "Starting…");
  let cancelled = false;
  let cancelFn = () => {};
  const box = dialog({ title, body: [text, bar], ok: null });
  const el = [...document.querySelectorAll("dialog")].at(-1);
  box.then(() => { if (!settled) { cancelled = true; cancelFn(); } });
  let settled = false;
  try {
    const result = await run({
      update(fraction, message) {
        if (fraction !== null) bar.value = fraction;
        if (message) text.textContent = message;
      },
      onCancel(fn) { cancelFn = fn; if (cancelled) fn(); },
      get cancelled() { return cancelled; },
    });
    return cancelled ? null : result;
  } catch (e) {
    if (cancelled) return null;
    throw e;
  } finally {
    settled = true;
    el.dispatchEvent(new Event("dialog-close"));
  }
}

// ---- menus ----------------------------------------------------------------------

let openMenu = null;
export function closeMenu() {
  openMenu?.close();
}

/**
 * items: {label, run, key?, disabled?, checked?, items? (submenu), swatch?} or "-" for a line.
 * `at`: {x, y} or an element to hang under.
 */
export function showMenu(items, at, { onclose, onside } = {}) {
  closeMenu();
  const previous = document.activeElement;
  const levels = [];

  function level(list, place) {
    const el = h("div", { class: "menu", role: "menu" });
    const tidy = list.filter((it, i) => it && !(it === "-" && (i === 0 || list[i - 1] === "-" || i === list.length - 1)));
    for (const it of tidy) {
      if (it === "-") { el.append(h("hr")); continue; }
      const button = h("button", {
        type: "button", role: it.checked === undefined ? "menuitem" : "menuitemcheckbox", disabled: it.disabled, tabIndex: -1,
        "aria-checked": it.checked === undefined ? undefined : String(it.checked),
        "aria-haspopup": it.items ? "menu" : undefined,
      },
      h("span", { class: "check" }, it.swatch ? h("i", { class: "swatch", style: { background: it.swatch } }) : it.checked ? "✓" : ""),
      h("span", { class: "label" }, it.label), h("kbd", {}, it.items ? "›" : it.key ?? ""));
      const openSub = () => {
        while (levels.at(-1) !== el) levels.pop().remove();
        const r = button.getBoundingClientRect();
        return level(it.items, { x: r.right - 2, y: r.top - 5, flipX: r.left + 2 });
      };
      button.addEventListener("pointerenter", () => {
        button.focus();
        if (it.items) openSub();
        else while (levels.at(-1) !== el) levels.pop().remove();
      });
      button.addEventListener("click", () => {
        if (it.items) return openSub().querySelector("button:enabled")?.focus();
        close();
        it.run();
      });
      button.openSub = it.items && openSub;
      el.append(button);
    }
    document.body.append(el);
    levels.push(el);
    const { width, height } = el.getBoundingClientRect();
    let { x, y } = place;
    if (x + width > innerWidth - 4) x = Math.max(4, (place.flipX ?? innerWidth - 4) - width);
    if (y + height > innerHeight - 4) y = Math.max(4, innerHeight - 4 - height);
    el.style.left = `${x}px`;
    el.style.top = `${y}px`;
    return el;
  }

  function keys(e) {
    const el = levels.at(-1);
    const buttons = [...el.querySelectorAll("button:enabled")];
    const i = buttons.indexOf(document.activeElement);
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (step) buttons.at((i + step + (i < 0 && step < 0 ? 1 : 0)) % buttons.length)?.focus();
    else if (e.key === "Escape") { if (levels.length > 1) { levels.pop().remove(); } else close(); }
    else if (e.key === "ArrowLeft" && levels.length > 1) levels.pop().remove();
    else if (e.key === "ArrowRight" && buttons[i]?.openSub) buttons[i].openSub().querySelector("button:enabled")?.focus();
    else if ((e.key === "ArrowLeft" || e.key === "ArrowRight") && onside) onside(e.key === "ArrowRight" ? 1 : -1);
    else if (e.key === "Enter" || e.key === " ") buttons[i]?.click();
    else if (e.key === "Tab") close();
    e.preventDefault();
    e.stopPropagation();
  }
  function outside(e) {
    if (!levels.some((l) => l.contains(e.target))) close();
  }
  function close() {
    if (openMenu !== self) return;
    openMenu = null;
    for (const l of levels) l.remove();
    removeEventListener("keydown", keys, true);
    removeEventListener("pointerdown", outside, true);
    removeEventListener("blur", close);
    if (previous?.isConnected) previous.focus({ preventScroll: true });
    onclose?.();
  }
  const self = { close };
  openMenu = self;
  const r = at instanceof Element ? at.getBoundingClientRect() : null;
  level(items, r ? { x: r.left, y: r.bottom + 2 } : at).querySelector("button:enabled")?.focus();
  addEventListener("keydown", keys, true);
  addEventListener("pointerdown", outside, true);
  addEventListener("blur", close);
}

export const hex = (rgb) => "#" + rgb.map((c) => Math.round(c * 255).toString(16).padStart(2, "0")).join("");
export const unhex = (s) => [1, 3, 5].map((i) => parseInt(s.slice(i, i + 2), 16) / 255);
export const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
