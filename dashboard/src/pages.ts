// pages.ts — the lazily loaded route components, by path.
import { createElement } from "react";
import { ErrorState, Skeleton } from "./components/ui";
import { splitPage, type Page } from "./lib/routes";

const Loading = () => createElement(Skeleton, { className: "h-64" });
const LoadFailed = () =>
  createElement(ErrorState, { message: "This page could not be loaded. The server may have been updated.", onRetry: () => window.location.reload() });

export const PAGES: Record<string, Page> = {
  "/": splitPage(() => import("./pages/Dashboard"), Loading, LoadFailed),
  "/graph": splitPage(() => import("./pages/GraphExplorer"), Loading, LoadFailed),
  "/insights": splitPage(() => import("./pages/Insights"), Loading, LoadFailed),
  "/security": splitPage(() => import("./pages/Security"), Loading, LoadFailed),
  "/settings": splitPage(() => import("./pages/Settings"), Loading, LoadFailed),
  "/login": splitPage(() => import("./pages/Login"), Loading, LoadFailed),
};

export const preloadPage = (path: string): Promise<void> => PAGES[path]?.preload() ?? Promise.resolve();
