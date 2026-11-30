// Insights.tsx — static-analysis insights: overview, dead code, cycles, hotspots, module matrix, duplicates; refetches on health_update.
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { CaretDownIcon, CaretRightIcon, ScissorsIcon, XIcon } from "@phosphor-icons/react";
import {
  api,
  ApiError,
  describeError,
  type CloneGroup,
  type Confidence,
  type Cycle,
  type DeadCode,
  type FunctionAnalysis,
  type FunctionDetail,
  type Hotspot,
  type InsightsSummary,
} from "../api";
import DiffView from "../components/DiffView";
import FunctionPanel from "../components/FunctionPanel";
import ModuleMatrix from "../components/ModuleMatrix";
import { EmptyState, ErrorState, Explainer, InfoTip, PageHeader, Skeleton, StatTile, Why, WhyButton, WhyDetails } from "../components/ui";
import { TIP } from "../lib/glossary";
import { useApp } from "../context";
import { unifiedDiff } from "../lib/diff";
import { cycleEdges, scoreParts } from "../lib/insights";

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "dead", label: "Dead code" },
  { id: "cycles", label: "Cycles" },
  { id: "hotspots", label: "Hotspots" },
  { id: "modules", label: "Modules" },
  { id: "duplicates", label: "Duplicates" },
] as const;
type TabId = (typeof TABS)[number]["id"];

/** Fetch for a tab; refetches on live health_update and token entry. */
function useInsight<T>(fetcher: (pid: string) => Promise<T>) {
  const { projectId, socket, epoch } = useApp();
  const [data, setData] = useState<T | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const fetchRef = useRef(fetcher);
  fetchRef.current = fetcher;
  const load = useCallback(async () => {
    if (!projectId) return;
    setLoading(true);
    setErr(null);
    try {
      setData(await fetchRef.current(projectId));
    } catch (e) {
      setErr(e);
    } finally {
      setLoading(false);
    }
  }, [projectId]);
  useEffect(() => {
    void load();
  }, [load, socket.version, epoch]);
  return { data, err, loading, reload: () => void load() };
}

/** Shared loading / 409 / error / empty handling around a tab body. */
function Async<T>({ q, empty, children }: { q: ReturnType<typeof useInsight<T>>; empty?: (d: T) => boolean; children: (d: T) => ReactNode }) {
  if (q.err) {
    if (q.err instanceof ApiError && q.err.status === 409)
      return (
        <EmptyState
          icon={<ScissorsIcon size={40} weight="thin" />}
          title="Analyze the project first"
          hint={<>Insights need an analysis graph. Run <code className="font-mono text-slate-200">axiom analyze .</code> (or start <code className="font-mono text-slate-200">axiom serve</code> and scan from VS Code), then check again.</>}
          action={<button type="button" onClick={q.reload} className="rounded-md bg-accent px-3 py-2 text-xs font-medium text-accent-fg">Check again</button>}
        />
      );
    return <ErrorState message={describeError(q.err)} onRetry={q.reload} />;
  }
  if (!q.data) return <div aria-busy="true" className="space-y-3"><Skeleton className="h-16" /><Skeleton className="h-40" /></div>;
  if (empty?.(q.data)) return <EmptyState icon={<ScissorsIcon size={40} weight="thin" />} title="Nothing found" hint="This analysis found no issues of this kind. Nothing to do here." />;
  return <>{children(q.data)}</>;
}

const CONF_CLS: Record<Confidence, string> = { high: "text-risk-crit", medium: "text-risk-med", low: "text-slate-300" };

