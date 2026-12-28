"use strict";
// Month and week views. Days are "YYYY-MM-DD" texts in the configured time zone.
const HOUR_PX = 44;
const MAX_CHIPS = 3;
const RANGE_MAX_AGE_MS = 60000;
const planner = { mode: "month", day: null, scroll: 7.5 * HOUR_PX };
let shownDay;

const parseDay = (day) => new Date(`${day.slice(0, 10)}T00:00:00Z`);
const addDays = (day, count) =>
  new Date(parseDay(day).getTime() + count * 864e5).toISOString().slice(0, 10);
const weekStart = (day) => addDays(day, -((parseDay(day).getUTCDay() + 6) % 7));
const showDay = (day, options) =>
  new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", ...options }).format(parseDay(day));
const localNow = () => new Date().toLocaleString("sv-SE", { timeZone }).replace(" ", "T");
const today = () => localNow().slice(0, 10);
const minutesOf = (moment) => Number(moment.slice(11, 13)) * 60 + Number(moment.slice(14, 16));
function moveMonth(day, count) {
  const date = parseDay(`${day.slice(0, 8)}01`);
  date.setUTCMonth(date.getUTCMonth() + count);
  return date.toISOString().slice(0, 10);
}

async function loadRange(start, end) {
  const key = `${start}/${end}`;
  const known = rangeCache.get(key);
  if (known && Date.now() - known.at < RANGE_MAX_AGE_MS) return known.data;
  const version = dataVersion;
  const data = await api(`/calendar/range?start=${start}&end=${end}`);
  if (version === dataVersion) rangeCache.set(key, { at: Date.now(), data });
  return data;
}

function onDay(item, day) {
  const endsAtMidnight = !item.all_day && item.end.endsWith("T00:00") && item.end > item.start;
  const last = endsAtMidnight ? addDays(item.end, -1) : item.end.slice(0, 10);
  return item.start.slice(0, 10) <= day && day <= last;
}
const timeOf = (item, day) => item.all_day ? ""
  : item.start.slice(0, 10) < day ? "…" : item.start.slice(11);

const chip = (item, day) => el("span", { className: `chip ${item.kind}`, title: item.title },
  timeOf(item, day) && el("b", {}, timeOf(item, day)), ` ${item.title}`);

function agendaLine(item, day) {
  const time = item.all_day ? (item.kind === "deadline" ? "Due" : "All day") : timeOf(item, day);
  return el("li", { className: item.kind }, el("time", {}, time),
    el("span", { className: "grow" }, item.title,
      item.kind === "proposal" && el("span", { className: "muted" }, " · waiting for your approval"),
      item.location && el("span", { className: "muted" }, ` · ${item.location}`)));
}

function agenda(items, start, count) {
  const days = Array.from({ length: count }, (_, i) => addDays(start, i))
    .map((day) => [day, items.filter((item) => onDay(item, day))]).filter(([, list]) => list.length);
  return days.length ? days.map(([day, list]) => el("div", { className: "agenda" },
    el("h3", {}, day === today() ? "Today" : day === addDays(today(), 1) ? "Tomorrow"
      : showDay(day, { weekday: "long", day: "numeric", month: "short" })),
    el("ul", {}, list.map((item) => agendaLine(item, day))))) : [empty("Nothing planned.")];
}

function choose(change) {
  Object.assign(planner, change);
  return render();
}

function monthGrid(items, first, weeks) {
  const month = planner.day.slice(0, 7);
  const cells = Array.from({ length: weeks * 7 }, (_, i) => addDays(first, i)).map((day) => {
    const list = items.filter((item) => onDay(item, day));
    const state = [day.slice(0, 7) !== month && "outside", day === today() && "today",
      day === planner.day && "selected"].filter(Boolean).join(" ");
    return el("div", { className: `day ${state}`, onclick: () => choose({ day }) },
      el("button", { type: "button", className: "number", "data-key": day,
        "aria-pressed": day === planner.day,
        "aria-label": `${showDay(day, { day: "numeric", month: "long" })}, ${list.length} entries` },
      String(Number(day.slice(8)))),
      list.slice(0, MAX_CHIPS).map((item) => chip(item, day)),
      list.length > MAX_CHIPS && el("span", { className: "more" }, `+${list.length - MAX_CHIPS} more`));
  });
  return el("div", { className: "month" },
    Array.from({ length: 7 }, (_, i) => el("div", { className: "weekday" },
      showDay(addDays(first, i), { weekday: "short" }))), cells);
}

// Events that overlap share the width of the day.
function withLanes(items, day) {
  const blocks = items.map((item) => {
    const start = item.start.slice(0, 10) < day ? 0 : minutesOf(item.start);
    const end = item.end.slice(0, 10) > day ? 1440 : minutesOf(item.end);
    return { item, start, end: Math.max(end, start + 30) };
  }).sort((a, b) => a.start - b.start || b.end - a.end);
  const groups = [];
  for (const block of blocks) {
    const group = groups.at(-1);
    if (!group || block.start >= group.end) groups.push({ end: block.end, lanes: [[block]] });
    else {
      const free = group.lanes.find((lane) => lane.at(-1).end <= block.start);
      if (free) free.push(block); else group.lanes.push([block]);
      group.end = Math.max(group.end, block.end);
    }
  }
  return groups.flatMap(({ lanes }) => lanes.flatMap((lane, index) =>
    lane.map((block) => ({ ...block, left: index / lanes.length, width: 1 / lanes.length }))));
}

