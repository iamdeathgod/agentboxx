// AgentBoxx 3D GitHub Pages controller: scroll story, Apply/Undo demo,
// WebGL/reduced-motion fallback, pause control, and accessible copy buttons.

const STEP_CAPTIONS = [
  "Step 1 of 5 — Robot inside glass box; real project files sit outside.",
  "Step 2 of 5 — Without a box, files crack, change, and vanish.",
  "Step 3 of 5 — The box closes. The agent works only on copies.",
  "Step 4 of 5 — Changed files float out: Added, Edited, or Deleted.",
  "Step 5 of 5 — Click Apply changes or Undo changes to see the result.",
];

const shell = document.getElementById("stage-shell");
const canvas = document.getElementById("scene-canvas");
const caption = document.getElementById("stage-caption");
const progressBar = document.getElementById("scroll-progress-bar");
const toggleMotionBtn = document.getElementById("toggle-motion-btn");
const toggleViewBtn = document.getElementById("toggle-view-btn");
const applyBtn = document.getElementById("btn-apply-demo");
const undoBtn = document.getElementById("btn-undo-demo");
const demoStatus = document.getElementById("demo-status");
const stageNote = document.getElementById("stage-note");

const stepEls = Array.from(document.querySelectorAll(".story-step"));
const dotEls = Array.from(document.querySelectorAll(".step-dot"));

const prefersReducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
let sceneApi = null;
let currentStep = 0;
let currentAction = "idle";
let paused = false;
let webglAvailable = false;

function hasWebGL() {
  try {
    const test = document.createElement("canvas");
    return Boolean(
      window.WebGLRenderingContext &&
        (test.getContext("webgl2") || test.getContext("webgl"))
    );
  } catch {
    return false;
  }
}

function setMode(mode, noteText) {
  shell.setAttribute("data-mode", mode);
  const isFlat = mode === "flat";
  toggleViewBtn.setAttribute("aria-pressed", String(isFlat));
  toggleViewBtn.textContent = isFlat ? "3D view" : "Flat view";
  if (noteText) stageNote.textContent = noteText;
  if (sceneApi) sceneApi.setVisible(!isFlat);
}

async function enable3DIfPossible() {
  if (!webglAvailable || sceneApi) return Boolean(sceneApi);
  try {
    const mod = await import("./scene.js");
    sceneApi = mod.initScene(canvas, {
      onContextLost: () => {
        setMode("flat", "WebGL context was lost — switched to the flat illustration.");
      },
    });
    sceneApi.setStep(currentStep);
    sceneApi.setAction(currentAction);
    sceneApi.setPaused(paused);
    return true;
  } catch {
    webglAvailable = false;
    setMode(
      "flat",
      "Showing the flat illustration (3D library could not be loaded offline or in this browser)."
    );
    toggleViewBtn.disabled = true;
    return false;
  }
}

function setActiveStep(step) {
  if (step < 0 || step >= stepEls.length) return;
  currentStep = step;
  shell.setAttribute("data-step", String(step));
  caption.textContent = STEP_CAPTIONS[step];

  stepEls.forEach((el, idx) => el.classList.toggle("is-active", idx === step));
  dotEls.forEach((el, idx) => el.classList.toggle("is-active", idx === step));

  if (step !== 4 && currentAction !== "idle") {
    currentAction = "idle";
    shell.setAttribute("data-action", "idle");
  }
  if (sceneApi) sceneApi.setStep(step);
}

// Observe scroll story chapters
const stepObserver = new IntersectionObserver(
  (entries) => {
    let best = null;
    for (const entry of entries) {
      if (entry.isIntersecting) {
        if (!best || entry.intersectionRatio > best.intersectionRatio) best = entry;
      }
    }
    if (best) {
      const idx = Number(best.target.getAttribute("data-step"));
      setActiveStep(idx);
    }
  },
  {
    rootMargin: "-22% 0px -38% 0px",
    threshold: [0.1, 0.35, 0.65],
  }
);
stepEls.forEach((el) => stepObserver.observe(el));

// Scroll progress bar
function updateProgress() {
  const max = document.documentElement.scrollHeight - window.innerHeight;
  const pct = max > 0 ? Math.min(100, Math.max(0, (window.scrollY / max) * 100)) : 0;
  progressBar.style.width = `${pct.toFixed(1)}%`;
}
window.addEventListener("scroll", updateProgress, { passive: true });
updateProgress();

