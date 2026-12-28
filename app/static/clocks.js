"use strict";
// The clock on the overview, and more clocks for other places.
const cityOf = (zone) => zone.split("/").at(-1).replaceAll("_", " ");

// "Buenos Aires, America/Argentina" -> "America/Argentina/Buenos_Aires"
function placeNames() {
  return new Map(Intl.supportedValuesOf("timeZone").filter((zone) => zone.includes("/"))
    .map((zone) => [`${cityOf(zone)}, ${zone.split("/").slice(0, -1).join("/").replaceAll("_", " ")}`, zone])
    .sort(([a], [b]) => a.localeCompare(b)));
}

function findZone(text, names) {
  const wanted = text.trim().toLowerCase();
  const found = [...names].filter(([name]) => name.toLowerCase() === wanted
    || name.toLowerCase().startsWith(`${wanted},`));
  return found.length === 1 ? found[0][1] : null;
}

// Time there, the day if it is another one, and the difference to the main clock.
function timeIn(zone) {
  const there = new Date().toLocaleString("sv-SE", { timeZone: zone }).replace(" ", "T");
  const minutes = Math.round((Date.parse(`${there}Z`) - Date.parse(`${localNow()}Z`)) / 60000);
  const size = Math.abs(minutes);
  const difference = !minutes ? "same time" : `${minutes > 0 ? "+" : "−"}${Math.floor(size / 60)}`
    + `${size % 60 ? `:${String(size % 60).padStart(2, "0")}` : ""} h`;
  const day = there.slice(0, 10) === today() ? "" : `${showDay(there, { weekday: "short" })}, `;
  return { time: there.slice(11, 16), note: `${day}${difference}` };
}

function clockRow(clock, remove) {
  const row = el("div", { className: "zone" }, el("span", { className: "place" }, clock.place),
    el("span", { className: "muted" }), el("b", {}), remove);
  row.dataset.zone = clock.zone;
  return row;
}

function drawClocks() {
  const main = document.getElementById("clock");
  if (main) main.textContent = localNow().slice(11, 16);
  for (const row of document.querySelectorAll(".zone")) {
    let shown = { time: "–", note: "unknown time zone" };
    try { shown = timeIn(row.dataset.zone); } catch { /* another browser may know more zones */ }
    row.querySelector("b").textContent = shown.time;
    row.querySelector(".muted").textContent = shown.note;
  }
}

// Starts from the newest list, because it may have been changed on another device.
async function changeClocks(change) {
  await api("/clocks", "PUT", { clocks: change(await api("/clocks")) });
}

function addClock() {
  const names = placeNames();
  const problem = el("p", { className: "error", role: "alert" });
  openDialog("Add a clock", el("form", { className: "fields", onsubmit: async (event) => {
    event.preventDefault();
    const form = event.target.elements;
    const zone = findZone(form.city.value, names);
    problem.textContent = zone ? "" : "Choose a city from the list.";
    if (!zone) return form.city.focus();
    const place = form.place.value.trim() || cityOf(zone);
    try {
      await changeClocks((clocks) => [...clocks, { place, zone }]);
      closeDialog();
      await render();
    } catch (error) { problem.textContent = error.message; }
  } },
    el("label", {}, "City", el("input", { name: "city", list: "cities", required: true,
      autocomplete: "off", placeholder: "Type a name, for example Athens" })),
    el("datalist", { id: "cities" }, [...names.keys()].map((name) => el("option", { value: name }))),
    el("p", { className: "muted" }, "Your city is not in the list? Choose one with the same time, "
      + "and write your own name below."),
    el("label", {}, "Name to show (optional)", el("input", { name: "place", maxLength: 60 })),
    problem, el("div", { className: "row" }, el("button", { className: "primary" }, "Add"),
      button("Cancel", closeDialog))));
}

function clockCard(clocks) {
  const remove = (index) => {
    const node = button("×", async () => {
      await changeClocks((latest) => {
        const at = latest.findIndex((c) => c.place === clocks[index].place && c.zone === clocks[index].zone);
        return latest.filter((_, i) => i !== at);
      });
      await render();
    }, "quiet");
    node.title = "Remove this clock";
    node.dataset.key = `clock-${index}`;
    node.setAttribute("aria-label", `Remove the clock for ${clocks[index].place}`);
    return node;
  };
  const add = button("+ Add a clock", async () => addClock(), "quiet");
  add.dataset.key = "clock-add";
  return el("div", { className: "card clock" }, el("b", { id: "clock" }, localNow().slice(11, 16)),
    el("span", {}, `${showDay(today(), { weekday: "long", day: "numeric", month: "long" })} · ${cityOf(timeZone)}`),
    clocks.map((clock, index) => clockRow(clock, remove(index))),
    add);
}
