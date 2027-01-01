// Insights.tsx — static-analysis insights: overview, dead code, cycles, hotspots, module matrix, duplicates; server-paged, view state in the URL.
import { Fragment, useState, type KeyboardEvent } from "react";
import { Link } from "react-router-dom";
import { CaretDownIcon, CaretRightIcon, ScissorsIcon } from "@phosphor-icons/react";
import { api, type Confidence, type DeadFn, type DeadSection } from "../api";
import { CutsNote } from "../components/CutsNote";
import AddProject from "../components/AddProject";
import DiffView from "../components/DiffView";
import ModuleMatrix from "../components/ModuleMatrix";
import Pager, { PAGE_SIZES } from "../components/Pager";
import QueryView from "../components/QueryView";
import { EmptyState, Explainer, InfoTip, PageHeader, StatTile, Why, WhyButton, WhyDetails } from "../components/ui";
import { TIP } from "../lib/glossary";
import { useApp } from "../context";
import { useQuery } from "../hooks/useQuery";
import { useSearchText, useUrlParams } from "../hooks/useUrlParams";
import { unifiedDiff } from "../lib/diff";
import { cycleEdges } from "../lib/insights";
import { TABS, type TabId } from "../lib/tabs";
import { intParam, oneOf } from "../lib/urlState";


const ICON = <ScissorsIcon size={40} weight="thin" />;
const NOT_ANALYZED = { title: "Analyze the project first", hint: "Insights need an analysis graph. Scan the project from VS Code (AXIOM: Scan workspace), then check again." };

/** Page and page size of the current list, from the URL. */
function usePaging(fallback = PAGE_SIZES[0] as number) {
  const [params, patch] = useUrlParams();
  const page = intParam(params, "page", 1);
  const size = intParam(params, "size", fallback, 1, 200);
  return { params, patch, page, size, offset: (page - 1) * size };
}

/** Search box bound to the URL's `q`, so a shared link restores it. */
function Filter({ label }: { label: string }) {
  const [, patch] = useUrlParams();
  const [text, setText] = useSearchText((q) => patch({ q, page: null }));
  return <input type="search" aria-label={label} placeholder={label} value={text} onChange={(e) => setText(e.target.value)} className="h-9 w-64 rounded-md border border-line bg-ink-850 px-3 text-sm text-slate-200 placeholder:text-slate-500" />;
}

const CONF_CLS: Record<Confidence, string> = { high: "text-risk-crit", medium: "text-risk-med", low: "text-slate-300" };

function Overview() {
  const q = useQuery("summary", api.insightsSummary);
  const open = (tab: TabId) => `?tab=${tab}`;
  return (
    <QueryView q={q} icon={ICON} notAnalyzed={NOT_ANALYZED}>
      {(s) => (
        <div className="space-y-6">
          <Explainer finds="A snapshot of structural problems in your code." matters="Counts show how much cleanup is waiting and where coupling is worst." todo="Open a tab above to see each item and how to fix it." />
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4" data-testid="overview-tiles">
            <StatTile label="Dead functions" info={TIP.dead} value={<Link to={open("dead")} className="hover:underline">{s.dead.high + s.dead.medium + s.dead.low}</Link>} hint={`${s.dead.high} high, ${s.dead.medium} medium, ${s.dead.low} low`} tone={s.dead.high ? "bad" : "default"} />
            <StatTile label="Unused imports" info="Imports a file never uses. Safe to delete; fewer is cleaner." value={s.unusedImports} />
            <StatTile label="Dead files" info="Files nothing imports. Zero is best." value={s.deadFiles} />
            <StatTile label="Call cycles" info={TIP.cycles} value={<Link to={open("cycles")} className="hover:underline">{s.cycles}</Link>} hint={s.cycles ? `largest spans ${s.largestCycle} files` : undefined} tone={s.cycles ? "bad" : "good"} />
            <StatTile label="Duplicate groups" info={TIP.clones} value={<Link to={open("duplicates")} className="hover:underline">{s.cloneGroups}</Link>} hint={`${s.duplicatedLines} duplicated lines`} />
            <StatTile label="Top hotspot" info={TIP.hotspot} value={<Link to={open("hotspots")} className="break-all text-sm hover:underline">{s.topHotspot}</Link>} />
            <StatTile label="Modules" info={TIP.modules} value={<Link to={open("modules")} className="hover:underline">{s.modules}</Link>} />
            <StatTile label="Most unstable file" info={TIP.instability} value={<span className="break-all text-sm">{s.mostUnstable}</span>} />
          </div>
        </div>
      )}
    </QueryView>
  );
}

