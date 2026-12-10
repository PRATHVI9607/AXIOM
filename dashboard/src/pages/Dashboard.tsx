// Dashboard.tsx — Overview: health with trend, risk distribution, top 5 functions (risk or complexity) with reasons, insight counts, last analysis time.
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { CaretRightIcon, GraphIcon } from "@phosphor-icons/react";
import AddProject from "../components/AddProject";
import { TrendBlock } from "../components/TrendBlock";
import { api, describeError, isNoGraph, type GraphNode, type GraphResponse, type HealthResponse, type HealthScore, type InsightsSummary } from "../api";
import { BAND_BG, BAND_TEXT, Card, EmptyState, ErrorState, Gauge, InfoTip, PageHeader, RiskBadge, Skeleton } from "../components/ui";
import { useApp } from "../context";
import { functionReason } from "../lib/explain";
import { TIP } from "../lib/glossary";
import { RISK_LABEL, RISK_RANGE, type RiskBand } from "../lib/risk";

const fmtTime = (iso?: string): string =>
  iso ? new Date(iso).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" }) + " UTC" : "not yet analyzed";

const lineSpan = (n: GraphNode): number => Math.max(1, n.end_line - n.start_line + 1);
/** Top 5 by risk; equal scores (complexity is capped) fall back to size so the list stays meaningful. */
const rank = (nodes: GraphNode[]): GraphNode[] => [...nodes].sort((a, b) => b.risk_score - a.risk_score || lineSpan(b) - lineSpan(a)).slice(0, 5);

