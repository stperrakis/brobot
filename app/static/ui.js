"use strict";
// Small helpers. Text from emails is only ever added as text, never as HTML.

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "css") Object.assign(node.style, value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node && key !== "list") node[key] = value; // an input's list is read-only
    else node.setAttribute(key, value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

class ApiError extends Error {
  constructor(status, detail) {
    const text = typeof detail === "string" ? detail
      : detail?.message ?? (Array.isArray(detail)
        ? detail.map((d) => `${d.loc?.at(-1)}: ${d.msg}`).join("; ") : `Error ${status}`);
    super(text);
    this.status = status;
    this.detail = detail;
  }
}

// Calendar periods, forgotten after every change. An answer from before a change is not kept.
const rangeCache = new Map();
let dataVersion = 0;
function forgetRanges() {
  rangeCache.clear();
  dataVersion += 1;
}

async function api(path, method = "GET", body) {
  if (method !== "GET") forgetRanges();
  let response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: { "X-Requested-With": "brobot",
        ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "The assistant cannot be reached");
  }
  const data = await response.json().catch(() => null);
  if (method !== "GET") forgetRanges();
  if (response.status === 401 && path !== "/login") showLogin();
  if (!response.ok) throw new ApiError(response.status, data?.detail);
  return data;
}

let toastTimer;
function toast(message) {
  const box = document.getElementById("toast");
  box.textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.textContent = ""; }, 6000);
}

// A button that is disabled while its action runs, and reports errors.
function button(label, action, className = "") {
  return el("button", { type: "button", className, onclick: async (event) => {
    const target = event.currentTarget;
    target.disabled = true;
    try { await action(); } catch (error) { toast(error.message); }
    target.disabled = false;
  } }, label);
}

function openDialog(title, ...content) {
  const dialog = document.getElementById("dialog");
  dialog.replaceChildren(el("h2", {}, title), ...content);
  dialog.showModal();
  return dialog;
}
const closeDialog = () => document.getElementById("dialog").close();

function confirmDialog(title, text, actions) {
  openDialog(title, el("p", {}, text), el("div", { className: "row actions" },
    actions.map(([label, action, className]) =>
      button(label, async () => { await action(); closeDialog(); }, className)),
    button("Cancel", closeDialog)));
}

let timeZone = "Europe/Paris"; // replaced by the configured one at startup
function when(iso, allDay = false) {
  if (!iso) return "never";
  return new Intl.DateTimeFormat("en-GB", { timeZone, weekday: "short", day: "numeric",
    month: "short", year: "numeric",
    ...(allDay ? {} : { hour: "2-digit", minute: "2-digit" }) }).format(new Date(iso));
}
// Calendar times arrive as local time and are shown unchanged.
function localWhen(item) {
  const show = (text) => new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short",
    day: "numeric", month: "short", year: "numeric",
    ...(item.all_day ? {} : { hour: "2-digit", minute: "2-digit" }) })
    .format(new Date(item.all_day ? text : `${text}Z`));
  if (item.start === item.end) return show(item.start);
  if (!item.all_day && item.start.slice(0, 10) === item.end.slice(0, 10))
    return `${show(item.start)} – ${item.end.slice(11)}`;
  return `${show(item.start)} – ${show(item.end)}`;
}
const label = (value) => value.replaceAll("_", " ").toLowerCase();
const empty = (text) => el("p", { className: "muted" }, text);
