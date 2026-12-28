"use strict";
// The to-do list in the side bar, with a tab for each period.
const TODO_DAYS = 3;
const TODO_TABS = { today: ["Today", "Nothing for today."],
  soon: [`Next ${TODO_DAYS} days`, `Nothing for the next ${TODO_DAYS} days.`],
  later: ["Later", "Nothing later or without a date."] };
const UNDO_MS = 15000;
const savedTab = localStorage.getItem("todo-tab");
let todoTab = savedTab in TODO_TABS ? savedTab : "today";
let todoItems = [];
let todoRequest = 0;
const todoFinished = new Map(); // shown for a moment longer, so that a wrong click can be undone

const todoKey = (item) => `${item.task_id}-${item.deadline_id}`;
function todoPeriod(item) {
  if (item.day && item.day <= today()) return "today"; // also what is overdue
  return item.day && item.day <= addDays(today(), TODO_DAYS) ? "soon" : "later";
}

// In the order of the server, so that a finished item stays where it was.
const todoOrder = (item) => `${item.day ?? "9999"} ${item.time ?? "24"}`;
const compareTodo = (a, b) => todoOrder(a).localeCompare(todoOrder(b))
  || (b.task_id ?? 0) - (a.task_id ?? 0) || (b.deadline_id ?? 0) - (a.deadline_id ?? 0);

function forgetFinished(key) {
  clearTimeout(todoFinished.get(key)?.timer);
  todoFinished.delete(key);
}

// The list, and the page next to it, which may show the same deadline.
async function showTodoChange() {
  viewStale = true;
  await loadTodo();
  refreshStaleView();
}

async function setTodo(item, status) {
  if (item.task_id) await api(`/tasks/${item.task_id}/status`, "PUT", { status });
  if (item.deadline_id) await api(`/deadlines/${item.deadline_id}/status`, "PUT", { status });
}

function finishTodo(item, status) {
  return async () => {
    const key = todoKey(item);
    try {
      await setTodo(item, status);
      forgetFinished(key);
      todoFinished.set(key, { ...item, status,
        timer: setTimeout(() => { forgetFinished(key); drawTodo(); }, UNDO_MS) });
    } finally { await showTodoChange(); }
  };
}

function todoDue(item) {
  if (!item.day) return "no date";
  const day = item.day === today() ? "today" : item.day === addDays(today(), 1) ? "tomorrow"
    : showDay(item.day, { weekday: "short", day: "numeric", month: "short" });
  return `${item.overdue ? "overdue: " : ""}${day}${item.time ? ` ${item.time}` : ""}`;
}

function todoRow(item) {
  const key = todoKey(item);
  const action = (text, name, run, className = "quiet") => {
    const node = button(text, run, className);
    node.title = name;
    node.setAttribute("aria-label", `${name}: ${item.title}`);
    node.dataset.key = `todo-${key}-${name}`;
    return node;
  };
  if (item.status) {
    return el("li", { className: "finished" }, el("span", { className: "what" }, item.title),
      action("Undo", "Undo", async () => {
        try {
          await setTodo(item, "open");
          forgetFinished(key);
        } finally { await showTodoChange(); }
      }));
  }
  return el("li", {}, action("", "Done", finishTodo(item, "done"), "tick"),
    el("div", { className: "what" }, el("span", { className: "title", title: item.title }, item.title),
      el("span", { className: item.overdue ? "bad" : "muted" }, todoDue(item))),
    el("div", { className: "more-actions" },
      item.deadline_id && action("+", "Add to calendar", async () => {
        await api(`/calendar/proposals/from-deadline/${item.deadline_id}`, "POST");
        if (location.hash === "#calendar") await render();
        else location.hash = "calendar";
      }),
      action("×", "Dismiss", finishTodo(item, "dismissed"))));
}

function drawTodo() {
  const open = new Set(todoItems.map(todoKey));
  const finished = [...todoFinished.values()].filter((item) => !open.has(todoKey(item)));
  const all = [...todoItems, ...finished].sort(compareTodo);
  const shown = all.filter((item) => todoPeriod(item) === todoTab);
  const box = document.getElementById("todo");
  const focused = box.contains(document.activeElement) ? document.activeElement.dataset.key : null;
  const scrolled = box.querySelector("ul")?.scrollTop ?? 0;
  box.replaceChildren(el("h2", {}, "To do"),
    el("div", { className: "group", role: "group", "aria-label": "Period" },
      Object.entries(TODO_TABS).map(([name, [text]]) => {
        const count = todoItems.filter((item) => todoPeriod(item) === name).length;
        const tab = el("button", { type: "button", onclick: () => {
          todoTab = name;
          localStorage.setItem("todo-tab", name);
          [...todoFinished.keys()].forEach(forgetFinished);
          drawTodo();
          box.querySelector("ul")?.scrollTo(0, 0);
        } }, text, count > 0 && el("span", { className: "count" }, String(count)));
        tab.dataset.key = `todo-tab-${name}`;
        tab.setAttribute("aria-pressed", name === todoTab);
        return tab;
      })),
    shown.length ? el("ul", {}, shown.map(todoRow)) : empty(TODO_TABS[todoTab][1]));
  box.querySelector("ul")?.scrollTo(0, scrolled);
  if (focused) box.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}

async function loadTodo() {
  const id = ++todoRequest;
  const items = await api("/todo");
  if (id !== todoRequest) return; // a newer answer is on its way
  todoItems = items;
  drawTodo();
}

function forgetTodo() {
  todoRequest += 1;
  todoItems = [];
  [...todoFinished.keys()].forEach(forgetFinished);
  document.getElementById("todo").replaceChildren();
}