function weekGrid(items, first) {
  const days = Array.from({ length: 7 }, (_, i) => addDays(first, i));
  const isTimed = (item) => !item.all_day;
  const column = (day) => el("div", { className: `column ${day === today() ? "today" : ""}`,
    css: { height: `${24 * HOUR_PX}px` } },
  withLanes(items.filter((item) => isTimed(item) && onDay(item, day)), day).map((block) =>
    el("button", { type: "button", className: `block ${block.item.kind}`, title: block.item.title,
      "data-key": `${block.item.kind}-${block.item.id}-${day}`,
      onclick: () => choose({ day }), css: { top: `${block.start / 60 * HOUR_PX}px`,
        height: `${(block.end - block.start) / 60 * HOUR_PX - 2}px`,
        left: `${block.left * 100}%`, width: `calc(${block.width * 100}% - 3px)` } },
    el("b", {}, timeOf(block.item, day)), ` ${block.item.title}`)),
  day === today() && el("span", { className: "now", css: nowPosition() }));
  const hours = Array.from({ length: 24 }, (_, hour) => el("span", { css: { height: `${HOUR_PX}px` } },
    hour ? `${String(hour).padStart(2, "0")}:00` : ""));
  const scroll = el("div", { className: "hours", tabIndex: 0, role: "region", "aria-label": "Hours",
    "data-key": "hours", onscroll: (event) => { planner.scroll = event.target.scrollTop; } },
    el("div", { className: "scale" }, hours), days.map(column));
  requestAnimationFrame(() => { scroll.scrollTop = planner.scroll; });
  return el("div", { className: "week" },
    el("div", { className: "week-head" }, el("span"), days.map((day) =>
      el("div", { className: day === planner.day ? "selected" : "" },
        el("button", { type: "button", className: `number ${day === today() ? "today" : ""}`,
          "data-key": day, "aria-pressed": day === planner.day, onclick: () => choose({ day }) },
        showDay(day, { weekday: "short", day: "numeric" })),
        items.filter((item) => item.all_day && onDay(item, day)).map((item) => chip(item, day))))),
    scroll);
}

const nowPosition = () => ({ top: `${minutesOf(localNow()) / 60 * HOUR_PX}px` });
function drawNow() {
  const line = document.querySelector(".now");
  if (line) line.style.top = nowPosition().top;
  drawClocks();
  if (shownDay && shownDay !== today()) viewStale = true; // midnight has passed
  shownDay = today();
}

function dayPanel(items) {
  const list = items.filter((item) => onDay(item, planner.day));
  return el("aside", { className: "card" },
    el("h2", {}, showDay(planner.day, { weekday: "long", day: "numeric", month: "long" })),
    list.length ? list.map((item) => item.kind === "event" ? eventItem(item)
      : el("ul", { className: "agenda" }, agendaLine(item, planner.day)))
      : empty("Nothing planned."),
    button("New event on this day", () => newEvent(planner.day)));
}

const newEvent = (day) => eventForm("New event", { title: "", all_day: false, start: `${day}T09:00`,
  end: `${day}T10:00`, reminder_minutes: 30 }, (data) => api("/calendar/proposals", "POST", data), true);

async function calendarView() {
  planner.day ??= today();
  const month = planner.mode === "month";
  const first = weekStart(month ? `${planner.day.slice(0, 8)}01` : planner.day);
  const lastDay = addDays(moveMonth(planner.day, 1), -1);
  const weeks = month ? Math.round((parseDay(weekStart(lastDay)) - parseDay(first)) / 6048e5) + 1 : 1;
  const [data, proposals] = await Promise.all([
    loadRange(first, addDays(first, weeks * 7)), api("/calendar/proposals")]);
  const step = (count) => choose({ day: month ? moveMonth(planner.day, count)
    : addDays(planner.day, count * 7) });
  const mode = (name, text) => el("button", { type: "button", "data-key": name,
    "aria-pressed": planner.mode === name, onclick: () => choose({ mode: name }) }, text);
  const arrow = (text, name, count) => el("button", { type: "button", "data-key": name,
    "aria-label": name, onclick: () => step(count).catch((error) => toast(error.message)) }, text);
  return [
    el("div", { className: "toolbar" },
      el("h1", { className: "grow" }, showDay(planner.day, { month: "long", year: "numeric" })),
      el("div", { className: "group" }, arrow("‹", "Previous", -1),
        el("button", { type: "button", "data-key": "today", onclick: () => choose({ day: today() }) }, "Today"),
        arrow("›", "Next", 1)),
      el("div", { className: "group" }, mode("month", "Month"), mode("week", "Week")),
      button("New event", () => newEvent(planner.day), "primary")),
    !data.complete && el("p", { className: "warn" },
      "Google Calendar did not answer. Only events from the last sync are shown."),
    proposals.length > 0 && el("section", {}, el("h2", {}, `To review (${proposals.length})`),
      proposals.map(proposalItem)),
    el("div", { className: "columns" },
      el("div", {}, month ? monthGrid(data.items, first, weeks) : weekGrid(data.items, first),
        el("p", { className: "legend muted" }, el("i", { className: "event" }), "Event",
          el("i", { className: "deadline" }), "Deadline", el("i", { className: "proposal" }), "To approve")),
      dayPanel(data.items)),
  ];
}
