// routes.ts — code-split pages: fetched once, rendered at once when already here.
import { createElement, useEffect, useState, type ComponentType, type ReactElement } from "react";

export interface Page {
  (): ReactElement;
  /** Fetch the page's chunk ahead of the navigation. */
  preload: () => Promise<void>;
}

/**
 * React.lazy is not used: React holds a Suspense fallback on screen for at least 300 ms, which is
 * far longer than a local chunk takes to arrive.
 */
export function splitPage(load: () => Promise<{ default: ComponentType }>, loading: ComponentType, failed: ComponentType): Page {
  let ready: ComponentType | undefined;
  let pending: Promise<void> | undefined;
  const preload = () =>
    (pending ??= load().then(
      (m) => {
        ready = m.default;
      },
      () => {
        ready = failed;
      },
    ));
  const page = () => {
    const [Component, setComponent] = useState(() => ready);
    useEffect(() => {
      if (!Component) void preload().then(() => setComponent(() => ready));
    }, [Component]);
    return createElement(Component ?? loading);
  };
  return Object.assign(page, { preload });
}
