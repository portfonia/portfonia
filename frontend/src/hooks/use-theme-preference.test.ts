import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { THEME_STORAGE_KEY } from "@/lib/theme";
import { useThemePreference } from "./use-theme-preference";

let osLight = false;
let reducedMotion = false;
let listeners: Set<() => void>;
let store: Map<string, string>;
beforeEach(() => {
  store = new Map(); listeners = new Set(); osLight = false; reducedMotion = false;
  document.documentElement.className = "dark";
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => store.set(key, value),
    removeItem: (key: string) => store.delete(key),
  });
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("reduced-motion") ? reducedMotion : osLight,
    addEventListener: (_: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
  }));
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  delete (document as { startViewTransition?: unknown }).startViewTransition;
});

type Sweep = { update: () => void; finish: () => void; skipTransition: ReturnType<typeof vi.fn> };
function stubViewTransitions(): Sweep[] {
  const sweeps: Sweep[] = [];
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as CanvasRenderingContext2D);
  Object.assign(document, {
    startViewTransition: (update: () => void) => {
      let finish = () => {};
      const finished = new Promise<void>(resolve => { finish = resolve; });
      const sweep = { update, finish, skipTransition: vi.fn() };
      sweeps.push(sweep);
      return { ready: new Promise(() => {}), finished, updateCallbackDone: finished, skipTransition: sweep.skipTransition };
    },
  });
  return sweeps;
}
const isDark = () => document.documentElement.classList.contains("dark");
const canvasCount = () => document.querySelectorAll("canvas").length;

it("856 A2 stores explicit choices and removes the key for system", () => {
  const { result } = renderHook(useThemePreference);
  act(() => result.current.setPreference("light"));
  expect([store.get(THEME_STORAGE_KEY), document.documentElement.classList.contains("dark"), result.current.preference]).toEqual(["light", false, "light"]);
  act(() => result.current.setPreference("dark"));
  expect([store.get(THEME_STORAGE_KEY), document.documentElement.classList.contains("dark")]).toEqual(["dark", true]);
  osLight = true;
  act(() => result.current.setPreference("system"));
  expect([store.has(THEME_STORAGE_KEY), document.documentElement.classList.contains("dark")]).toEqual([false, false]);
});

it("856 A3 reapplies on OS changes only while following system", () => {
  const { result, unmount } = renderHook(useThemePreference);
  osLight = true;
  act(() => listeners.forEach(listener => listener()));
  expect(document.documentElement.classList.contains("dark")).toBe(false);
  act(() => result.current.setPreference("light"));
  osLight = false;
  act(() => listeners.forEach(listener => listener()));
  expect(document.documentElement.classList.contains("dark")).toBe(false);
  expect(listeners.size).toBe(0);
  act(() => result.current.setPreference("system"));
  expect(listeners.size).toBe(1);
  unmount();
  expect(listeners.size).toBe(0);
});

it("911 R1 sweeps a palette change through a view transition and removes the canvas afterwards", async () => {
  const sweeps = stubViewTransitions();
  const { result } = renderHook(useThemePreference);
  act(() => result.current.setPreference("light"));
  expect([sweeps.length, isDark(), store.has(THEME_STORAGE_KEY)]).toEqual([1, true, false]);
  act(() => sweeps[0].update());
  expect([isDark(), store.get(THEME_STORAGE_KEY), result.current.preference, canvasCount()]).toEqual([false, "light", "light", 1]);
  await act(async () => { sweeps[0].finish(); await Promise.resolve(); });
  expect(canvasCount()).toBe(0);
});

it("911 R2 applies immediately with reduced motion or without view transitions", () => {
  reducedMotion = true;
  const sweeps = stubViewTransitions();
  const { result } = renderHook(useThemePreference);
  act(() => result.current.setPreference("light"));
  expect([sweeps.length, isDark(), canvasCount()]).toEqual([0, false, 0]);
  reducedMotion = false;
  delete (document as { startViewTransition?: unknown }).startViewTransition;
  act(() => result.current.setPreference("dark"));
  expect([isDark(), store.get(THEME_STORAGE_KEY), canvasCount()]).toEqual([true, "dark", 0]);
});

it("911 R2 updates a choice resolving to the displayed palette without a sweep", () => {
  const sweeps = stubViewTransitions();
  const { result } = renderHook(useThemePreference);
  act(() => result.current.setPreference("dark"));
  act(() => result.current.setPreference("system"));
  expect([sweeps.length, isDark(), store.has(THEME_STORAGE_KEY), result.current.preference]).toEqual([0, true, false, "system"]);
});

it("911 R2 lets a mid-sweep selection win and removes the decorative layer", async () => {
  const sweeps = stubViewTransitions();
  const { result } = renderHook(useThemePreference);
  act(() => result.current.setPreference("light"));
  act(() => result.current.setPreference("dark"));
  expect(sweeps[0].skipTransition).toHaveBeenCalled();
  act(() => sweeps[0].update());
  await act(async () => { sweeps[0].finish(); await Promise.resolve(); });
  expect([sweeps.length, isDark(), store.get(THEME_STORAGE_KEY), result.current.preference, canvasCount()]).toEqual([1, true, "dark", "dark", 0]);
});
