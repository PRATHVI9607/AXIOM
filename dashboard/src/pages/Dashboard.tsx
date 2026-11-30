// Dashboard.tsx — codebase health overview: gauge, risk buckets, top-risk functions; refreshes on live health_update.
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { CpuIcon, DatabaseIcon, GraphIcon } from "@phosphor-icons/react";
import { api, describeError, type GraphResponse, type HealthResponse, type HealthScore } from "../api";
import { EmptyState, ErrorState, Gauge, RiskBadge, Skeleton, StatTile } from "../components/ui";
import { useApp } from "../context";

function Trend({ label, value }: { label: string; value?: number }) {
  if (!value) return null; // hidden unless the backend reports a real, non-zero trend
  return (
    <span className={value > 0 ? "text-risk-low" : "text-risk-high"}>
      {label} {value > 0 ? "+" : ""}
      {(value * 100).toFixed(1)}
    </span>
  );
}

export default function Dashboard() {
  const { projectId, socket } = useApp();
  const [sys, setSys] = useState<HealthResponse | null>(null);
  const [score, setScore] = useState<HealthScore | null>(null);
  const [graph, setGraph] = useState<GraphResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setSys(await api.health());
      if (projectId) {
        const [s, g] = await Promise.all([api.healthScore(projectId), api.graph(projectId)]);
        setScore(s);
        setGraph(g);
      }
    } catch (e) {
      setError(describeError(e));
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load, socket.version]);

  const topRisk = graph ? [...graph.nodes].sort((a, b) => b.risk_score - a.risk_score).slice(0, 8) : [];

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight text-slate-100">Codebase health</h1>
        <p className="mt-1 text-sm text-slate-500">Semantic risk across the analyzed project, fused with runtime behavior.</p>
      </div>

      {error && <ErrorState message={error} onRetry={() => void load()} />}

      {sys && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <StatTile label="Backend" value={sys.status} tone={sys.status === "ok" ? "good" : "bad"} />
          <StatTile label="Version" value={sys.version} />
          <StatTile label="Database" value={sys.database ? "connected" : "down"} tone={sys.database ? "good" : "bad"} />
          <StatTile label="eBPF" value={sys.ebpf_available ? "live" : "static-only"} />
        </div>
      )}

      {error ? null : !projectId ? (
        <EmptyState
          icon={<GraphIcon size={40} weight="thin" />}
          title="No project yet"
          hint="Create and analyze a project (VS Code: AXIOM: Scan Workspace, or `axiom serve` then POST /api/v1/projects)."
        />
      ) : loading && !graph ? (
        <div className="grid gap-4 lg:grid-cols-3">
          <Skeleton className="h-56" />
          <Skeleton className="h-56 lg:col-span-2" />
        </div>
      ) : graph && graph.total_nodes === 0 ? (
        <EmptyState icon={<GraphIcon size={40} weight="thin" />} title="Nothing analyzed yet" hint="Run an analysis; results appear here live." />
      ) : (
        <div className="grid gap-4 lg:grid-cols-3">
          <section aria-label="Health score" className="rounded-lg border border-line bg-ink-900 p-5">
            <div className="mb-3 text-xs text-slate-500">Health score</div>
            {score && <Gauge value={score.current_score} label="healthy" />}
            {score && (
              <div className="mt-2 flex justify-center gap-3 text-xs">
                <Trend label="7d" value={score.trend_7d} />
                <Trend label="30d" value={score.trend_30d} />
              </div>
            )}
            <div className="mt-4 grid grid-cols-3 gap-2 text-center">
              <Bucket n={score?.high_risk_count ?? 0} label="high" cls="text-risk-high" />
              <Bucket n={score?.medium_risk_count ?? 0} label="medium" cls="text-risk-med" />
              <Bucket n={score?.low_risk_count ?? 0} label="low" cls="text-risk-low" />
            </div>
          </section>

          <section aria-label="Highest-risk functions" className="rounded-lg border border-line bg-ink-900 lg:col-span-2">
            <div className="flex items-center justify-between border-b border-line px-5 py-3">
              <h2 className="text-sm font-medium text-slate-200">Highest-risk functions</h2>
              <Link to="/graph" className="flex items-center gap-1 text-xs text-accent hover:underline">
                <GraphIcon size={14} weight="bold" aria-hidden /> open graph
              </Link>
            </div>
            <ul className="divide-y divide-line">
              {topRisk.map((n) => (
                <li key={n.id} className="flex items-center justify-between px-5 py-2.5" data-testid="top-risk">
                  <div className="min-w-0">
                    <div className="truncate font-mono text-sm text-slate-200">{n.label}</div>
                    <div className="truncate text-xs text-slate-500">
                      {n.file_path.replace(/\\/g, "/").split("/").pop()}:{n.start_line}
                    </div>
                  </div>
                  <RiskBadge score={n.risk_score} />
                </li>
              ))}
            </ul>
          </section>
        </div>
      )}

      {sys && (
        <div className="flex flex-wrap gap-x-6 gap-y-1 text-xs text-slate-600">
          <span className="inline-flex items-center gap-1.5">
            <CpuIcon size={14} aria-hidden /> embed: {sys.embed_provider}
          </span>
          <span className="inline-flex items-center gap-1.5">
            <DatabaseIcon size={14} aria-hidden /> air-gapped: {sys.air_gapped ? "yes" : "no"}
          </span>
        </div>
      )}
    </div>
  );
}

function Bucket({ n, label, cls }: { n: number; label: string; cls: string }) {
  return (
    <div className="rounded-md border border-line bg-ink-850 py-2">
      <div className={`font-mono text-lg font-semibold ${cls}`}>{n}</div>
      <div className="text-[11px] text-slate-500">{label}</div>
    </div>
  );
}
