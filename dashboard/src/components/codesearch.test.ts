// codesearch.test.ts — static render of the code search result list.
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { SearchResponse } from "../api";
import { SearchResults } from "./CodeSearch";

const hit = { function_id: "f2", label: "charge_card", file_path: "src/pay.py", start_line: 50, score: 0.8, risk_score: 0.7 };
const render = (data: SearchResponse) => renderToStaticMarkup(createElement(SearchResults, { data, onSelect: () => undefined }));

describe("code search results", () => {
  it("lists hits with their location", () => {
    const html = render({ semantic: true, indexed: 2, total: 2, results: [hit] });
    expect(html).toContain("charge_card");
    expect(html).toContain("src/pay.py:50");
    expect(html).not.toContain("words only");
  });

  it("says when results are lexical, partial or empty", () => {
    const html = render({ semantic: false, hint: "run ollama pull m", indexed: 1, total: 3, results: [] });
    expect(html).toContain("run ollama pull m");
    for (const text of ["words only", "1 of 3 functions", "No functions found"]) expect(html).toContain(text);
  });
});
