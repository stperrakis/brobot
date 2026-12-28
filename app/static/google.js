"use strict";
// Connecting the Google account. The user signs in on Google's own page.
const GOOGLE_ACCESS = { read: "Read only", reports: "Read, and put reports in my inbox",
  live: "Read and make changes: labels, drafts, mark as read, calendar" };
const MAX_CLIENT_FILE = 20000;

// Google sends the browser back with a code in the address. Take it out of the address at once.
let googleReturn = null;
if (new URLSearchParams(location.search).has("state")) {
  googleReturn = Object.fromEntries(new URLSearchParams(location.search));
  history.replaceState(null, "", "/#settings");
}

async function finishGoogle() {
  if (!googleReturn) return;
  const { state, code, error } = googleReturn;
  googleReturn = null;
  if (!code) return toast(`Google was not connected${error ? `: ${error}` : "."}`);
  toast("Finishing the connection…");
  try {
    const result = await api("/google/finish", "POST", { state, code });
    toast(`Connected to ${result.address}.`);
  } catch (problem) { if (problem.status !== 401) toast(problem.message); }
}

async function readClientFile(file) {
  if (file.size > MAX_CLIENT_FILE) throw new Error("This is not the JSON file from Google.");
  try {
    return JSON.parse(await file.text());
  } catch { throw new Error("This is not the JSON file from Google."); }
}

function googleCard(google) {
  const file = el("input", { type: "file", accept: ".json,application/json" });
  const access = el("select", {}, Object.entries(GOOGLE_ACCESS).map(([value, text]) =>
    el("option", { value, selected: value === (google.access ?? "read") }, text)));
  return el("div", { className: "card fields google" }, el("h3", {}, "Google account"),
    el("p", { className: google.access ? "" : "bad" }, google.access
      ? `Connected. Permission: ${GOOGLE_ACCESS[google.access].toLowerCase()}.` : "Not connected."),
    google.access && google.access !== "live" && !google.dry_run && el("p", { className: "warn" },
      "Dry run is off, but Google still allows reading only. To go live, choose “Read and make "
      + "changes” below, press Connect again and tick every box on Google's page."),
    el("label", {}, google.has_client ? "New JSON file from Google (only if you want to replace the saved one)"
      : "JSON file from Google: Clients → your Desktop app → Download JSON", file),
    el("label", {}, "What the assistant may do", access),
    google.dry_run && el("p", { className: "muted" },
      "Dry run is on, so your emails and calendar are not changed, whatever you choose here."),
    button(google.access ? "Connect again" : "Connect Google", async () => {
      if (draftEdits.size) throw new Error("Save your changed drafts in the inbox first.");
      if (!file.files.length && !google.has_client) throw new Error("Choose the JSON file first.");
      const client = file.files.length ? await readClientFile(file.files[0]) : null;
      const { url } = await api("/google/connect", "POST", { access: access.value, client });
      location.assign(url);
    }, "primary"));
}
