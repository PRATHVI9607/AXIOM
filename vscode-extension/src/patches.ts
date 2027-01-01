// patches.ts — pure quick-fix helpers: patch selection by line, labels, staleness and strict unified-diff apply.

/** Fields of the backend `PatchOut` the extension uses. */
export interface Patch {
  patch_id: string;
  pattern: string;
  line: number | null;
  verified: boolean;
  diff: string | null;
  description: string | null;
  source: "template" | "llm";
}

export interface LineSpan {
  start_line: number;
  end_line: number;
}

/** Previewable patches on `line` (1-based); with `fn`, every patch inside that function. Verified first. */
export function selectPatches(patches: readonly Patch[], line: number, fn?: LineSpan): Patch[] {
  return patches
    .filter((p) => !!p.diff && p.line !== null && (p.line === line || (!!fn && p.line >= fn.start_line && p.line <= fn.end_line)))
    .sort((a, b) => Number(b.verified) - Number(a.verified) || (a.line ?? 0) - (b.line ?? 0));
}

export function fixLabel(p: Patch): string {
  const llm = p.source === "llm" ? ", LLM" : "";
  return p.verified ? `AXIOM: Apply fix, checks passed, not proof (${p.pattern}${llm})` : `AXIOM: Show fix diff (${p.pattern}, unverified${llm})`;
}

/** True when the document no longer holds the text the patch was generated from. */
export function isStale(current: string, generatedFrom: string): boolean {
  return current !== generatedFrom;
}

// Same line boundaries as Python's str.splitlines(keepends=True), which the backend diffs with.
const LINES = /[^\n\r\v\f\x1c-\x1e\x85\u2028\u2029]*(?:\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029])|[^\n\r\v\f\x1c-\x1e\x85\u2028\u2029]+$/g;
const splitLines = (s: string): string[] => s.match(LINES) ?? [];

/** Apply the backend's whole-file unified diff to `source`; null unless every hunk matches exactly (no fuzz). */
export function applyUnifiedDiff(source: string, diff: string): string | null {
  const text = source.replace(/\r\n?/g, "\n"); // the backend reads with universal newlines
  const old = splitLines(text.endsWith("\n") ? text : `${text}\n`);
  // Editors hide the BOM the file (and so the diff) starts with.
  const rows = splitLines(diff.replace(/^([ +-])\uFEFF/gm, "$1"));
  const out: string[] = [];
  let done = 0; // lines of `old` already consumed
  let i = rows.findIndex((r) => r.startsWith("@@"));
  if (i < 0) return null;
  while (i < rows.length) {
    const head = /^@@ -(\d+)(?:,(\d+))? \+\d+(?:,(\d+))? @@/.exec(rows[i++]);
    if (!head) return null;
    let remove = Number(head[2] ?? 1);
    let add = Number(head[3] ?? 1);
    const start = remove === 0 ? Number(head[1]) : Number(head[1]) - 1;
    if (start < done || start > old.length) return null;
    out.push(...old.slice(done, start));
    done = start;
    while (remove > 0 || add > 0) {
      const row = rows[i++];
      if (row === undefined) return null;
      const tag = row[0];
      const body = row.slice(1);
      if (tag !== " " && tag !== "-" && tag !== "+") return null;
      if (tag !== "+") {
        if (old[done] !== body) return null;
        done++;
        remove--;
      }
      if (tag !== "-") {
        out.push(body);
        add--;
      }
    }
  }
  const result = [...out, ...old.slice(done)].join("");
  return text.endsWith("\n") ? result : result.replace(/\n$/, "");
}
