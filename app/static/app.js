"use strict";
const VIEWS = { overview: overviewView, inbox: inboxView, calendar: calendarView,
  activity: activityView, settings: settingsView };
const REFRESH_MS = 60000;
let renderId = 0;
let rendering = 0;

function showLogin() {
  forgetEmails();
  document.getElementById("signature").textContent = "";
  forgetTodo();
  document.getElementById("app").hidden = true;
  document.getElementById("login").hidden = false;
  document.getElementById("password").focus();
}

// In the background, the page is only replaced if that still does not disturb the user.
async function render(background = false) {
  const id = ++renderId;
  const name = location.hash.slice(1) in VIEWS ? location.hash.slice(1) : "overview";
  for (const link of document.querySelectorAll("nav a")) {
    if (link.hash === `#${name}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  rendering += 1;
  try {
    const content = await VIEWS[name]();
    // Ignore the answer if the user has already moved to another page.
    if (id !== renderId) return;
    if (background && !canRefreshView()) { viewStale = true; return; }
    const focused = document.activeElement?.dataset.key;
    document.getElementById("view").replaceChildren(...content.filter(Boolean));
    drawClocks();
    if (focused) document.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
  } catch (error) {
    if (error.status !== 401) toast(error.message);
  } finally { rendering -= 1; }
}

async function refreshStatus() {
  const [data, notices] = await Promise.all([api("/overview"), api("/notifications"), loadTodo()]);
  showIdentity(data);
  document.getElementById("mode").replaceChildren(data.live || data.dry_run_configured
    ? el("span", { className: data.live ? "tag" : "tag warn" }, data.live ? "live" : "dry run")
    : el("a", { className: "tag warn", href: "#settings",
      title: "Google does not allow changes yet. Connect again in the settings." }, "read-only: fix"));
  document.getElementById("notices").replaceChildren(
    ...notices.slice(0, 5).map((n) => el("p", { className: "notice" }, n.text)));
  const seen = new Set(JSON.parse(localStorage.getItem("seen") ?? "[]"));
  if ("Notification" in window && Notification.permission === "granted") {
    for (const notice of notices.filter((n) => !seen.has(n.key))) new Notification(notice.text);
  }
  localStorage.setItem("seen", JSON.stringify(notices.map((n) => n.key)));
}

async function start() {
  document.getElementById("login").hidden = true;
  document.getElementById("app").hidden = false;
  pollProgress();
  pollSystem();
  await finishGoogle();
  await Promise.all([render(), refreshStatus().catch((error) => toast(error.message))]);
}

document.getElementById("login").addEventListener("submit", async (event) => {
  event.preventDefault();
  const password = document.getElementById("password");
  const message = document.getElementById("login-error");
  message.textContent = "";
  try {
    await api("/login", "POST", { password: password.value });
    password.value = "";
    await start();
  } catch (error) { message.textContent = error.message; }
});
document.getElementById("logout").addEventListener("click", async () => {
  await api("/logout", "POST").catch((error) => toast(error.message));
  draftEdits.clear(); // kept when only the session ended, so that no text is lost
  showLogin();
});
window.addEventListener("hashchange", () => render());
document.addEventListener("visibilitychange", () => { if (!document.hidden) { pollProgress(); pollSystem(); } });
setInterval(() => { drawProgress(); drawNow(); refreshStaleView(); }, 1000);
setInterval(() => {
  if (!document.hidden && !document.getElementById("app").hidden) refreshStatus().catch(() => {});
}, REFRESH_MS);
api("/session").then((s) => {
  timeZone = s.timezone;
  showIdentity(s);
  return s.logged_in ? start() : showLogin();
}).catch((e) => toast(e.message));
