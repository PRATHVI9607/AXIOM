// runtime.test.ts — static render of the runtime details and tracer status views.
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { RuntimeFunction, RuntimeInfo } from "../api";
import { RuntimeDetails, RuntimeStatus } from "./Runtime";

const fn: RuntimeFunction = {
  function_id: "f1",
  label: "run",
  file_path: "app.py",
  syscall_count: 7,
  categories: { file: 5, net: 2 },
  file_access_count: 4,
  net_connect_count: 2,
  spawn_count: 1,
  priv_esc_count: 0,
  top_paths: ["/etc/hosts"],
};
const status = (enabled: boolean, connected: boolean, functions: RuntimeFunction[] = []) =>
  renderToStaticMarkup(createElement(RuntimeStatus, { info: { tracer: { enabled, connected }, functions } satisfies RuntimeInfo }));

describe("runtime views", () => {
  it("shows counts, categories and paths", () => {
    const html = renderToStaticMarkup(createElement(RuntimeDetails, { fn }));
    for (const text of ["Syscalls", ">7<", "file 5, net 2", "/etc/hosts"]) expect(html).toContain(text);
    expect(renderToStaticMarkup(createElement(RuntimeDetails, { fn: { ...fn, top_paths: [], categories: {} } }))).not.toContain("Top paths");
  });

  it("explains each tracer state", () => {
    expect(status(true, false)).toContain("Tracer not running");
    expect(status(true, false)).toContain("axiom trace");
    expect(status(true, true, [fn])).toContain("1 function has runtime data");
    expect(status(true, true)).not.toContain("axiom trace");
    expect(status(false, false)).toContain("AXIOM_EBPF_ENABLED=true");
  });
});
