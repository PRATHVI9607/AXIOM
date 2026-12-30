// Runtime.tsx — eBPF runtime data: per-function section (FunctionPanel) and tracer status card (Settings).
import { useEffect, useState } from "react";
import { api, ApiError, describeError, type RuntimeFunction, type RuntimeInfo } from "../api";
import { Card, ErrorState } from "./ui";

/** Loads runtime info; `key` changes drop late responses for the previous target. */
function useRuntime(projectId: string | null, functionId?: string) {
  const [info, setInfo] = useState<RuntimeInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let stale = false;
    setInfo(null);
    setError(null);
    if (!projectId) return;
    api
      .runtime(projectId, functionId)
      .then((r) => !stale && setInfo(r))
      .catch((e: unknown) => {
        // In the function panel, "function gone" is already reported by the panel itself.
        if (stale || (functionId && e instanceof ApiError && e.status === 404)) return;
        setError(describeError(e));
      });
    return () => {
      stale = true;
    };
  }, [projectId, functionId, tick]);

  return { info, error, reload: () => setTick((t) => t + 1) };
}

export function RuntimeDetails({ fn }: { fn: RuntimeFunction }) {
  const counts: [string, number][] = [
    ["Syscalls", fn.syscall_count],
    ["File opens", fn.file_access_count],
    ["Network connects", fn.net_connect_count],
    ["Process spawns", fn.spawn_count],
    ["Privilege changes", fn.priv_esc_count],
  ];
  const categories = Object.entries(fn.categories);
  return (
    <section aria-label="Runtime" className="space-y-2">
      <h3 className="text-xs text-slate-300">Runtime</h3>
      <p className="text-[11px] text-slate-400">Traced processes matched by file name, so treat this as a hint.</p>
      <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
        {counts.map(([k, v]) => (
          <div key={k} className="flex gap-1.5">
            <dt className="text-slate-400">{k}</dt>
            <dd className="font-mono tabular-nums text-slate-200">{v}</dd>
          </div>
        ))}
      </dl>
      {categories.length > 0 && (
        <p className="text-[11px] text-slate-400">By category: {categories.map(([k, v]) => `${k} ${v}`).join(", ")}</p>
      )}
      {fn.top_paths.length > 0 && (
        <ul aria-label="Top paths" className="space-y-0.5">
          {fn.top_paths.map((p) => (
            <li key={p} className="break-all font-mono text-[11px] text-slate-300">
              {p}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** Renders nothing until the function has runtime data. */
export function RuntimeSection({ projectId, fid }: { projectId: string; fid: string }) {
  const { info, error } = useRuntime(projectId, fid);
  if (error) return <ErrorState message={error} />;
  const fn = info?.functions[0];
  return fn ? <RuntimeDetails fn={fn} /> : null;
}

export function RuntimeStatus({ info }: { info: RuntimeInfo }) {
  const { enabled, connected } = info.tracer;
  const n = info.functions.length;
  return (
    <div className="space-y-2 text-sm">
      <p className="text-slate-100">{!enabled ? "Tracing is turned off" : connected ? "Tracer connected" : "Tracer not running"}</p>
      <p className="text-xs text-slate-400">
        {n} {n === 1 ? "function has" : "functions have"} runtime data.
      </p>
      {!enabled ? (
        <p className="text-xs text-slate-400">
          Set <code className="font-mono text-slate-200">AXIOM_EBPF_ENABLED=true</code> and restart the server.
        </p>
      ) : (
        <p className="text-xs text-slate-400">
          {connected ? "Run your code, then analyze the project to attach data." : "Linux only. On the server machine run"}
          {!connected && (
            <>
              {" "}
              <code className="font-mono text-slate-200">axiom trace</code> (it asks for sudo), run your code, then analyze the project.
            </>
          )}
        </p>
      )}
    </div>
  );
}

export function RuntimeCard({ projectId, className }: { projectId: string | null; className?: string }) {
  const { info, error, reload } = useRuntime(projectId);
  return (
    <Card title="Runtime tracing" subtitle="What your code did while running (eBPF)." className={className}>
      {!projectId && <p className="text-xs text-slate-400">Add a project to see tracer status.</p>}
      {error && <ErrorState message={error} />}
      {info && <RuntimeStatus info={info} />}
      {projectId && !info && !error && <p className="text-xs text-slate-400">Checking tracer...</p>}
      {(info || error) && (
        <button type="button" onClick={reload} className="mt-3 rounded-md border border-line px-3 py-1.5 text-xs text-slate-300 hover:border-slate-400">
          Check again
        </button>
      )}
    </Card>
  );
}
