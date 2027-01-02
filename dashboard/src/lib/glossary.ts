// glossary.ts — plain-language definitions shown in info tooltips and "what this fixes" text (what it is, how computed, good vs bad).
export const TIP = {
  health: "The share of your code without risky patterns, out of 100. Above 90 is healthy; below 70 needs attention.",
  risk: "How dangerous a function is, from 0 to 1. Critical starts at 0.85, High at 0.70, Medium at 0.40. It comes from risky patterns in the code; size adds a little.",
  blast: "Functions that call this one, directly or through others, and would likely fail with it. This is a prediction from reading the code.",
  breakIt: "Makes this function fail in a copy of your project and runs your tests there. What you see really happened. Works on a local server only.",
  distribution: "How many functions are in each risk group. Most should be Low. Start with High.",
  trend: "How the health score changed in the last 7 and 30 days. Up is better.",
  dead: "Functions that nothing seems to call. High confidence means the name appears nowhere else. Check before you delete.",
  cycles: "Files that call each other in a circle, so a change in one can affect all of them. Zero is best.",
  clones: "Groups of functions that are almost the same. Fewer is better.",
  modules: "Files, grouped by how they depend on each other.",
  hotspot: "Functions that much of your code relies on. A mistake here spreads far, so test these first.",
  pagerank: "How much code depends on this function, counting the importance of its callers.",
  betweenness: "How often this function is the link between two others. If it fails, both sides feel it.",
  fanIn: "How many functions call this one.",
  fanOut: "How many functions this one calls.",
  confidence: "High: the name appears nowhere else. Medium: probably unused. Low: may be used in a way AXIOM cannot see.",
  instability: "From 0 to 1. Near 0: others rely on this file, change it with care. Near 1: it relies on many others and can break when they change.",
  verified: "The fixed file compiles and the risky pattern is gone. That does not prove the fix is right, so read the change first.",
  analysis: "When AXIOM last read the whole project.",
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

/** Short name of a risk signal: "SQL injection", never "sql_injection". */
export const signalTitle = (s: string): string => SIGNAL_INFO[s]?.title ?? sentence(s);

/** "bare_except" as a label: "Bare except". */
export const sentence = (s: string): string => s.charAt(0).toUpperCase() + s.slice(1).replace(/_/g, " ");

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
  why: "Long functions with many branches hide bugs.",
  fix: "Split into smaller functions.",
};
export const RUNTIME_INFO: SignalInfo = {
  title: "Activity while running",
  why: "While running, this function opened files, connections or processes.",
  fix: "Check that it should touch what is listed under Runtime.",
};
export const TAINT_TEXT = {
  tainted: "reachable from request data",
  constant: "constant arguments, lower risk",
} as const;
