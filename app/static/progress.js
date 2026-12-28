"use strict";
// The bar at the top: progress while emails are read, and the time until the next check.
const STAGES = { calendar: "Reading your calendar", commands: "Reading your instructions",
  mailbox: "Looking for new emails",
  drafts: "Writing a draft reply",
  spam: "Checking the Spam folder" };
const POLL_BUSY_MS = 3000;
const POLL_IDLE_MS = 20000;
let progress = null;
let progressAt = 0;
let progressTimer;

function duration(seconds) {
  if (seconds < 60) return "less than a minute";
  const minutes = Math.round(seconds / 60);
  return minutes < 60 ? `about ${minutes} min` : `about ${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}
const countdown = (seconds) =>
  `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;

// What to show now. Between two answers of the server, the time simply runs on.
function progressState() {
  const passed = (Date.now() - progressAt) / 1000;
  if (progress.stage === "emails") {
    return { text: `Reading email ${progress.done + 1} of ${progress.total}`, percent: progress.percent,
      time: `${duration(Math.max(0, progress.seconds_left - passed))} left` };
  }
  if (progress.running) return { text: STAGES[progress.stage] ?? "Working", percent: null, time: "" };
  if (!progress.monitoring_enabled) return { text: "Automatic checks are off", percent: 0, time: "" };
  if (!progress.next_check) return { text: "Waiting for the next check", percent: 0, time: "" };
  const left = Math.max(0, (new Date(progress.next_check) - new Date(progress.now)) / 1000 - passed);
  const waiting = progress.waiting === 1 ? "1 email waiting" : `${progress.waiting} emails waiting`;
  return { text: progress.waiting ? waiting : "Up to date", time: `next check in ${countdown(left)}`,
    percent: 100 * Math.min(1, 1 - left / progress.interval_seconds) };
}

function drawProgress() {
  if (!progress) return;
  const box = document.getElementById("sync");
  if (!box.firstChild) {
    box.append(el("span", { className: "dot" }), el("b", { id: "sync-text" }),
      el("span", { id: "sync-time", className: "muted" }),
      button("Sync now", async () => {
        await api("/sync", "POST");
        toast("Sync started. Each email takes a few minutes on the Pi.");
        setTimeout(pollProgress, 500);
      }),
      el("div", { id: "sync-bar", role: "progressbar", "aria-label": "Email check",
        "aria-valuemin": 0, "aria-valuemax": 100 }, el("span")));
  }
  const state = progressState();
  const bar = document.getElementById("sync-bar");
  box.classList.toggle("busy", progress.running);
  bar.classList.toggle("unknown", state.percent === null);
  bar.firstChild.style.width = state.percent === null ? "" : `${state.percent}%`;
  if (state.percent === null) bar.removeAttribute("aria-valuenow");
  else bar.setAttribute("aria-valuenow", Math.round(state.percent));
  document.getElementById("sync-text").textContent = state.text;
  document.getElementById("sync-time").textContent = state.time;
  box.querySelector("button").hidden = progress.running;
}

// Do not replace the page while the user is typing, choosing, reading details or using the keyboard.
// Controls with a data-key get their focus back, so they are no obstacle.
function canRefreshView() {
  const active = document.activeElement;
  const inView = document.getElementById("view").contains(active);
  return !document.hidden && !document.getElementById("app").hidden
    && !document.getElementById("dialog").open && !document.querySelector("#view details[open]")
    && !(inView && !active.dataset.key)
    && !document.querySelector("nav a[aria-current][href='#settings']");
}

// New data is waiting. It is shown as soon as that does not disturb the user.
let viewStale = false;
let pageOutdated = false; // the assistant was updated, so this page must be loaded again
function refreshStaleView() {
  if (pageOutdated && !draftEdits.size && canRefreshView()) return location.reload();
  if (viewStale && !rendering && canRefreshView()) {
    viewStale = false;
    forgetRanges();
    render(true);
  }
}

async function pollProgress() {
  clearTimeout(progressTimer);
  if (document.getElementById("app").hidden) return;
  if (!document.hidden) {
    try {
      const before = progress;
      progress = await api("/progress");
      progressAt = Date.now();
      drawProgress();
      if (before && progress.version !== before.version) pageOutdated = true;
      if (before && (progress.last_finished !== before.last_finished
        || progress.done > before.done)) {
        viewStale = true;
        loadTodo().catch(() => {}); // the status refresh reports connection problems
      }
      refreshStaleView();
    } catch { /* the status refresh reports connection problems */ }
  }
  clearTimeout(progressTimer);
  progressTimer = setTimeout(pollProgress, nextPoll());
}

// Ask again right after the next check should have started.
function nextPoll() {
  if (progress?.running) return POLL_BUSY_MS;
  const left = progress?.next_check ? new Date(progress.next_check) - new Date(progress.now) : Infinity;
  return Math.min(POLL_IDLE_MS, Math.max(left, 0) + 1500);
}