function Overview() {
  const q = useInsight<InsightsSummary>(api.insightsSummary);
  return (
    <Async q={q}>
      {(s) => (
        <div className="space-y-6">
        <Explainer finds="A snapshot of structural problems in your code." matters="Counts show how much cleanup is waiting and where coupling is worst." todo="Open a tab above to see each item and how to fix it." />
        <div className="grid grid-cols-2 gap-6 lg:grid-cols-4" data-testid="overview-tiles">
          <StatTile label="Dead functions" info={TIP.dead} value={s.dead.high + s.dead.medium + s.dead.low} hint={`${s.dead.high} high, ${s.dead.medium} medium, ${s.dead.low} low`} tone={s.dead.high ? "bad" : "default"} />
          <StatTile label="Unused imports" info="Imports a file never uses. Safe to delete; fewer is cleaner." value={s.unusedImports} />
          <StatTile label="Dead files" info="Files nothing imports. Zero is best." value={s.deadFiles} />
          <StatTile label="Call cycles" info={TIP.cycles} value={s.cycles} hint={s.cycles ? `largest spans ${s.largestCycle} files` : undefined} tone={s.cycles ? "bad" : "good"} />
          <StatTile label="Duplicate groups" info={TIP.clones} value={s.cloneGroups} hint={`${s.duplicatedLines} duplicated lines`} />
          <StatTile label="Top hotspot" info={TIP.hotspot} value={<span className="break-all text-sm">{s.topHotspot}</span>} />
          <StatTile label="Modules" info={TIP.modules} value={s.modules} />
          <StatTile label="Most unstable file" info={TIP.instability} value={<span className="break-all text-sm">{s.mostUnstable}</span>} />
        </div>
        </div>
      )}
    </Async>
  );
}

