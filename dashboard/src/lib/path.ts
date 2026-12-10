// path.ts — last folder name of an absolute path (POSIX or Windows), used to default the project name.
export function basename(p: string): string {
  const parts = p.replace(/\\/g, "/").split("/").filter(Boolean);
  return parts[parts.length - 1] ?? "";
}
