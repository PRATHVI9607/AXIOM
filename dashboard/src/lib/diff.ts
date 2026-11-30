// diff.ts — classify unified-diff lines for coloring (pure, unit-tested).
export type DiffKind = "add" | "del" | "hunk" | "meta" | "ctx";

export function classifyDiffLine(line: string): DiffKind {
  if (line.startsWith("+++") || line.startsWith("---")) return "meta";
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("+")) return "add";
  if (line.startsWith("-")) return "del";
  return "ctx";
}

/** Line-level unified diff (LCS, no context trimming) of two small texts; empty string when identical. */
export function unifiedDiff(a: string, b: string, nameA = "a", nameB = "b"): string {
  if (a === b) return "";
  const x = a.split("\n");
  const y = b.split("\n");
  const t = Array.from({ length: x.length + 1 }, () => new Array<number>(y.length + 1).fill(0));
  for (let i = x.length - 1; i >= 0; i--)
    for (let j = y.length - 1; j >= 0; j--) t[i][j] = x[i] === y[j] ? t[i + 1][j + 1] + 1 : Math.max(t[i + 1][j], t[i][j + 1]);
  const out = [`--- ${nameA}`, `+++ ${nameB}`, `@@ -1,${x.length} +1,${y.length} @@`];
  let i = 0;
  let j = 0;
  while (i < x.length || j < y.length) {
    if (i < x.length && j < y.length && x[i] === y[j]) out.push(` ${x[i++]}`), j++;
    else if (j < y.length && (i === x.length || t[i][j + 1] >= t[i + 1][j])) out.push(`+${y[j++]}`);
    else out.push(`-${x[i++]}`);
  }
  return out.join("\n");
}
