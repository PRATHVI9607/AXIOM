// GraphExplorer.tsx — neighbourhood of the riskiest functions; click to expand, blast radius highlight, filters in the URL.
import { useEffect, useMemo, useState } from "react";
import { ArrowsOutIcon, MagnifyingGlassIcon } from "@phosphor-icons/react";
import ForceGraph, { edgeKey } from "../components/ForceGraph";
import Pager from "../components/Pager";
import QueryView from "../components/QueryView";
import { EmptyState, InfoTip, PageHeader, RiskBadge } from "../components/ui";
import { functionReason } from "../lib/explain";
import { TIP } from "../lib/glossary";
import AddProject from "../components/AddProject";
import { api, type GraphNode, type GraphResponse, type Page } from "../api";
import { useApp } from "../context";
import { useQuery } from "../hooks/useQuery";
import { useSearchText, useUrlParams } from "../hooks/useUrlParams";
import { intParam } from "../lib/urlState";

const EMPTY_SET: ReadonlySet<string> = new Set();
const RISKS = [0, 0.4, 0.7, 0.85];
const MAX_EXPANDED = 50;
const LIST_SIZE = 25;

export default function GraphExplorer() {
  const { projectId, panel, breaker, openFunction } = useApp();
  const [params, patch] = useUrlParams();
  const minRisk = RISKS.find((r) => String(r) === params.get("risk")) ?? 0;
  const includeTests = params.get("tests") === "1";
  const page = intParam(params, "page", 1);
  const fid = params.get("fn");
  const [expanded, setExpanded] = useState<string[]>([]);

  const [text, setText, urlQ] = useSearchText((q) => {
    setExpanded([]);
    patch({ q, page: null });
  });
  useEffect(() => setExpanded([]), [projectId]);
  useEffect(() => {
    if (fid) setExpanded((e) => (e.includes(fid) ? e : [...e, fid].slice(-MAX_EXPANDED)));
  }, [fid]);

  const focus = fid && !expanded.includes(fid) ? [...expanded, fid].slice(-MAX_EXPANDED) : expanded;
  const proof = breaker.fid === fid ? breaker.result : null;
  const include = useMemo(() => {
    const seen = proof?.breaks.map((b) => b.function_id) ?? [];
    return [...new Set([...seen, ...(panel.analysis?.blast_radius.flatMap((b) => b.path_ids ?? [b.function_id]) ?? [])])].slice(0, 100);
  }, [panel.analysis, proof]);
  const filters = { q: urlQ, minRisk, includeTests };
  const key = `${urlQ}|${minRisk}|${includeTests}`;
  const graph = useQuery<GraphResponse>(`graph|${key}|${focus.join()}|${include.join()}`, (p) => api.subgraph(p, { ...filters, focus, include }));
  const list = useQuery<Page<GraphNode>>(`functions|${key}|${page}`, (p) => api.functions(p, { ...filters, limit: LIST_SIZE, offset: (page - 1) * LIST_SIZE }));

  const { hNodes, hEdges } = useMemo(() => {
    if (proof && fid) {
      const broke = new Set([fid, ...proof.breaks.map((b) => b.function_id)]);
      const between = (graph.data?.edges ?? []).filter((e) => broke.has(e.source) && broke.has(e.target));
      return { hNodes: broke, hEdges: new Set(between.map((e) => edgeKey(e.source, e.target))) };
    }
    if (!panel.analysis || !fid) return { hNodes: EMPTY_SET, hEdges: EMPTY_SET };
    const nodes = new Set<string>([fid]);
    const edges = new Set<string>();
    for (const b of panel.analysis.blast_radius) {
      const path = b.path_ids && b.path_ids.length > 0 ? b.path_ids : [b.function_id];
      path.forEach((id, i) => {
        nodes.add(id);
        if (i > 0) {
          edges.add(edgeKey(path[i - 1], id));
          edges.add(edgeKey(id, path[i - 1]));
        }
      });
    }
    return { hNodes: nodes, hEdges: edges };
  }, [panel.analysis, proof, graph.data, fid]);

  const anyRisk = list.data?.items.some((n) => n.risk_score >= 0.4) ?? false;
  const filtered = urlQ !== "" || minRisk > 0;

  return (
    <>
      <PageHeader
        title="Graph"
        description="The riskiest functions and what they connect to. Click one to expand it and see what breaks if it fails."
        actions={
          <>
            <label className="relative">
              <span className="sr-only">Search functions</span>
              <MagnifyingGlassIcon size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" aria-hidden />
              <input type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Search functions" className="h-10 w-56 rounded-md border border-line bg-ink-850 pl-9 pr-3 text-sm text-slate-200 placeholder:text-slate-500" />
            </label>
            <label className="flex items-center gap-2 text-sm text-slate-300">
              Min risk
              <select
                value={minRisk}
                onChange={(e) => {
                  setExpanded([]);
                  patch({ risk: e.target.value === "0" ? null : e.target.value, page: null });
                }}
                className="h-10 rounded-md border border-line bg-ink-850 px-2 text-sm text-slate-200"
              >
                <option value={0}>Any</option>
                <option value={0.4}>Medium and up (0.4+)</option>
                <option value={0.7}>High and up (0.7+)</option>
                <option value={0.85}>Critical (0.85+)</option>
              </select>
            </label>
            <label className="flex items-center gap-2 text-sm text-slate-300">
              <input
                type="checkbox"
                checked={includeTests}
                onChange={(e) => {
                  setExpanded([]);
                  patch({ tests: e.target.checked ? "1" : null, page: null });
                }}
                className="h-4 w-4 accent-sky-400"
              />
              Include tests
            </label>
          </>
        }
      />
      {!projectId ? (
        <EmptyState icon={<ArrowsOutIcon size={40} weight="thin" />} title="Add your first project" hint="Give AXIOM a folder on the machine running the server. The graph appears here live. Or use VS Code: AXIOM: Scan workspace." action={<AddProject />} />
      ) : (
        <QueryView
          q={graph}
          icon={<ArrowsOutIcon size={40} weight="thin" />}
          notAnalyzed={{ title: "Nothing analyzed yet", hint: "Scan this project from VS Code (AXIOM: Scan workspace); the graph appears here live." }}
          empty={(g) => g.nodes.length === 0}
          emptyTitle={filtered ? "No functions match the filters" : "Nothing analyzed yet"}
          emptyHint={filtered ? "Clear the search or lower the risk filter." : "Scan the project from VS Code (AXIOM: Scan workspace); the graph appears here live."}
        >
          {(g) => (
            <div className={`grid gap-6 ${fid ? "" : "lg:grid-cols-[1fr_360px]"}`}>
              <div className="min-w-0">
                <div className="mb-3 flex flex-wrap items-center gap-x-6 gap-y-2 text-xs text-slate-300">
                  <span data-testid="graph-summary">
                    {g.nodes.length} of {g.total_nodes.toLocaleString("en-US")} functions · {g.edges.length} edges
                  </span>
                  {expanded.length > (fid ? 1 : 0) && (
                    <button type="button" onClick={() => setExpanded([])} className="text-accent hover:underline">
                      Reset view
                    </button>
                  )}
                  <span className="inline-flex items-center gap-2">
                    Risk colours
                    <InfoTip label="Risk">{TIP.risk}</InfoTip>
                  </span>
                  {proof && (
                    <span data-testid="broken-legend" className="text-risk-crit">
                      Red rings: {proof.breaks.length} seen to break with {panel.detail?.label ?? "it"}
                    </span>
                  )}
                </div>
                <ForceGraph nodes={g.nodes} edges={g.edges} selectedId={fid} highlightNodes={hNodes} highlightEdges={hEdges} broken={proof !== null} onSelect={openFunction} />
              </div>
              {!fid && list.data && (
                <aside aria-label="Function list" className="max-h-[680px] overflow-y-auto rounded-xl border border-line bg-ink-900 p-4">
                  <h2 className="mb-1 text-sm font-medium text-slate-100">{anyRisk ? "Highest risk functions" : "Most complex functions"}</h2>
                  <p className="mb-3 text-xs text-slate-400">{anyRisk ? "" : "No security risks found here, just the biggest functions. "}Select one to trace what breaks if it fails.</p>
                  <ul className="space-y-1">
                    {list.data.items.map((n) => (
                      <li key={n.id}>
                        <button type="button" onClick={() => openFunction(n.id)} className="flex w-full items-center justify-between gap-2 rounded-md px-2 py-2 text-left transition-colors hover:bg-ink-850">
                          <span className="min-w-0">
                            <span className="block truncate font-mono text-xs text-slate-200">{n.label}</span>
                            <span className="block truncate text-[11px] text-slate-400">{functionReason(n.signals ?? [], Math.max(1, n.end_line - n.start_line + 1))}</span>
                          </span>
                          <RiskBadge score={n.risk_score} />
                        </button>
                      </li>
                    ))}
                  </ul>
                  <div className="mt-3">
                    <Pager total={list.data.total} page={page} size={LIST_SIZE} sizes={[LIST_SIZE]} label="Functions" onChange={patch} />
                  </div>
                </aside>
              )}
            </div>
          )}
        </QueryView>
      )}
    </>
  );
}