function DeadCodeTab({ onOpen }: { onOpen: (id: string) => void }) {
  const q = useInsight<DeadCode>((p) => api.deadCode(p));
  const [min, setMin] = useState<Confidence>("medium");
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const rank: Record<Confidence, number> = { high: 3, medium: 2, low: 1 };
  const groups = useMemo(() => {
    const m = new Map<string, DeadCode["functions"]>();
    for (const f of q.data?.functions ?? []) if (rank[f.confidence] >= rank[min]) m.set(f.file_path, [...(m.get(f.file_path) ?? []), f]);
    return [...m].sort((a, b) => b[1].length - a[1].length);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q.data, min]);
  const toggle = (f: string) => setClosed((s) => (s.has(f) ? new Set([...s].filter((x) => x !== f)) : new Set(s).add(f)));
  return (
    <Async q={q} empty={(d) => !d.functions.length && !d.unusedImports.length && !d.deadFiles.length}>
      {(d) => (
        <div className="space-y-6">
          <Explainer finds="Functions, imports and files that nothing uses." matters="Dead code costs upkeep and hides the logic that matters." todo="Delete high-confidence items; check low ones for dynamic use first." />
          <div role="group" aria-label="Minimum confidence" className="flex flex-wrap items-center gap-2 text-sm text-slate-300">
            Show confidence at least
            <span className="inline-flex items-center gap-2">
              {(["high", "medium", "low"] as const).map((c) => (
                <button key={c} type="button" aria-pressed={min === c} onClick={() => setMin(c)} className={`rounded-md border px-3 py-1 text-xs transition-colors ${min === c ? "border-accent bg-accent-soft text-accent" : "border-line text-slate-300 hover:border-slate-400"}`}>
                  {c}
                </button>
              ))}
              <InfoTip label="confidence">{TIP.confidence}</InfoTip>
            </span>
          </div>
          <section aria-label="Dead functions" className="space-y-3">
            <h2 className="text-sm font-medium text-slate-100">Dead functions ({groups.reduce((n, g) => n + g[1].length, 0)})</h2>
            {groups.length === 0 && <div className="text-xs text-slate-400">None at this confidence.</div>}
            {groups.map(([file, fns]) => (
              <div key={file} data-testid="dead-group" className="rounded-xl border border-line bg-ink-900">
                <button type="button" aria-expanded={!closed.has(file)} onClick={() => toggle(file)} className="flex h-10 w-full items-center gap-2 px-4 text-left font-mono text-xs text-slate-200">
                  {closed.has(file) ? <CaretRightIcon size={12} /> : <CaretDownIcon size={12} />}
                  {file}
                  <span className="text-slate-400">({fns.length})</span>
                </button>
                {!closed.has(file) && (
                  <ul className="divide-y divide-line border-t border-line">
                    {fns.map((f) => (
                      <li key={f.id || `${f.name}:${f.line}`} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2">
                        <button type="button" onClick={() => onOpen(f.id)} className="flex min-w-0 flex-1 items-baseline gap-3 text-left text-xs">
                          <span className="font-mono text-slate-100">{f.name}</span>
                          <span className="tabular-nums text-slate-400">line {f.line}</span>
                          <span className={`font-medium ${CONF_CLS[f.confidence]}`}>{f.confidence} confidence</span>
                        </button>
                        <Why reason={f.reason} confidence={f.confidence} action={f.confidence === "high" ? "Delete this function." : "Search for dynamic use (reflection, plugins, tests), then delete if none."} />
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            ))}
          </section>
          <section aria-label="Unused imports" className="space-y-3">
            <h2 className="text-sm font-medium text-slate-100">Unused imports ({d.unusedImports.length})</h2>
            <ul className="divide-y divide-line rounded-xl border border-line bg-ink-900 text-xs">
              {d.unusedImports.slice(0, 200).map((i) => (
                <li key={`${i.file_path}:${i.line}:${i.name}`} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2">
                  <span className="font-mono text-slate-100">{i.name}</span>
                  <span className="flex-1 font-mono text-slate-400">{i.file_path}:{i.line}</span>
                  <Why reason={`${i.name} is imported but never referenced in this file.`} confidence={i.confidence} action="Remove the import line." />
                </li>
              ))}
              {d.unusedImports.length === 0 && <li className="px-4 py-3 text-slate-400">None.</li>}
            </ul>
          </section>
          <section aria-label="Dead files" className="space-y-3">
            <h2 className="text-sm font-medium text-slate-100">Dead files ({d.deadFiles.length})</h2>
            <ul className="divide-y divide-line rounded-xl border border-line bg-ink-900 text-xs">
              {d.deadFiles.map((f) => (
                <li key={f.file_path} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2">
                  <span className="font-mono text-slate-100">{f.file_path}</span>
                  <span className="flex-1 tabular-nums text-slate-400">{f.functions} functions</span>
                  <Why reason={f.reason} action="Delete the file, or import it where it is meant to be used." />
                </li>
              ))}
              {d.deadFiles.length === 0 && <li className="px-4 py-3 text-slate-400">None.</li>}
            </ul>
          </section>
        </div>
      )}
    </Async>
  );
}

function CyclesTab() {
  const q = useInsight<Cycle[]>(api.cycles);
  const [sel, setSel] = useState(0);
  return (
    <Async q={q} empty={(d) => d.length === 0}>
      {(cycles) => {
        const c = cycles[Math.min(sel, cycles.length - 1)];
        const edges = cycleEdges(c.path, c.suggestions);
        return (
          <div className="space-y-6">
          <Explainer finds="Files whose functions call each other in a loop." matters="Cycles make changes ripple and can break builds." todo="Cut the highlighted call by moving the shared code into a new module." />
          <div className="grid gap-6 lg:grid-cols-3">
            <ul aria-label="Cycles" className="space-y-2 lg:col-span-1">
              {cycles.map((x, i) => (
                <li key={i}>
                  <button type="button" data-testid="cycle-item" aria-current={i === sel} onClick={() => setSel(i)} className={`w-full rounded-lg border px-3 py-3 text-left text-xs transition-colors ${i === sel ? "border-accent bg-accent-soft" : "border-line hover:border-slate-400"}`}>
                    <span className="font-mono tabular-nums text-slate-100">{x.size} nodes</span>
                    <span className="ml-2 tabular-nums text-slate-400">{x.edges} edges</span>
                    <div className="mt-0.5 truncate font-mono text-slate-400">{x.path.slice(0, 3).join(" > ")}</div>
                  </button>
                </li>
              ))}
            </ul>
            <div className="space-y-6 lg:col-span-2">
              <section aria-label="Suggested cuts" className="rounded-xl border border-risk-crit/40 bg-ink-900 p-5">
                <h2 className="mb-3 flex items-center gap-2 text-sm font-medium text-slate-100">
                  <ScissorsIcon size={16} weight="bold" className="text-risk-crit" aria-hidden /> Break this cycle
                </h2>
                {c.suggestions.length === 0 ? (
                  <div className="text-xs text-slate-400">No single edge removal is suggested for this cycle.</div>
                ) : (
                  <ul className="space-y-2">
                    {c.suggestions.map((s) => (
                      <li key={`${s.source}>${s.target}`} data-testid="cut-suggestion" className="text-sm">
                        <span className="font-mono text-risk-crit">{s.source} {"->"} {s.target}</span>
                        {s.hint && <div className="mt-0.5 text-xs text-slate-300">{s.hint}</div>}
                      </li>
                    ))}
                  </ul>
                )}
              </section>
              <section aria-label="Cycle path" className="rounded-xl border border-line bg-ink-900 p-5">
                <h2 className="mb-3 text-sm font-medium text-slate-100">Path <span className="text-xs font-normal text-slate-400">({c.size} nodes)</span></h2>
                <ol className="space-y-1 font-mono text-xs">
                  {edges.map((e, i) => (
                    <li key={i} data-testid="cycle-edge" data-cut={e.cut} className={`flex items-center gap-2 rounded-md px-2 py-1 ${e.cut ? "border border-risk-crit bg-risk-crit/10 text-risk-crit" : "text-slate-300"}`}>
                      <span>{e.from}</span>
                      <span aria-hidden>{"->"}</span>
                      <span>{e.to}</span>
                      {e.cut && <span className="ml-auto rounded-sm bg-risk-crit px-1.5 py-0.5 text-[10px] font-semibold text-ink-950">cut here</span>}
                    </li>
                  ))}
                </ol>
                {c.nodes.length > c.path.length && <div className="mt-2 text-xs text-slate-400">Example path; the cycle spans {c.nodes.length} nodes.</div>}
              </section>
              <div className="flex flex-wrap gap-2 rounded-xl border border-line bg-ink-900 p-4">
                <span className="text-sm text-slate-100">Why is this a problem?</span>
                <Why reason={`${c.size} files call each other, so a change in any of them can affect all the others.`} confidence={c.suggestions.length ? "High: a single edge cut breaks the loop" : "Medium: no single cut found"} action={c.suggestions[0]?.hint ?? "Move shared code into a new module that both sides import."} />
              </div>
            </div>
          </div>
          </div>
        );
      }}
    </Async>
  );
}

type SortKey = "score" | "pagerank" | "betweenness" | "risk_score" | "fan_in" | "fan_out";
const BAR = { pagerank: "bg-accent", betweenness: "bg-risk-med", risk: "bg-risk-crit" } as const;

function HotspotsTab({ onOpen }: { onOpen: (id: string) => void }) {
  const q = useInsight<Hotspot[]>(api.hotspots);
  const [key, setKey] = useState<SortKey>("score");
  const [dir, setDir] = useState<1 | -1>(-1);
  const [why, setWhy] = useState<string | null>(null);
  const rowId = (h: Hotspot) => h.id || h.name;
  const rows = useMemo(() => {
    const data = q.data ?? [];
    const parts = scoreParts(data);
    return data.map((h, i) => ({ h, p: parts[i] })).sort((a, b) => dir * (a.h[key] - b.h[key]));
  }, [q.data, key, dir]);
  const head = (k: SortKey, label: string, tip: string) => (
    <th aria-sort={key === k ? (dir === 1 ? "ascending" : "descending") : "none"} className="px-3 py-3 text-right font-normal">
      <span className="inline-flex items-center justify-end gap-2">
        <button type="button" onClick={() => (key === k ? setDir((d) => (d === 1 ? -1 : 1)) : (setKey(k), setDir(-1)))} className="transition-colors hover:text-slate-100">
          {label}
        </button>
        <InfoTip label={label}>{tip}</InfoTip>
      </span>
    </th>
  );
  return (
    <Async q={q} empty={(d) => d.length === 0}>
      {() => (
        <div className="space-y-6">
        <Explainer finds="Functions that many others depend on." matters="A bug in a hotspot spreads far, so these deserve tests and review first." todo="Start at the top of the list; use Why? to see what makes each one a hotspot." />
        <div className="overflow-x-auto rounded-xl border border-line bg-ink-900">
          <div className="flex flex-wrap gap-x-6 gap-y-1 border-b border-line px-4 py-3 text-xs text-slate-300">
            <span className="inline-flex items-center gap-2"><span className={`inline-block h-2 w-2 rounded-full ${BAR.pagerank}`} />Importance (pagerank)</span>
            <span className="inline-flex items-center gap-2"><span className={`inline-block h-2 w-2 rounded-full ${BAR.betweenness}`} />Bridge role (betweenness)</span>
            <span className="inline-flex items-center gap-2"><span className={`inline-block h-2 w-2 rounded-full ${BAR.risk}`} />Risk</span>
          </div>
          <table aria-label="Hotspots" className="w-full text-left text-xs">
            <thead className="border-b border-line text-slate-300">
              <tr>
                <th className="px-3 py-3 font-normal">Function</th>
                {head("score", "Score", TIP.hotspot)}
                <th className="px-3 py-3 font-normal">Parts</th>
                {head("pagerank", "PageRank", TIP.pagerank)}
                {head("betweenness", "Betweenness", TIP.betweenness)}
                {head("risk_score", "Risk", TIP.risk)}
                {head("fan_in", "In", TIP.fanIn)}
                {head("fan_out", "Out", TIP.fanOut)}
                <th className="px-3 py-3 font-normal"><span className="sr-only">Details</span></th>
              </tr>
            </thead>
            <tbody>
              {rows.map(({ h, p }) => (
                <Fragment key={h.id || h.name}>
                <tr data-testid="hotspot-row" className="border-b border-line/60 align-top">
                  <td className="px-3 py-3">
                    <button type="button" onClick={() => onOpen(h.id)} className="text-left font-mono text-slate-100 transition-colors hover:text-accent">{h.name}</button>
                    <div className="font-mono text-[11px] text-slate-400">{h.file_path}</div>
                  </td>
                  <td className="px-3 py-3 text-right font-mono tabular-nums text-slate-100">{h.score.toFixed(2)}</td>
                  <td className="px-3 py-3">
                    <div role="img" aria-label={`pagerank ${p.pagerank.toFixed(2)}, betweenness ${p.betweenness.toFixed(2)}, risk ${p.risk.toFixed(2)}`} className="flex h-2 w-28 overflow-hidden rounded-sm bg-ink-800">
                      {/* widths are runtime data */}
                      <div className={BAR.pagerank} style={{ width: `${p.pagerank * 100}%` }} />
                      <div className={BAR.betweenness} style={{ width: `${p.betweenness * 100}%` }} />
                      <div className={BAR.risk} style={{ width: `${p.risk * 100}%` }} />
                    </div>
                  </td>
                  <td className="px-3 py-3 text-right font-mono tabular-nums">{h.pagerank.toFixed(4)}</td>
                  <td className="px-3 py-3 text-right font-mono tabular-nums">{h.betweenness.toFixed(3)}</td>
                  <td className="px-3 py-3 text-right font-mono tabular-nums">{h.risk_score.toFixed(2)}</td>
                  <td className="px-3 py-3 text-right font-mono tabular-nums">{h.fan_in}</td>
                  <td className="px-3 py-3 text-right font-mono tabular-nums">{h.fan_out}</td>
                  <td className="px-3 py-3 text-right">
                    <WhyButton open={why === rowId(h)} controls={`why-${rowId(h)}`} onClick={() => setWhy((w) => (w === rowId(h) ? null : rowId(h)))} />
                  </td>
                </tr>
                {why === rowId(h) && (
                  <tr className="border-b border-line/60">
                    <td colSpan={9} className="px-3 pb-3">
                      <WhyDetails
                        id={`why-${rowId(h)}`}
                        reason={`Called by ${h.fan_in} and calls ${h.fan_out} other functions; it sits on ${(h.betweenness * 100).toFixed(1)}% of call paths, so a failure here spreads.`}
                        action={h.risk_score >= 0.7 ? "Fix its risky patterns first (see Security), then add tests." : "Add tests and review changes to it carefully."}
                      />
                    </td>
                  </tr>
                )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
        </div>
      )}
    </Async>
  );
}

function ModulesTab() {
  const q = useInsight(api.modules);
  return (
    <Async q={q} empty={(d) => d.nodes.length === 0}>
      {(d) => (
        <div className="space-y-6">
          <Explainer finds="How files depend on each other, as a grid: each row calls the columns it marks." matters="Dense columns of unstable files are where changes ripple through the project." todo="Split or stabilize files with many incoming marks and high instability." />
          <ModuleMatrix nodes={d.nodes} edges={d.edges} />
        </div>
      )}
    </Async>
  );
}

function DuplicatesTab() {
  const q = useInsight<CloneGroup[]>(api.clones);
  const [picked, setPicked] = useState<Record<string, string[]>>({});
  return (
    <Async q={q} empty={(d) => d.length === 0}>
      {(groups) => (
        <div className="space-y-6">
        <Explainer finds="Groups of near-identical functions." matters="A bug fixed in one copy stays broken in the others." todo="Pick two copies to compare, then merge them into one shared function." />
        <ul className="space-y-6">
          {groups.map((g) => {
            const sel = picked[g.id] ?? [];
            const [a, b] = sel.map((id) => g.members.find((m) => (m.id || `${m.file_path}:${m.start_line}`) === id));
            const mid = (m: (typeof g.members)[number]) => m.id || `${m.file_path}:${m.start_line}`;
            return (
              <li key={g.id} data-testid="clone-group" className="rounded-xl border border-line bg-ink-900 p-5">
                <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-slate-300">
                  <span className="font-medium text-slate-100">{g.members.length} copies</span>
                  <span className="tabular-nums">{(g.similarity * 100).toFixed(0)}% similar, {g.tokens} tokens ({g.kind} clone). Pick two to compare.</span>
                  <span className="flex-1" />
                  <Why reason={`These ${g.members.length} functions share ${(g.similarity * 100).toFixed(0)}% of their code (${g.kind} clone).`} confidence={`${(g.similarity * 100).toFixed(0)}% similarity`} action="Extract the shared logic into one function and call it from each place." />
                </div>
                <ul className="space-y-2">
                  {g.members.map((m) => (
                    <li key={mid(m)}>
                      <label className="flex items-center gap-2 font-mono text-xs text-slate-300">
                        <input
                          type="checkbox"
                          checked={sel.includes(mid(m))}
                          onChange={(e) => setPicked((p) => ({ ...p, [g.id]: e.target.checked ? [...sel, mid(m)].slice(-2) : sel.filter((x) => x !== mid(m)) }))}
                        />
                        {m.name} <span className="text-slate-400">{m.file_path}:{m.start_line}-{m.end_line}</span>
                      </label>
                    </li>
                  ))}
                </ul>
                {a && b && (
                  <div className="mt-3 grid grid-cols-2 gap-2 text-[11px] text-slate-400">
                    <div className="font-mono">{a.file_path}:{a.start_line}</div>
                    <div className="font-mono">{b.file_path}:{b.start_line}</div>
                    <div className="col-span-2">
                      {a.source !== undefined && b.source !== undefined ? (
                        unifiedDiff(a.source, b.source, a.file_path, b.file_path) ? (
                          <DiffView diff={unifiedDiff(a.source, b.source, a.file_path, b.file_path)} />
                        ) : (
                          <div className="text-slate-300">The two copies are identical.</div>
                        )
                      ) : (
                        <div className="text-slate-300">Source text is not included in this response, so there is no diff to show.</div>
                      )}
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
        </div>
      )}
    </Async>
  );
}

export default function Insights() {
  const { projectId } = useApp();
    const [fid, setFid] = useState<string | null>(null);
  const [detail, setDetail] = useState<FunctionDetail | null>(null);
  const [analysis, setAnalysis] = useState<FunctionAnalysis | null>(null);
  const [panelError, setPanelError] = useState<string | null>(null);
  const seq = useRef(0);

  const open = useCallback(
    async (id: string) => {
      if (!projectId || !id) return;
      const n = ++seq.current;
      setFid(id);
      setPanelError(null);
      setDetail(null);
      setAnalysis(null);
      try {
        const [d, a] = await Promise.all([api.functionDetail(projectId, id), api.analyzeFunction(projectId, id)]);
        if (n !== seq.current) return;
        setDetail(d);
        setAnalysis(a);
      } catch (e) {
        if (n === seq.current) setPanelError(describeError(e));
      }
    },
    [projectId],
  );

  const [params, setParams] = useSearchParams();
  const tab: TabId = TABS.find((t) => t.id === params.get("tab"))?.id ?? "overview";
  const setTab = (id: TabId) => setParams(id === "overview" ? {} : { tab: id }, { replace: true });

  return (
    <>
      <PageHeader title="Insights" description="Structural problems in your code, what they mean and how to fix them." />
      {!projectId ? (
        <EmptyState
          icon={<ScissorsIcon size={40} weight="thin" />}
          title="Analyze your project"
          hint={<>Run <code className="font-mono text-slate-200">axiom serve</code>, create a project and analyze it. Insights appear here.</>}
        />
      ) : (
        <div className="space-y-6">
          <div role="tablist" aria-label="Insight categories" className="flex gap-1 overflow-x-auto border-b border-line">
            {TABS.map((t) => (
              <button key={t.id} role="tab" type="button" aria-selected={tab === t.id} onClick={() => setTab(t.id)} className={`-mb-px h-10 shrink-0 border-b-2 px-4 text-sm transition-colors ${tab === t.id ? "border-accent text-slate-100" : "border-transparent text-slate-300 hover:text-slate-100"}`}>
                {t.label}
              </button>
            ))}
          </div>
          <div role="tabpanel" aria-label={TABS.find((t) => t.id === tab)?.label}>
            {tab === "overview" && <Overview />}
            {tab === "dead" && <DeadCodeTab onOpen={(id) => void open(id)} />}
            {tab === "cycles" && <CyclesTab />}
            {tab === "hotspots" && <HotspotsTab onOpen={(id) => void open(id)} />}
            {tab === "modules" && <ModulesTab />}
            {tab === "duplicates" && <DuplicatesTab />}
          </div>
        </div>
      )}
      {fid && projectId && (
        <aside aria-label="Function details" className="fixed inset-y-0 right-0 z-40 w-[420px] max-w-full overflow-y-auto border-l border-line bg-ink-900 p-4 shadow-lg">
          <button type="button" aria-label="Close details" onClick={() => setFid(null)} className="mb-3 grid h-8 w-8 place-items-center rounded-md text-slate-300 transition-colors hover:bg-ink-800">
            <XIcon size={14} weight="bold" />
          </button>
          <FunctionPanel projectId={projectId} detail={detail} analysis={analysis} error={panelError} onSelect={(id) => void open(id)} />
        </aside>
      )}
    </>
  );
}
