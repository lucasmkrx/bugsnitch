// SPDX-License-Identifier: MPL-2.0
// Preserve workspace links created before the public homepage was added.
if (location.hash.startsWith("#/")) {
  location.replace("/app/" + location.search + location.hash);
}

const menuToggle = document.querySelector(".menu-toggle");
const navigation = document.querySelector("#navigation");
const guides = navigation.querySelector(".guides-menu");

function closeNavigation() {
  guides.open = false;
  menuToggle.setAttribute("aria-expanded", "false");
}

menuToggle.hidden = false;
menuToggle.addEventListener("click", () => {
  if (menuToggle.getAttribute("aria-expanded") === "true") closeNavigation();
  else menuToggle.setAttribute("aria-expanded", "true");
});
document.addEventListener("click", ({ target }) => {
  if (menuToggle.contains(target)) return;
  if (!navigation.contains(target) || target.closest("a")) closeNavigation();
});
document.addEventListener("focusin", ({ target }) => {
  if (!guides.contains(target)) guides.open = false;
  if (!navigation.contains(target) && target !== menuToggle) closeNavigation();
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (guides.open) {
    guides.open = false;
    guides.querySelector("summary").focus();
  } else if (menuToggle.getAttribute("aria-expanded") === "true") {
    closeNavigation();
    menuToggle.focus();
  }
});
matchMedia("(max-width: 760px)").addEventListener("change", closeNavigation);

const walkthrough = document.querySelector(".walkthrough");
const autoplay = walkthrough.querySelector(".autoplay");
const record = walkthrough.querySelector(".run-record");
const playbackHint = walkthrough.querySelector(".run-hover-hint");
const sceneArea = record.querySelector(".walkthrough-scenes");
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
let hovering = false;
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
  playbackHint.textContent = focused
    ? "Paused"
    : hovering
      ? "Paused on hover"
      : "";
  const playing =
    canShowDeck.matches &&
    autoplay.getAttribute("aria-checked") === "true" &&
    inView &&
    !document.hidden &&
    !hovering &&
    !focused;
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

function setAutoplay(enabled) {
  autoplay.setAttribute("aria-checked", String(enabled));
  if (!enabled) walkthrough.setAttribute("data-manual", "");
  syncPlayback();
}

autoplay.addEventListener("click", () => {
  setAutoplay(autoplay.getAttribute("aria-checked") !== "true");
});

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

// Jumping to #showcase can move the record under a stationary pointer.
record.addEventListener("pointermove", (event) => {
  if (hovering) return;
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
  step.addEventListener("click", (event) => {
    if (event.pointerType === "touch") setAutoplay(false);
    selectStage(index);
  });
});

// Let the browser handle vertical scrolling and pinch zoom. A deliberate
// single-finger swipe leaves the chosen stage in place until playback resumes.
let swipeStart;
sceneArea.addEventListener(
  "touchstart",
  ({ touches }) => {
    swipeStart =
      canShowDeck.matches && touches.length === 1 ? touches[0] : null;
  },
  { passive: true },
);
sceneArea.addEventListener("touchcancel", () => {
  swipeStart = null;
});
sceneArea.addEventListener("touchend", ({ changedTouches }) => {
  const start = swipeStart;
  swipeStart = null;
  if (!start || !canShowDeck.matches) return;
  const dx = changedTouches[0].clientX - start.clientX;
  const dy = changedTouches[0].clientY - start.clientY;
  if (Math.abs(dx) < 48 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
  setAutoplay(false);
  selectStage(wrap(current - Math.sign(dx)));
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
  autoplay.hidden = !canShowDeck.matches;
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
