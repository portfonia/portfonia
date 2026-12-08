import { flushSync } from "react-dom";

// Issue #911: a header-button palette change reveals the new theme from the
// viewport's bottom-left corner while a band of ASCII tiles rides the arc.
// Native View Transitions supply the old/new page snapshots; a temporary,
// decorative Canvas (its own view-transition group, styled in globals.css)
// draws the band from the same animation clock as the clip.

// #915: owner-tuned values for a readable band.
const DURATION_MS = 1750;
const CELL_PX = 24;
const SQUARE_PX = 22;
const REACH_BASE_PX = 48;
const REACH_SPAN_PX = 72;
// The clip ends past the grid diagonal by the widest band, so the whole band exits.
const EXIT_PAD_PX = REACH_BASE_PX + REACH_SPAN_PX;
const GLYPHS = "[]{}<>()/\\|=+*#%&$@!?:;~^0123456789ABCDEFXYZabcdefxyz";
const SWEEP_CLASS = "theme-sweep";
const NEUTRAL = { onDark: "#eef3f1", onLight: "#0b1a20" };
const WARM = { onDark: "#f2b45a", onLight: "#b4620f" };

type Sweep = { canvas: HTMLCanvasElement; frame: number; transition?: ViewTransition };
let active: Sweep | null = null;

function finish(sweep: Sweep): void {
  cancelAnimationFrame(sweep.frame);
  sweep.canvas.remove();
  if (active === sweep) active = null;
  if (!active) document.documentElement.classList.remove(SWEEP_CLASS);
}

function seed(i: number, j: number): number {
  let n = (Math.imul(i, 374761393) + Math.imul(j, 668265263)) | 0;
  n = Math.imul(n ^ (n >>> 13), 1274126177);
  n ^= n >>> 16;
  return (n >>> 0) / 4294967296;
}

function drawBand(ctx: CanvasRenderingContext2D, w: number, h: number, r: number, fromDark: boolean, toDark: boolean): void {
  ctx.clearRect(0, 0, w, h);
  ctx.font = "600 16px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  const cols = Math.ceil(w / CELL_PX);
  const rows = Math.ceil(h / CELL_PX);
  const step = Math.floor(r / CELL_PX);
  for (let j = 0; j < rows; j++) {
    for (let i = 0; i < cols; i++) {
      const x = i * CELL_PX + CELL_PX / 2;
      const y = j * CELL_PX + CELL_PX / 2;
      const d = Math.hypot(x, h - y);
      const s = seed(i, j);
      const reach = REACH_BASE_PX + REACH_SPAN_PX * s;
      const gap = Math.abs(d - r);
      if (gap >= reach) continue;
      const alpha = (1 - gap / reach) ** 1.6;
      const onDark = d < r ? toDark : fromDark;
      const palette = seed(j + 7919, i) < 0.22 ? WARM : NEUTRAL;
      const color = onDark ? palette.onDark : palette.onLight;
      const left = x - SQUARE_PX / 2;
      const top = y - SQUARE_PX / 2;
      ctx.fillStyle = color;
      ctx.strokeStyle = color;
      ctx.globalAlpha = alpha * 0.45;
      ctx.fillRect(left, top, SQUARE_PX, SQUARE_PX);
      ctx.globalAlpha = alpha * 0.35;
      ctx.strokeRect(left + 0.5, top + 0.5, SQUARE_PX - 1, SQUARE_PX - 1);
      ctx.globalAlpha = alpha;
      ctx.fillText(GLYPHS[(Math.floor(s * GLYPHS.length) + step) % GLYPHS.length], x, y + 0.5);
    }
  }
  ctx.globalAlpha = 1;
}

export function sweepThemeChange(toDark: boolean, apply: () => void): void {
  if (active) {
    // A selection during the sweep cancels it and takes effect immediately.
    const previous = active;
    finish(previous);
    previous.transition?.skipTransition();
    apply();
    return;
  }
  const root = document.documentElement;
  const fromDark = root.classList.contains("dark");
  if (toDark === fromDark || typeof document.startViewTransition !== "function" ||
      matchMedia("(prefers-reduced-motion: reduce)").matches) {
    apply();
    return;
  }
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    apply();
    return;
  }
  canvas.className = "theme-sweep-canvas";
  canvas.setAttribute("aria-hidden", "true");
  const sweep: Sweep = { canvas, frame: 0 };
  active = sweep;
  root.classList.add(SWEEP_CLASS);

  const transition = document.startViewTransition(() => {
    if (active !== sweep) return;
    flushSync(apply);
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.ceil(innerWidth * dpr);
    canvas.height = Math.ceil(innerHeight * dpr);
    document.body.appendChild(canvas);
  });
  sweep.transition = transition;

  transition.ready.then(() => {
    if (active !== sweep) return;
    const w = innerWidth;
    const h = innerHeight;
    // The drawn grid extent (not the viewport) bounds every cell-center
    // distance, so ending this far out leaves no band cell on the last frame.
    const radius = Math.hypot(Math.ceil(w / CELL_PX) * CELL_PX, Math.ceil(h / CELL_PX) * CELL_PX) + EXIT_PAD_PX;
    const reveal = root.animate(
      { clipPath: ["circle(0px at 0% 100%)", `circle(${radius}px at 0% 100%)`] },
      { duration: DURATION_MS, easing: "ease-out", fill: "both", pseudoElement: "::view-transition-new(root)" },
    );
    const dpr = window.devicePixelRatio || 1;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const frame = () => {
      if (active !== sweep) return;
      // The eased progress of the clip animation drives the band: one clock.
      const progress = reveal.effect?.getComputedTiming().progress ?? 1;
      drawBand(ctx, w, h, progress * radius, fromDark, toDark);
      if (reveal.playState !== "finished") sweep.frame = requestAnimationFrame(frame);
    };
    frame();
  }).catch(() => {
    // Skipped transitions reject `ready`; `finished` below still cleans up.
  });
  transition.finished.catch(() => {}).finally(() => finish(sweep));
}
