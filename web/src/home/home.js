// SPDX-License-Identifier: MPL-2.0
// Preserve workspace links created before the public homepage was added.
if (location.hash.startsWith("#/")) {
  location.replace("/app/" + location.search + location.hash);
}

const walkthrough = document.querySelector(".walkthrough");
const record = walkthrough.querySelector(".run-record");
const announcement = walkthrough.querySelector(".run-announcement");
const timeline = record.querySelector(".run-progress");
const steps = [...timeline.querySelectorAll("button")];
const scenes = [...record.querySelectorAll(".walkthrough-scene")];
const canShowDeck = matchMedia(
  "(min-height: 520px) and (prefers-reduced-motion: no-preference)",
);
const stageDuration = 7000;
let current = 0;
let elapsed = 0;
let hovering =
  matchMedia("(any-hover: hover)").matches && record.matches(":hover");
let keyboardInput = true;
let inView = false;
let frame;
let lastTick;

function renderStage() {
  for (const [index, step] of steps.entries()) {
    const active = index === current;
    const scene = scenes[index];
    scene.inert = canShowDeck.matches && !active;
    if (scene.inert) scene.setAttribute("aria-hidden", "true");
    else scene.removeAttribute("aria-hidden");
    if (canShowDeck.matches && active)
      step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
  }
  timeline.style.setProperty("--stage-progress", elapsed / stageDuration);
}

function wrap(index) {
  return (index + scenes.length) % scenes.length;
}

function tick(now) {
  elapsed += Math.max(0, now - lastTick);
  lastTick = now;
  if (elapsed >= stageDuration) {
    current = wrap(current + 1);
    elapsed = 0;
    walkthrough.removeAttribute("data-manual");
    renderStage();
  } else {
    timeline.style.setProperty("--stage-progress", elapsed / stageDuration);
  }
  frame = requestAnimationFrame(tick);
}

function syncPlayback() {
  const focused = keyboardInput && record.contains(document.activeElement);
  const playing =
    canShowDeck.matches && inView && !document.hidden && !hovering && !focused;
  walkthrough.toggleAttribute("data-playing", playing);
  if (playing && frame === undefined) {
    walkthrough.setAttribute("data-presented", "");
    lastTick = performance.now();
    frame = requestAnimationFrame(tick);
  } else if (!playing && frame !== undefined) {
    cancelAnimationFrame(frame);
    frame = undefined;
  }
}

function selectStage(index) {
  current = index;
  elapsed = 0;
  lastTick = performance.now();
  walkthrough.setAttribute("data-manual", "");
  walkthrough.setAttribute("data-presented", "");
  renderStage();
  if (announcement) {
    const title = scenes[index].querySelector("h3").textContent;
    announcement.textContent = `Stage ${index + 1} of ${scenes.length}. ${title}.`;
  }
}

record.addEventListener("pointerenter", (event) => {
  if (
    event.pointerType === "mouse" ||
    (event.pointerType === "pen" && event.buttons === 0)
  ) {
    hovering = true;
    syncPlayback();
  }
});
function leaveHover(event) {
  if (event.pointerType === "touch") return;
  hovering = false;
  syncPlayback();
}
record.addEventListener("pointerleave", leaveHover);
record.addEventListener("pointercancel", leaveHover);

// A mouse or touch click may leave its button focused after the pointer leaves.
function setKeyboardInput(keyboard) {
  if (keyboardInput === keyboard) return;
  keyboardInput = keyboard;
  syncPlayback();
}
document.addEventListener("pointerdown", () => setKeyboardInput(false), true);
document.addEventListener("keydown", () => setKeyboardInput(true), true);
record.addEventListener("focusin", syncPlayback);
record.addEventListener("focusout", () => queueMicrotask(syncPlayback));

steps.forEach((step, index) => {
  step.addEventListener("click", () => selectStage(index));
});
record.addEventListener("keydown", (event) => {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const focusedStep = steps.indexOf(event.target);
  const index = focusedStep >= 0 ? focusedStep : current;
  const destinations = {
    ArrowLeft: wrap(index - 1),
    ArrowRight: wrap(index + 1),
    Home: 0,
    End: steps.length - 1,
  };
  if (!Object.hasOwn(destinations, event.key)) return;
  event.preventDefault();
  const target = destinations[event.key];
  steps[target].focus({ preventScroll: true });
  selectStage(target);
});

function updateMode() {
  walkthrough.toggleAttribute("data-deck", canShowDeck.matches);
  renderStage();
  syncPlayback();
}

new IntersectionObserver(
  (entries) => {
    inView = entries.at(-1).intersectionRatio >= 0.5;
    syncPlayback();
  },
  { threshold: 0.5 },
).observe(record);
document.addEventListener("visibilitychange", syncPlayback);
canShowDeck.addEventListener("change", updateMode);
updateMode();

const copyButton = document.querySelector(".copy-button");
const command = document.querySelector("#checkout-command");
const status = document.querySelector("#copy-status");

if (navigator.clipboard?.writeText) {
  copyButton.hidden = false;
  copyButton.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(command.textContent);
      copyButton.textContent = "Copied";
      status.textContent = "Command copied to the clipboard.";
    } catch {
      const selection = window.getSelection();
      if (selection) {
        const range = document.createRange();
        range.selectNodeContents(command);
        selection.removeAllRanges();
        selection.addRange(range);
      }
      copyButton.textContent = "Copy command";
      status.textContent =
        "Use your browser’s copy shortcut to copy the selected command.";
    }
  });
}