// Apply & Undo interactive preview buttons
applyBtn.addEventListener("click", () => {
  setActiveStep(4);
  currentAction = "applied";
  shell.setAttribute("data-action", "applied");
  demoStatus.textContent =
    "State: Applied! helper.py added, README.md updated, notes.md deleted (backup saved).";
  caption.textContent = "Step 5 of 5 — Applied changes (original backed up first).";
  if (sceneApi) sceneApi.setAction("applied");
});

undoBtn.addEventListener("click", () => {
  setActiveStep(4);
  currentAction = "undone";
  shell.setAttribute("data-action", "undone");
  demoStatus.textContent =
    "State: Undone! Original folder rewound exactly to how it started.";
  caption.textContent = "Step 5 of 5 — Rewound to exact original snapshot.";
  if (sceneApi) sceneApi.setAction("undone");
});

// Pause / Play motion control (WCAG 2.2.2)
toggleMotionBtn.addEventListener("click", () => {
  paused = !paused;
  toggleMotionBtn.textContent = paused ? "Play" : "Pause";
  if (sceneApi) sceneApi.setPaused(paused);
});

// Flat / 3D toggle
toggleViewBtn.addEventListener("click", async () => {
  const currentlyFlat = shell.getAttribute("data-mode") === "flat";
  if (currentlyFlat) {
    const ok = await enable3DIfPossible();
    if (ok) {
      setMode("3d", "Simplified illustration of how AgentBoxx works — not a live sandbox.");
    }
  } else {
    setMode("flat", "Flat illustration mode — all text and Apply/Undo controls work the same.");
  }
});

// Initial mode decision: honor reduced motion and WebGL availability
webglAvailable = hasWebGL();
if (!webglAvailable) {
  setMode("flat", "WebGL is unavailable in this browser — showing the flat illustration.");
  toggleViewBtn.disabled = true;
} else if (prefersReducedMotion.matches) {
  setMode("flat", "Reduced motion is enabled — showing the calm flat illustration. Click 3D view to opt in.");
} else {
  enable3DIfPossible().then((ok) => {
    if (ok) {
      setMode("3d", "Simplified illustration of how AgentBoxx works — not a live sandbox.");
    }
  });
}

prefersReducedMotion.addEventListener("change", (ev) => {
  if (ev.matches) {
    setMode("flat", "Reduced motion is enabled — showing the calm flat illustration.");
  }
});

// Accessible Copy Button (Invoker Commands + click fallback + legacyCopy + VoiceOver repeat fix)
const copyTimers = new WeakMap();
let lastCopyMessage = "";

function legacyCopy(text) {
  const previousFocus = document.activeElement;
  const field = Object.assign(document.createElement("textarea"), { value: text });
  field.setAttribute("readonly", "");
  field.style.cssText = "position:fixed;inset-block-start:0;opacity:0";
  document.body.append(field);
  field.select();
  try {
    return document.execCommand("copy");
  } finally {
    field.remove();
    previousFocus?.focus({ preventScroll: true });
  }
}

function reportCopy(button, ok) {
  const tip = button.nextElementSibling;
  clearTimeout(copyTimers.get(button));
  button.removeAttribute("data-copied");
  button.removeAttribute("data-failed");

  let message = ok ? "Copied" : "Copy failed";
  if (message === lastCopyMessage) message += "\u00A0";
  lastCopyMessage = message;

  tip.textContent = "";
  void button.offsetWidth;
  button.setAttribute(ok ? "data-copied" : "data-failed", "");
  requestAnimationFrame(() => {
    tip.textContent = message;
  });

  copyTimers.set(
    button,
    setTimeout(() => {
      button.removeAttribute("data-copied");
      button.removeAttribute("data-failed");
      tip.textContent = "";
    }, 2000)
  );
}

async function copyTarget(button, target) {
  const text = target.matches("input, textarea") ? target.value : target.innerText.trim();
  if (!text) return;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
    } else if (!legacyCopy(text)) {
      throw new Error("Copy failed");
    }
    reportCopy(button, true);
  } catch {
    if (legacyCopy(text)) {
      reportCopy(button, true);
    } else {
      reportCopy(button, false);
    }
  }
}

if ("CommandEvent" in window) {
  document.addEventListener(
    "command",
    (event) => {
      if (event.command === "--copy") {
        copyTarget(event.source, event.target);
      }
    },
    true
  );
} else {
  document.addEventListener("click", (event) => {
    if (event.defaultPrevented) return;
    const button = event.target.closest('button[command="--copy"]');
    if (!button) return;
    const target = document.getElementById(button.getAttribute("commandfor"));
    if (target) copyTarget(button, target);
  });
}
