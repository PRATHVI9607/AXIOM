// glossary.ts — plain-language definitions shown in info tooltips and "what this fixes" text (what it is, how computed, good vs bad).
export const TIP = {
  health: "Share of code without risky patterns. Above 0.9 is healthy; below 0.7 needs attention.",
  risk: "How likely a function is to fail or be exploited, from 0 to 1. Critical: user input reaches a dangerous call. Critical is 0.85 and up, High 0.70 and up (the CI gate), Medium 0.40 and up. Computed from risky patterns plus capped complexity.",
  blast: "Functions that break if this one fails. Found by following callers upstream; fewer is safer.",
  breakIt: "Copies your project, makes this function fail in the copy and runs your tests there. What fails is proven, not predicted. Local servers only.",
  distribution: "How many functions fall in each risk band. Most should be Low; Critical and High are the ones to fix first.",
  trend: "Change in the health score over the last 7 and 30 days. Up is better.",
  dead: "Dead-code candidates. Functions no entry point reaches in the call graph; high confidence means the name appears nowhere else. Unproven: check before deleting.",
  cycles: "Groups of files whose functions call each other in a loop. Zero is best; each one makes changes ripple.",
  clones: "Groups of near-identical code. Computed from token similarity; fewer is better.",
  modules: "Files grouped by how they depend on each other. Unstable files depend on many others and change often.",
  hotspot: "Functions many others depend on, scored from importance, bridging position and risk. High scores deserve tests first.",
  pagerank: "Importance from incoming calls, weighted by who calls. Higher means more code depends on it.",
  betweenness: "How often this function sits on the call path between others. High means a bridge; failures cross it.",
  fanIn: "Functions that call this one. High means widely used.",
  fanOut: "Functions this one calls. High means many things can make it fail.",
  confidence: "How sure the analysis is. High: no references found anywhere. Low: may be used dynamically.",
  instability: "Outgoing dependencies divided by all dependencies, 0 to 1. Near 0 is stable, near 1 changes often.",
  verified:
    "Checks passed: the patched file compiles and the fixed pattern no longer matches. An LLM patch also behaved like the original in sandboxed tests. This is not proof that the fix is right: read the diff.",
  analysis: "When the project was last fully analyzed. Re-run after large changes.",
} as const;

export const FIXES: Record<string, string> = {
  sql_injection: "Stops attackers changing your query: values are passed as parameters instead of pasted into the SQL text.",
  command_injection: "Stops input from running arbitrary shell commands: the command is passed as a list without a shell.",
  deserialization: "Stops untrusted data from running code while it is loaded: uses a safe loader.",
  path_traversal: "Stops ../ tricks from reading files outside the intended folder.",
  hardcoded_credentials: "Moves a secret out of source code so it cannot leak through the repository.",
  unchecked_null: "Prevents a crash when a value is missing by checking for None first.",
  race_condition: "Prevents two threads corrupting shared state by guarding the update.",
  unsafe_eval: "Stops text from being run as code: replaced with a safe parser.",
  weak_hash: "Replaces a hash that attackers can break with a strong one.",
  bare_except: "Stops hiding real errors: only the intended exception type is caught.",
};

export const SIGNAL_TEXT: Record<string, string> = {
  shell_injection: "Input can reach a shell command",
  command_injection: "Input can reach a shell command",
  sql_injection: "Input can reach a SQL query",
  path_traversal: "Input can pick which file is opened",
  unsafe_eval: "Runs text as code",
  deserialization: "Loads untrusted data unsafely",
  hardcoded_credentials: "Secret stored in source",
  shell_c: "Input can reach a shell (sh -c)",
  template_write: "Input is saved into a template file",
  dom_xss: "URL data is written into the page",
};

/** Human sentence for a risk signal, falling back to the raw name with spaces. */
export const signalText = (s: string): string => SIGNAL_TEXT[s] ?? s.replace(/_/g, " ");

/** One entry per risk signal, shared by the overview, graph list and function panel: what it is, why it matters, what to do. */
export interface SignalInfo {
  title: string;
  why: string;
  fix: string;
}
export const SIGNAL_INFO: Record<string, SignalInfo> = {
  shell_injection: { title: "Shell command injection", why: "Input can end up inside a shell command, so an attacker could run their own commands.", fix: "Pass the command as a list of arguments and avoid shell=True." },
  command_injection: { title: "Command injection", why: "Input can end up inside a shell command, so an attacker could run their own commands.", fix: "Pass the command as a list of arguments and avoid shell=True." },
  sql_injection: { title: "SQL injection", why: "Input is pasted into a SQL query, so an attacker could read or change your data.", fix: "Use parameterized queries instead of building the SQL text." },
  path_traversal: { title: "Path traversal", why: "Input chooses which file is opened, so ../ tricks could reach files outside the intended folder.", fix: "Resolve the path and check it stays inside the allowed folder." },
  unsafe_eval: { title: "Runs text as code", why: "eval/exec on text lets whoever controls the text run code.", fix: "Use a safe parser (for example ast.literal_eval or json)." },
  deserialization: { title: "Unsafe deserialization", why: "Loading untrusted data with pickle/yaml.load can run code while it loads.", fix: "Use a safe loader such as json or yaml.safe_load." },
  hardcoded_credentials: { title: "Secret in source", why: "A password or key in code leaks with the repository.", fix: "Move it to an environment variable or secret store and rotate it." },
};
export const COMPLEXITY_INFO: SignalInfo = {
  title: "Size and branching",
  why: "Long, branchy functions hide bugs. Alone this can add at most 0.15.",
  fix: "Split into smaller functions.",
};
export const RUNTIME_INFO: SignalInfo = {
  title: "Runtime activity (eBPF)",
  why: "Live tracing saw this function doing sensitive work. Adds at most 0.10.",
  fix: "Check what it touches at runtime; static-only runs show none.",
};
export const TAINT_TEXT = {
  tainted: "reachable from request data",
  constant: "constant arguments, lower risk",
} as const;
