// theme.ts — light, dark or the system's choice: kept in this browser, set on <html>, announced to the canvases.
import { useSyncExternalStore } from "react";

export type ThemeChoice = "system" | "light" | "dark";
export type Theme = "light" | "dark";
export const THEMES: readonly ThemeChoice[] = ["system", "light", "dark"];

const KEY = "axiom_theme";
const listeners = new Set<() => void>();
const prefersLight = (): MediaQueryList => window.matchMedia("(prefers-color-scheme: light)");

export function themeChoice(): ThemeChoice {
  const saved = localStorage.getItem(KEY);
  return saved === "light" || saved === "dark" ? saved : "system";
}

export const resolve = (choice: ThemeChoice, systemIsLight: boolean): Theme => (choice === "system" ? (systemIsLight ? "light" : "dark") : choice);

export const theme = (): Theme => resolve(themeChoice(), prefersLight().matches);

function apply(): void {
  document.documentElement.dataset.theme = theme();
  listeners.forEach((f) => f());
}

export function setTheme(choice: ThemeChoice): void {
  if (choice === "system") localStorage.removeItem(KEY);
  else localStorage.setItem(KEY, choice);
  apply();
}

/** Call once before the first render, so the page never flashes the other theme. */
export function startTheme(): void {
  apply();
  prefersLight().addEventListener("change", apply);
  window.addEventListener("storage", (e) => e.key === KEY && apply()); // another tab
}

const subscribe = (f: () => void): (() => void) => {
  listeners.add(f);
  return () => void listeners.delete(f);
};
export const useTheme = (): Theme => useSyncExternalStore(subscribe, theme);
export const useThemeChoice = (): ThemeChoice => useSyncExternalStore(subscribe, themeChoice);

/** The current value of a colour token, for canvases. */
export const token = (name: string): string => getComputedStyle(document.documentElement).getPropertyValue(`--color-${name}`).trim();
