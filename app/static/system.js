"use strict";
// Load and temperature of the Pi, in the lower left corner.
const SYSTEM_POLL_MS = 5000;
const FIRST_POLL_MS = 1000;
const MAX_GAP_MS = 30000; // after a longer pause the average would say nothing about now
const LIMITS = { "CPU": [85, 101], "GPU": [85, 101], "Memory": [80, 92], "Temperature": [70, 80], "Disk": [85, 95] };
let lastSystem = null;
let systemTimer;

const gigabytes = (bytes) => (bytes / 1e9).toFixed(bytes < 1e10 ? 1 : 0);
const share = (part) => part && 100 * part.used / part.total;
const percentText = (value) => value === null ? "…" : `${Math.round(value)}%`;

// Busy share between two readings of counters that only grow.
function load(before, now, busy) {
  const time = now && before ? now.total - before.total : 0;
  return time > 0 ? Math.min(100, Math.max(0, 100 * busy(before, now) / time)) : null;
}
const cpuBusy = (before, now) => now.busy - before.busy;
const gpuBusy = (before, now) => Math.max(...Object.keys(now.queues)
  .map((queue) => now.queues[queue] - (before.queues[queue] ?? 0)));

function uptime(seconds) {
  const hours = Math.floor(seconds / 3600);
  return hours >= 48 ? `up ${Math.floor(hours / 24)} days` : hours ? `up ${hours} h`
    : `up ${Math.floor(seconds / 60)} min`;
}

function metric(name, percent, text, hint = "") {
  const [warn, bad] = LIMITS[name];
  const state = percent >= bad ? "bad" : percent >= warn ? "warn" : "";
  return el("div", { className: `metric ${state}`, title: hint }, el("span", {}, name), el("b", {}, text),
    el("div", { className: "meter" }, el("span", { css: { width: `${Math.min(100, percent ?? 0)}%` } })));
}

function drawSystem(data, before) {
  const cpu = load(before?.cpu, data.cpu, cpuBusy);
  const gpu = load(before?.gpu, data.gpu, gpuBusy);
  document.getElementById("system").replaceChildren(...[
    el("h2", {}, "Raspberry Pi", data.uptime_seconds !== null
      && el("span", { className: "muted" }, uptime(data.uptime_seconds))),
    data.cpu && metric("CPU", cpu, percentText(cpu), data.clock_mhz ? `${data.clock_mhz} MHz` : ""),
    data.gpu && metric("GPU", gpu, percentText(gpu), "The AI model runs on the CPU, not on the GPU"),
    data.temperature !== null && metric("Temperature", data.temperature, `${Math.round(data.temperature)} °C`,
      "CPU and GPU are one chip with one sensor. The Pi slows down from 80 °C."),
    data.memory && metric("Memory", share(data.memory),
      `${gigabytes(data.memory.used)} / ${gigabytes(data.memory.total)} GB`),
    metric("Disk", share(data.disk), `${gigabytes(data.disk.used)} / ${gigabytes(data.disk.total)} GB`),
    data.low_voltage && el("p", { className: "bad" }, "Low voltage: check the power supply"),
  ].filter(Boolean));
}

async function pollSystem() {
  clearTimeout(systemTimer);
  if (document.getElementById("app").hidden) return;
  let wait = SYSTEM_POLL_MS;
  if (!document.hidden) {
    try {
      const data = await api("/system");
      const before = lastSystem && Date.now() - lastSystem.at < MAX_GAP_MS ? lastSystem.data : null;
      lastSystem = { at: Date.now(), data };
      drawSystem(data, before);
      if (!before) wait = FIRST_POLL_MS;
    } catch { /* the status refresh reports connection problems */ }
  }
  clearTimeout(systemTimer);
  systemTimer = setTimeout(pollSystem, wait);
}