const SECTIONS: { id: DeadSection; label: string }[] = [
  { id: "functions", label: "Dead functions" },
  { id: "unused_imports", label: "Unused imports" },
  { id: "dead_files", label: "Dead files" },
];
const DEAD_SORTS = ["file", "confidence", "name"] as const;
const chip = (on: boolean) =>
  `rounded-md border px-3 py-1 text-xs transition-colors ${on ? "border-accent bg-accent-soft text-accent" : "border-line text-slate-300 hover:border-slate-400"}`;

function DeadCodeTab() {
  const { openFunction } = useApp();
  const { params, patch, page, size, offset } = usePaging(50);
  const min = oneOf<Confidence>(params, "conf", ["high", "medium", "low"], "medium");
  const section = oneOf<DeadSection>(params, "sec", ["functions", "unused_imports", "dead_files"], "functions");
  const sort = oneOf(params, "sort", DEAD_SORTS, "file");
  const search = params.get("q") ?? "";
  const q = useQuery(`dead|${section}|${min}|${sort}|${search}|${page}|${size}`, (p) =>
    api.deadCode(p, { section, minConfidence: min, sort, order: sort === "confidence" ? "desc" : "asc", q: search, limit: size, offset }),
  );
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const toggle = (f: string) => setClosed((s) => (s.has(f) ? new Set([...s].filter((x) => x !== f)) : new Set(s).add(f)));

  return (
    <div className="space-y-4">
      <Explainer finds="Candidates: functions, imports and files that appear unused. Function results are unproven." matters="Dead code costs upkeep and hides the logic that matters." todo="Check each candidate for outside or dynamic use before you delete it." />
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
        <div role="group" aria-label="Kind of dead code" className="flex flex-wrap gap-2">
          {SECTIONS.map((s) => (
            <button key={s.id} type="button" aria-pressed={section === s.id} onClick={() => patch({ sec: s.id === "functions" ? null : s.id, page: null })} className={chip(section === s.id)}>
              {s.label}
              {q.data && <span className="ml-2 tabular-nums">{q.data.total[s.id]}</span>}
            </button>
          ))}
        </div>
        <div role="group" aria-label="Minimum confidence" className="flex flex-wrap items-center gap-2 text-sm text-slate-300">
          At least
          <span className="inline-flex items-center gap-2">
            {(["high", "medium", "low"] as const).map((c) => (
              <button key={c} type="button" aria-pressed={min === c} onClick={() => patch({ conf: c === "medium" ? null : c, page: null })} className={chip(min === c)}>
                {c}
              </button>
            ))}
            <InfoTip label="confidence">{TIP.confidence}</InfoTip>
          </span>
        </div>
        <label className="flex items-center gap-2 text-sm text-slate-300">
          Sort by
          <select value={sort} onChange={(e) => patch({ sort: e.target.value === "file" ? null : e.target.value, page: null })} className="h-9 rounded-md border border-line bg-ink-850 px-2 text-sm text-slate-200">
            <option value="file">File</option>
            <option value="confidence">Confidence</option>
            <option value="name">Name</option>
          </select>
        </label>
        <Filter label="Filter by name or path" />
      </div>
      <QueryView q={q} icon={ICON} notAnalyzed={NOT_ANALYZED}>
        {(d) => {
          // consecutive rows of one file share a group, so the server's order is kept
          const groups: [string, DeadFn[]][] = [];
          for (const f of d.functions) {
            const last = groups[groups.length - 1];
            if (last && last[0] === f.file_path) last[1].push(f);
            else groups.push([f.file_path, [f]]);
          }
          const label = SECTIONS.find((s) => s.id === section)?.label;
          return (
            <section aria-label={label} className="space-y-3">
              <h2 className="text-sm font-medium text-slate-100">
                {label} ({d.total[section]})
              </h2>
              {d.total[section] === 0 && <div className="rounded-xl border border-dashed border-ink-600 px-4 py-6 text-center text-xs text-slate-400">None at this confidence.</div>}
              {section === "functions" &&
                groups.map(([file, fns]) => (
                  <div key={`${file}:${fns[0].line}`} data-testid="dead-group" className="rounded-xl border border-line bg-ink-900">
                    <button type="button" aria-expanded={!closed.has(file)} onClick={() => toggle(file)} className="flex h-10 w-full items-center gap-2 px-4 text-left font-mono text-xs text-slate-200">
                      {closed.has(file) ? <CaretRightIcon size={12} /> : <CaretDownIcon size={12} />}
                      {file}
                      <span className="text-slate-400">({fns.length})</span>
                    </button>
                    {!closed.has(file) && (
                      <ul className="divide-y divide-line border-t border-line">
                        {fns.map((f) => (
                          <li key={f.id || `${f.name}:${f.line}`} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2">
                            <button type="button" onClick={() => openFunction(f.id)} className="flex min-w-0 flex-1 items-baseline gap-3 text-left text-xs">
                              <span className="font-mono text-slate-100">{f.name}</span>
                              <span className="tabular-nums text-slate-400">line {f.line}</span>
                              <span className={`font-medium ${CONF_CLS[f.confidence]}`}>candidate, {f.confidence} confidence</span>
                            </button>
                            <Why reason={f.reason} confidence={f.confidence} action={f.confidence === "high" ? "Check, then delete this function." : "Search for dynamic use (reflection, plugins, tests), then delete if none."} />
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                ))}
              {section === "unused_imports" && d.unusedImports.length > 0 && (
                <ul className="divide-y divide-line rounded-xl border border-line bg-ink-900 text-xs">
                  {d.unusedImports.map((i) => (
                    <li key={`${i.file_path}:${i.line}:${i.name}`} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2">
                      <span className="font-mono text-slate-100">{i.name}</span>
                      <span className="flex-1 font-mono text-slate-400">
                        {i.file_path}:{i.line}
                      </span>
                      <Why reason={`${i.name} is imported but never referenced in this file.`} confidence={i.confidence} action="Remove the import line." />
                    </li>
                  ))}
                </ul>
              )}
              {section === "dead_files" && d.deadFiles.length > 0 && (
                <ul className="divide-y divide-line rounded-xl border border-line bg-ink-900 text-xs">
                  {d.deadFiles.map((f) => (
                    <li key={f.file_path} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2">
                      <span className="font-mono text-slate-100">{f.file_path}</span>
                      <span className="flex-1 tabular-nums text-slate-400">{f.functions} functions</span>
                      <Why reason={f.reason} action="Delete the file, or import it where it is meant to be used." />
                    </li>
                  ))}
                </ul>
              )}
              <Pager total={d.total[section]} page={page} size={size} label={label ?? "Dead code"} onChange={patch} />
            </section>
          );
        }}
      </QueryView>
    </div>
  );
}

function CyclesTab() {
  const { params, patch, page, size, offset } = usePaging();
  const q = useQuery(`cycles|${page}|${size}`, (p) => api.cycles(p, { limit: size, offset }));
  const sel = intParam(params, "c", 0, 0);
  return (
    <QueryView q={q} icon={ICON} notAnalyzed={NOT_ANALYZED} empty={(d) => d.total === 0}>
      {(d) => {
        const cycles = d.items;
        if (cycles.length === 0) return <Pager total={d.total} page={page} size={size} label="Cycles" onChange={patch} />;
        const idx = Math.min(sel, cycles.length - 1);
        const c = cycles[idx];
        const edges = cycleEdges(c.path, c.suggestions);
        return (
          <div className="space-y-6">
          <Explainer finds="Files whose functions call each other in a loop." matters="Cycles make changes ripple and can break builds." todo="Cut the highlighted call by moving the shared code into a new module." />
          <div className="grid gap-6 lg:grid-cols-3">
            <ul aria-label="Cycles" className="space-y-2 lg:col-span-1">
              {cycles.map((x, i) => (
                <li key={i}>
                  <button type="button" data-testid="cycle-item" aria-current={i === idx} onClick={() => patch({ c: i || null })} className={`w-full rounded-lg border px-3 py-3 text-left text-xs transition-colors ${i === idx ? "border-accent bg-accent-soft" : "border-line hover:border-slate-400"}`}>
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
                <CutsNote minimal={c.minimal} />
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
          <Pager total={d.total} page={page} size={size} label="Cycles" onChange={(p) => patch({ ...p, c: null })} />
          </div>
        );
      }}
    </QueryView>
  );
}

const SORT_KEYS = ["score", "pagerank", "betweenness", "risk_score", "fan_in", "fan_out"] as const;
type SortKey = (typeof SORT_KEYS)[number];
const BAR = { pagerank: "bg-accent", betweenness: "bg-risk-med", risk: "bg-risk-crit" } as const;

function HotspotsTab() {
  const { openFunction } = useApp();
  const { params, patch, page, size, offset } = usePaging();
  const key = oneOf(params, "sort", SORT_KEYS, "score");
  const order = oneOf(params, "order", ["asc", "desc"], "desc");
  const search = params.get("q") ?? "";
  const q = useQuery(`hotspots|${key}|${order}|${search}|${page}|${size}`, (p) => api.hotspots(p, { sort: key, order, q: search, limit: size, offset }));
  const [why, setWhy] = useState<string | null>(null);
  const rowId = (h: { id: string; name: string }) => h.id || h.name;
  const sortBy = (k: SortKey) => patch({ sort: k === "score" ? null : k, order: key === k && order === "desc" ? "asc" : null, page: null });
  const head = (k: SortKey, label: string, tip: string) => (
    <th aria-sort={key === k ? (order === "asc" ? "ascending" : "descending") : "none"} className="px-3 py-3 text-right font-normal">
      <span className="inline-flex items-center justify-end gap-2">
        <button type="button" onClick={() => sortBy(k)} className="transition-colors hover:text-slate-100">
          {label}
        </button>
        <InfoTip label={label}>{tip}</InfoTip>
      </span>
    </th>
  );
  return (
    <div className="space-y-4">
      <Explainer finds="Functions that many others depend on." matters="A bug in a hotspot spreads far, so these deserve tests and review first." todo="Start at the top of the list; use Why? to see what makes each one a hotspot." />
      <Filter label="Filter by name or path" />
      <QueryView q={q} icon={ICON} notAnalyzed={NOT_ANALYZED} empty={(d) => d.total === 0 && !search} emptyHint="No function is called often enough to be a hotspot.">
        {(d) => (
        <div className="space-y-4">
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
              {d.items.length === 0 && (
                <tr>
                  <td colSpan={9} className="px-3 py-4 text-slate-400">No hotspot matches this filter.</td>
                </tr>
              )}
              {d.items.map((h) => (
                <Fragment key={h.id || h.name}>
                <tr data-testid="hotspot-row" className="border-b border-line/60 align-top">
                  <td className="px-3 py-3">
                    <button type="button" onClick={() => openFunction(h.id)} className="text-left font-mono text-slate-100 transition-colors hover:text-accent">{h.name}</button>
                    <div className="font-mono text-[11px] text-slate-400">{h.file_path}</div>
                  </td>
                  <td className="px-3 py-3 text-right font-mono tabular-nums text-slate-100">{h.score.toFixed(2)}</td>
                  <td className="px-3 py-3">
                    <div role="img" aria-label={`pagerank ${h.parts.pagerank.toFixed(2)}, betweenness ${h.parts.betweenness.toFixed(2)}, risk ${h.parts.risk.toFixed(2)}`} className="flex h-2 w-28 overflow-hidden rounded-sm bg-ink-800">
                      {/* widths are runtime data */}
                      <div className={BAR.pagerank} style={{ width: `${h.parts.pagerank * 100}%` }} />
                      <div className={BAR.betweenness} style={{ width: `${h.parts.betweenness * 100}%` }} />
                      <div className={BAR.risk} style={{ width: `${h.parts.risk * 100}%` }} />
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
        <Pager total={d.total} page={page} size={size} label="Hotspots" onChange={patch} />
        </div>
        )}
      </QueryView>
    </div>
  );
}

function ModulesTab() {
  const { params, patch, page, size, offset } = usePaging(100);
  const search = params.get("q") ?? "";
  const q = useQuery(`modules|${search}|${page}|${size}`, (p) => api.modules(p, { sort: "coupling", q: search, limit: size, offset }));
  return (
    <div className="space-y-4">
      <Explainer finds="How files depend on each other, as a grid: each row calls the columns it marks." matters="Dense columns of unstable files are where changes ripple through the project." todo="Split or stabilize files with many incoming marks and high instability." />
      <Filter label="Filter by path" />
      <QueryView q={q} icon={ICON} notAnalyzed={NOT_ANALYZED} empty={(d) => d.total === 0 && !search}>
        {(d) => (
          <div className="space-y-4">
            {d.total > d.nodes.length && <p className="text-xs text-slate-400">Most connected files first. The grid shows dependencies among the files on this page.</p>}
            <ModuleMatrix nodes={d.nodes} edges={d.edges} />
            <Pager total={d.total} page={page} size={size} sizes={[50, 100, 200]} label="Modules" onChange={patch} />
          </div>
        )}
      </QueryView>
    </div>
  );
}

function DuplicatesTab() {
  const { params, patch, page, size, offset } = usePaging(10);
  const search = params.get("q") ?? "";
  const q = useQuery(`clones|${search}|${page}|${size}`, (p) => api.clones(p, { q: search, limit: size, offset }));
  const [picked, setPicked] = useState<Record<string, string[]>>({});
  return (
    <div className="space-y-4">
      <Explainer finds="Groups of near-identical functions." matters="A bug fixed in one copy stays broken in the others." todo="Pick two copies to compare, then merge them into one shared function." />
      <Filter label="Filter by name or path" />
      <QueryView q={q} icon={ICON} notAnalyzed={NOT_ANALYZED} empty={(d) => d.total === 0 && !search}>
      {(d) => (
        <div className="space-y-4">
        <ul className="space-y-6">
          {d.items.map((g) => {
            const sel = picked[g.id] ?? [];
            const [a, b] = sel.map((id) => g.members.find((m) => (m.id || `${m.file_path}:${m.start_line}`) === id));
            const mid = (m: (typeof g.members)[number]) => m.id || `${m.file_path}:${m.start_line}`;
            return (
              <li key={g.id} data-testid="clone-group" className="rounded-xl border border-line bg-ink-900 p-5">
                <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-slate-300">
                  <span className="font-medium text-slate-100">{g.memberCount} copies</span>
                  {g.memberCount > g.members.length && <span className="text-slate-400">first {g.members.length} listed</span>}
                  <span className="tabular-nums">{(g.similarity * 100).toFixed(0)}% similar, {g.tokens} tokens ({g.kind} clone). Pick two to compare.</span>
                  <span className="flex-1" />
                  <Why reason={`These ${g.memberCount} functions share ${(g.similarity * 100).toFixed(0)}% of their code (${g.kind} clone).`} confidence={`${(g.similarity * 100).toFixed(0)}% similarity`} action="Extract the shared logic into one function and call it from each place." />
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
        <Pager total={d.total} page={page} size={size} sizes={[10, 25, 50]} label="Duplicate groups" onChange={patch} />
        </div>
      )}
      </QueryView>
    </div>
  );
}

export default function Insights() {
  const { projectId } = useApp();
  const [params, patch] = useUrlParams();
  const tab = oneOf<TabId>(params, "tab", TABS.map((t) => t.id), "overview");
  // each tab has its own filters and paging: a new tab starts clean
  const setTab = (id: TabId) =>
    patch({ tab: id === "overview" ? null : id, page: null, size: null, q: null, sort: null, order: null, sec: null, conf: null, c: null });
  const onArrows = (e: KeyboardEvent<HTMLDivElement>) => {
    const step = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    // From the focused tab, not `tab`: a fast second press lands before the URL change renders.
    const from = TABS.findIndex((t) => `tab-${t.id}` === (e.target as HTMLElement).id);
    const next = TABS[(from + step + TABS.length) % TABS.length].id;
    setTab(next);
    document.getElementById(`tab-${next}`)?.focus();
  };

  return (
    <>
      <PageHeader title="Insights" description="Structural problems in your code, what they mean and how to fix them." />
      {!projectId ? (
        <EmptyState icon={ICON} title="Add your first project" hint="Give AXIOM a folder on the machine running the server. Insights appear here. Or use VS Code: AXIOM: Scan workspace." action={<AddProject />} />
      ) : (
        <div className="space-y-6">
          <div role="tablist" aria-label="Insight categories" onKeyDown={onArrows} className="flex gap-1 overflow-x-auto border-b border-line">
            {TABS.map((t) => (
              <button key={t.id} id={`tab-${t.id}`} role="tab" type="button" aria-selected={tab === t.id} aria-controls="insight-panel" tabIndex={tab === t.id ? 0 : -1} onClick={() => setTab(t.id)} className={`-mb-px h-10 shrink-0 border-b-2 px-4 text-sm transition-colors ${tab === t.id ? "border-accent text-slate-100" : "border-transparent text-slate-300 hover:text-slate-100"}`}>
                {t.label}
              </button>
            ))}
          </div>
          <div id="insight-panel" role="tabpanel" aria-labelledby={`tab-${tab}`}>
            {tab === "overview" && <Overview />}
            {tab === "dead" && <DeadCodeTab />}
            {tab === "cycles" && <CyclesTab />}
            {tab === "hotspots" && <HotspotsTab />}
            {tab === "modules" && <ModulesTab />}
            {tab === "duplicates" && <DuplicatesTab />}
          </div>
        </div>
      )}
    </>
  );
}
