// GraphExplorer.tsx — intent graph with search/min-risk filters, blast-radius highlight and function detail panel.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowsOutIcon, MagnifyingGlassIcon } from "@phosphor-icons/react";
import ForceGraph, { edgeKey } from "../components/ForceGraph";
import FunctionPanel from "../components/FunctionPanel";
import { EmptyState, ErrorState, InfoTip, PageHeader, RiskBadge, Skeleton } from "../components/ui";
import { functionReason } from "../lib/explain";
import { TIP } from "../lib/glossary";
import AddProject from "../components/AddProject";
import { api, describeError, isNoGraph, type FunctionAnalysis, type FunctionDetail, type GraphResponse } from "../api";
import { useApp } from "../context";

const EMPTY_SET: ReadonlySet<string> = new Set();

export default function GraphExplorer() {
  const { projectId, socket } = useApp();
  const [q, setQ] = useState("");
  const [dq, setDq] = useState("");
  const [minRisk, setMinRisk] = useState(0);
  const [includeTests, setIncludeTests] = useState(false);
  const [graph, setGraph] = useState<GraphResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notAnalyzed, setNotAnalyzed] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<FunctionDetail | null>(null);
  const [analysis, setAnalysis] = useState<FunctionAnalysis | null>(null);
  const [panelError, setPanelError] = useState<string | null>(null);
  const selectSeq = useRef(0);

  useEffect(() => {
    const t = setTimeout(() => setDq(q.trim()), 250);
    return () => clearTimeout(t);
  }, [q]);

  const load = useCallback(async () => {
    if (!projectId) return;
    setLoading(true);
    setError(null);
    setNotAnalyzed(false);
    try {
      setGraph(await api.graph(projectId, { q: dq, minRisk, includeTests }));
    } catch (e) {
      if (isNoGraph(e)) {
        setGraph(null);
        setNotAnalyzed(true);
      } else setError(describeError(e));
    } finally {
      setLoading(false);
    }
  }, [projectId, dq, minRisk, includeTests]);

  useEffect(() => {
    void load();
  }, [load, socket.version]);

  const select = useCallback(
    async (id: string) => {
      if (!projectId) return;
      const seq = ++selectSeq.current;
      setSelectedId(id);
      setPanelError(null);
      setDetail(null);
      setAnalysis(null);
      try {
        const [d, a] = await Promise.all([api.functionDetail(projectId, id), api.analyzeFunction(projectId, id)]);
        if (seq !== selectSeq.current) return;
        setDetail(d);
        setAnalysis(a);
      } catch (e) {
        if (seq === selectSeq.current) setPanelError(describeError(e));
      }
    },
    [projectId],
  );

  const { hNodes, hEdges } = useMemo(() => {
    if (!analysis || !selectedId) return { hNodes: EMPTY_SET, hEdges: EMPTY_SET };
    const nodes = new Set<string>([selectedId]);
    const edges = new Set<string>();
    for (const b of analysis.blast_radius) {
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
  }, [analysis, selectedId]);

  const top = useMemo(() => (graph ? [...graph.nodes].sort((a, b) => b.risk_score - a.risk_score || b.end_line - b.start_line - (a.end_line - a.start_line)).slice(0, 30) : []), [graph]);

  const anyRisk = top.some((n) => n.risk_score >= 0.4);

  return (
    <>
      <PageHeader
        title="Graph"
        description="Every function as a dot, colored by risk. Select one to see what breaks if it fails."
        actions={
          <>
            <label className="relative">
              <span className="sr-only">Search functions</span>
              <MagnifyingGlassIcon size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" aria-hidden />
              <input
                type="search"
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Search functions"
                className="h-10 w-56 rounded-md border border-line bg-ink-850 pl-9 pr-3 text-sm text-slate-200 placeholder:text-slate-500"
              />
            </label>
            <label className="flex items-center gap-2 text-sm text-slate-300">
              Min risk
              <select value={minRisk} onChange={(e) => setMinRisk(Number(e.target.value))} className="h-10 rounded-md border border-line bg-ink-850 px-2 text-sm text-slate-200">
                <option value={0}>Any</option>
                <option value={0.4}>Medium and up (0.4+)</option>
                <option value={0.7}>High and up (0.7+)</option>
                <option value={0.85}>Critical (0.85+)</option>
              </select>
            </label>
            <label className="flex items-center gap-2 text-sm text-slate-300">
              <input type="checkbox" checked={includeTests} onChange={(e) => setIncludeTests(e.target.checked)} className="h-4 w-4 accent-teal-400" />
              Include tests
            </label>
          </>
        }
      />
      {error && <ErrorState message={error} onRetry={() => void load()} />}
      {!projectId ? (
        <EmptyState icon={<ArrowsOutIcon size={40} weight="thin" />} title="Add your first project" hint="Give AXIOM a folder on the machine running the server. The graph appears here live. Or use VS Code: AXIOM: Scan workspace." action={<AddProject />} />
      ) : notAnalyzed ? (
        <EmptyState icon={<ArrowsOutIcon size={40} weight="thin" />} title="Nothing analyzed yet" hint="Scan this project from VS Code (AXIOM: Scan workspace); the graph appears here live." />
      ) : !graph ? (
        loading ? <Skeleton className="h-[640px]" /> : null
      ) : graph.nodes.length === 0 ? (
        <EmptyState
          icon={<ArrowsOutIcon size={40} weight="thin" />}
          title={dq || minRisk ? "No functions match the filters" : "Nothing analyzed yet"}
          hint={dq || minRisk ? "Clear the search or lower the risk filter." : "Scan the project from VS Code (AXIOM: Scan workspace); the graph appears here live."}
        />
      ) : (
        <div className="grid gap-6 lg:grid-cols-[1fr_360px]">
          <div className="min-w-0">
            <div className="mb-3 flex flex-wrap items-center gap-x-6 gap-y-2 text-xs text-slate-300">
              <span data-testid="graph-summary">
                {graph.nodes.length} of {graph.total_nodes} functions · {graph.edges.length} edges
                {graph.truncated ? " · truncated to 2000" : ""}
              </span>
              <span className="inline-flex items-center gap-2">
                Risk colours
                <InfoTip label="Risk">{TIP.risk}</InfoTip>
              </span>
            </div>
            <ForceGraph
              nodes={graph.nodes}
              edges={graph.edges}
              selectedId={selectedId}
              highlightNodes={hNodes}
              highlightEdges={hEdges}
              onSelect={(id) => void select(id)}
            />
          </div>
          <aside aria-label="Function details" className="max-h-[680px] overflow-y-auto rounded-xl border border-line bg-ink-900 p-4">
            {selectedId && projectId ? (
              <FunctionPanel key={selectedId} projectId={projectId} detail={detail} analysis={analysis} error={panelError} onSelect={(id) => void select(id)} />
            ) : (
              <div>
                <h2 className="mb-1 text-sm font-medium text-slate-100">{anyRisk ? "Highest risk functions" : "Most complex functions"}</h2>
                <p className="mb-3 text-xs text-slate-400">
                  {anyRisk ? "" : "No security risks found here, just the biggest functions. "}Select one to trace what breaks if it fails.
                </p>
                <ul className="space-y-1">
                  {top.map((n) => (
                    <li key={n.id}>
                      <button
                        type="button"
                        onClick={() => void select(n.id)}
                        className="flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left hover:bg-ink-850"
                      >
                        <span className="min-w-0">
                          <span className="block truncate font-mono text-xs text-slate-200">{n.label}</span>
                          <span className="block truncate text-[11px] text-slate-400">
                            {functionReason(n.signals ?? n.features?.signals ?? [], Math.max(1, n.end_line - n.start_line + 1))}
                          </span>
                        </span>
                        <RiskBadge score={n.risk_score} />
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </aside>
        </div>
      )}
    </>
  );
}