export default function Dashboard() {
  const { projectId, socket } = useApp();
  const [sys, setSys] = useState<HealthResponse | null>(null);
  const [score, setScore] = useState<HealthScore | null>(null);
  const [graph, setGraph] = useState<GraphResponse | null>(null);
  const [summary, setSummary] = useState<InsightsSummary | null>(null);
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notAnalyzed, setNotAnalyzed] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    setNotAnalyzed(false);
    try {
      setSys(await api.health());
      if (projectId) {
        const [s, g] = await Promise.all([api.healthScore(projectId), api.graph(projectId)]);
        setScore(s);
        setGraph(g);
        // Secondary data: a failure (e.g. 409 before the first analysis) only hides that card's numbers.
        api.insightsSummary(projectId).then(setSummary, () => setSummary(null));
        const top = rank(g.nodes);
        const details = await Promise.allSettled(top.map((n) => api.functionDetail(projectId, n.id)));
        const next: Record<string, string> = {};
        details.forEach((d, i) => {
          if (d.status !== "fulfilled") return;
          const m = d.value.metrics;
          next[top[i].id] = functionReason(d.value.signals, m.loc ?? lineSpan(top[i]), m.branches);
        });
        setReasons(next);
      }
    } catch (e) {
      if (isNoGraph(e)) setNotAnalyzed(true);
      else setError(describeError(e));
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load, socket.version]);

  const nodes = graph?.nodes ?? [];
  const topRisk = rank(nodes);
  // The health endpoint counts every function; the graph payload is capped at 2000 nodes.
  const dist: [RiskBand, string, number][] = [
    ["high", "0.70 and up", score?.high_risk_count ?? 0],
    ["med", RISK_RANGE.med, score?.medium_risk_count ?? 0],
    ["low", RISK_RANGE.low, score?.low_risk_count ?? 0],
  ];
  // Counts come from the health endpoint (all functions); the graph payload is capped.
  const risky = (score?.high_risk_count ?? 0) + (score?.medium_risk_count ?? 0) > 0;
  const distTotal = dist.reduce((n, d) => n + d[2], 0);
  const last = score?.history?.[score.history.length - 1]?.created_at;
  // Only confident findings: low-confidence items are names referenced elsewhere (likely in use).
  const deadTotal = summary ? summary.dead.high + summary.dead.medium : null;
  const insightRows = [
    {
      tab: "dead",
      label: "Dead code",
      what: summary?.dead.low ? `Functions nothing calls (+${summary.dead.low} unlikely)` : "Functions nothing calls",
      n: deadTotal,
    },
    { tab: "cycles", label: "Call cycles", what: "Files that call each other in a loop", n: summary?.cycles ?? null },
    { tab: "duplicates", label: "Duplicates", what: "Near-identical code groups", n: summary?.cloneGroups ?? null },
  ];

  const empty = error ? null : !projectId ? (
    <EmptyState
      icon={<GraphIcon size={40} weight="thin" />}
      title="Add your first project"
      hint="Give AXIOM a folder on the machine running the server. It scans the code and this page fills in live. Or use VS Code: AXIOM: Scan workspace."
      action={<AddProject />}
    />
  ) : notAnalyzed || (graph && graph.total_nodes === 0) ? (
    <EmptyState
      icon={<GraphIcon size={40} weight="thin" />}
      title="Nothing analyzed yet"
      hint="This project has no analyzed functions. Scan it from VS Code (AXIOM: Scan workspace) or add a project from the empty Overview; this page fills in live."
      action={
        <button type="button" onClick={() => void load()} className="rounded-md bg-accent px-3 py-2 text-xs font-medium text-accent-fg">
          Check again
        </button>
      }
    />
  ) : null;

  return (
    <>
      <PageHeader
        title="Overview"
        description="How healthy your code is, and which functions to look at first."
        actions={
          <span className="inline-flex items-center gap-2 text-sm text-slate-300">
            Last analysis: <span className="tabular-nums text-slate-100">{fmtTime(last)}</span>
            <InfoTip label="Last analysis">{TIP.analysis}</InfoTip>
          </span>
        }
      />
      {error && <ErrorState message={error} onRetry={() => void load()} />}
      {empty ? (
        empty
      ) : error ? null : loading && !graph ? (
        <div className="grid gap-6 lg:grid-cols-3">
          <Skeleton className="h-72" />
          <Skeleton className="h-72" />
          <Skeleton className="h-72" />
        </div>
      ) : (
        <div className="grid grid-cols-12 gap-6">
          <Card title="Health" subtitle="Share of your code without risky patterns." info={TIP.health} className="col-span-12 lg:col-span-4">
            {score && <Gauge value={score.current_score} />}
            {score && <TrendBlock score={score} />}
          </Card>

          <Card title="Risk distribution" subtitle="How many functions sit in each risk band." info={TIP.distribution} className="col-span-12 md:col-span-6 lg:col-span-4">
            <ul className="space-y-4">
              {dist.map(([b, range, count]) => (
                <li key={b}>
                  <div className="flex items-center justify-between gap-3 text-sm">
                    <span className="flex items-center gap-2">
                      <span className={`h-2 w-2 rounded-full ${BAND_BG[b]}`} aria-hidden />
                      <span className={`font-medium ${BAND_TEXT[b]}`}>{RISK_LABEL[b]}</span>
                      <span className="text-xs text-slate-400">{range}</span>
                    </span>
                    <span className="font-mono tabular-nums text-slate-100">{count}</span>
                  </div>
                  <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-ink-800" aria-hidden>
                    {/* width is runtime data */}
                    <div className={`h-full ${BAND_BG[b]}`} style={{ width: `${distTotal ? (count / distTotal) * 100 : 0}%` }} />
                  </div>
                </li>
              ))}
            </ul>
          </Card>

          <Card title="Insights" subtitle="Cleanup waiting in your code. Open one to act." className="col-span-12 md:col-span-6 lg:col-span-4" flush>
            <ul className="divide-y divide-line border-t border-line">
              {insightRows.map((r) => (
                <li key={r.tab}>
                  <Link to={`/insights?tab=${r.tab}`} className="flex h-16 items-center gap-3 px-5 transition-colors hover:bg-ink-850">
                    <span className="min-w-0 flex-1">
                      <span className="block text-sm text-slate-100">{r.label}</span>
                      <span className="block truncate text-xs text-slate-400">{r.what}</span>
                    </span>
                    <span className="font-mono text-lg tabular-nums text-slate-100">{r.n ?? "-"}</span>
                    <CaretRightIcon size={16} aria-hidden className="text-slate-400" />
                  </Link>
                </li>
              ))}
            </ul>
          </Card>

          <Card
            title={risky ? "Highest risk" : "Most complex functions"}
            subtitle={risky ? "Fix these first. Each line says why it is risky." : "Not risks, just the biggest functions. Split them if they get hard to follow."}
            info={TIP.risk}
            className="col-span-12 lg:col-span-8"
            flush
            actions={
              <Link to="/graph" className="whitespace-nowrap text-xs text-accent hover:underline">
                Open graph
              </Link>
            }
          >
            {score && !risky && (
              <div role="status" className="border-t border-line px-5 py-3 text-sm text-risk-low">
                <span className="font-medium">No security risks found.</span>{" "}
                <span className="text-slate-300">
                  {score.high_risk_count} high · {score.medium_risk_count} medium · {score.low_risk_count} low
                </span>
              </div>
            )}
            <ul className="divide-y divide-line border-t border-line">
              {topRisk.map((n) => (
                <li key={n.id} data-testid="top-risk" className="flex items-center justify-between gap-4 px-5 py-3">
                  <div className="min-w-0">
                    <div className="truncate font-mono text-sm text-slate-100">{n.label}</div>
                    <div className="truncate text-xs text-slate-400">
                      {reasons[n.id] ?? functionReason(n.signals ?? n.features?.signals ?? [], lineSpan(n))}
                      <span className="text-slate-500"> · {n.file_path.replace(/\\/g, "/").split("/").pop()}:{n.start_line}</span>
                    </div>
                  </div>
                  <RiskBadge score={n.risk_score} />
                </li>
              ))}
            </ul>
          </Card>

          <Card title="System" subtitle="What the backend is running." className="col-span-12 lg:col-span-4">
            {sys && (
              <dl className="space-y-3 text-sm">
                {[
                  ["Backend", sys.status === "ok" ? "Healthy" : sys.status],
                  ["Version", sys.version],
                  ["Database", sys.database ? "Connected" : "Down"],
                  ["Runtime tracing", sys.ebpf_available ? "Live (eBPF)" : "Static only"],
                  ["Embeddings", sys.embed_provider],
                  ["Air-gapped", sys.air_gapped ? "Yes" : "No"],
                ].map(([k, v]) => (
                  <div key={k} className="flex items-center justify-between gap-3">
                    <dt className="text-slate-400">{k}</dt>
                    <dd className="font-mono tabular-nums text-slate-100">{v}</dd>
                  </div>
                ))}
              </dl>
            )}
          </Card>
        </div>
      )}
    </>
  );
}
