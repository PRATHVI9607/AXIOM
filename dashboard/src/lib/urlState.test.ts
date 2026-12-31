// urlState.test.ts — unit tests for URL view state.
import { describe, expect, it } from "vitest";
import { queryString } from "../api";
import { intParam, oneOf, patchParams, scrubbed } from "./urlState";

const p = (s: string) => new URLSearchParams(s);

describe("patchParams", () => {
  it("sets, replaces and removes without touching the rest or the input", () => {
    const prev = p("tab=dead&page=3&fn=a");
    expect(patchParams(prev, { page: 1, fn: null, q: "", sort: "name" }).toString()).toBe("tab=dead&page=1&sort=name");
    expect(prev.toString()).toBe("tab=dead&page=3&fn=a");
  });
});

describe("intParam / oneOf", () => {
  it("falls back on junk and out of range values", () => {
    expect(intParam(p("page=4"), "page", 1)).toBe(4);
    for (const bad of ["", "page=0", "page=-2", "page=1.5", "page=x"]) expect(intParam(p(bad), "page", 1)).toBe(1);
    expect(intParam(p("size=1000"), "size", 25, 1, 200)).toBe(25);
    expect(oneOf(p("t=b"), "t", ["a", "b"], "a")).toBe("b");
    expect(oneOf(p("t=zzz"), "t", ["a", "b"], "a")).toBe("a");
  });
});

describe("scrubbed", () => {
  it("drops the token and keeps the deep link (regression: the whole query was thrown away)", () => {
    expect(scrubbed("/insights", "?token=abc&project=p1&tab=cycles")).toBe("/insights?project=p1&tab=cycles");
    expect(scrubbed("/", "?token=abc")).toBe("/");
  });
});

describe("queryString", () => {
  it("skips unset values and repeats array keys", () => {
    expect(queryString({ limit: 25, offset: 0, q: "", flag: false, focus: ["a", "b"], include: [] })).toBe("?limit=25&focus=a&focus=b");
    expect(queryString({})).toBe("");
  });
});
