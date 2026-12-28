"use strict";
// The robot: in the side bar, on the login page and as the icon of the browser tab.
const WINK_EVERY_MS = 6000;
const WINK_MS = 350;
const EYE = { open: '<circle cx="42" cy="33" r="5" fill="#0e1a33"/>',
  closed: '<path d="M36 34q6 -5 12 0" fill="none" stroke="#0e1a33" stroke-width="3.5" stroke-linecap="round"/>' };
const robotSvg = (eye) => `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">`
  + '<path d="M32 14V7" stroke="#8db2ff" stroke-width="4" stroke-linecap="round"/><circle cx="32" cy="6" r="4" fill="#ff9d94"/>'
  + '<rect x="3" y="28" width="8" height="16" rx="4" fill="#5f86d6"/><rect x="53" y="28" width="8" height="16" rx="4" fill="#5f86d6"/>'
  + '<rect x="9" y="14" width="46" height="44" rx="12" fill="#8db2ff"/><rect x="14" y="21" width="36" height="24" rx="9" fill="#e9f0ff"/>'
  + `<circle cx="22" cy="33" r="5" fill="#0e1a33"/>${EYE[eye]}`
  + '<path d="M23 50q9 6 18 0" fill="none" stroke="#0e1a33" stroke-width="3.5" stroke-linecap="round"/></svg>';
const ROBOT = Object.fromEntries(Object.keys(EYE).map((eye) =>
  [eye, `data:image/svg+xml,${encodeURIComponent(robotSvg(eye))}`]));

function showRobot(eye) {
  document.getElementById("tab-icon").href = ROBOT[eye];
  for (const image of document.querySelectorAll(".robot")) image.src = ROBOT[eye];
}

function wink() {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  showRobot("closed");
  setTimeout(() => showRobot("open"), WINK_MS);
}

// The name and signature from the settings. Without a signature, the line is empty.
function showIdentity({ name, signature }) {
  document.title = name;
  for (const node of document.querySelectorAll(".assistant-name")) node.textContent = name;
  if (signature !== undefined) document.getElementById("signature").textContent = signature;
}

showRobot("open");
setInterval(wink, WINK_EVERY_MS);
for (const image of document.querySelectorAll(".robot")) image.addEventListener("click", wink);
