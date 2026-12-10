// AddProject.tsx — first-run form: register a folder as a project, start a workspace scan, select it.
import { useRef, useState, type FormEvent } from "react";
import { api, describeError } from "../api";
import { useApp } from "../context";
import { basename } from "../lib/path";
import FolderPicker from "./FolderPicker";

export default function AddProject() {
  const { setProjectId, socket, refresh } = useApp();
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [picking, setPicking] = useState(false);
  const nameTyped = useRef(false); // a name the user typed is never overwritten by the picker
  const browseBtn = useRef<HTMLButtonElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const p = await api.createProject(name.trim(), path.trim());
      setProjectId(p.id);
      refresh(); // pick up the new project in the sidebar list
      try {
        await api.analyzeWorkspace(p.id);
      } catch (err) {
        setError(`Project added, but the scan did not start: ${describeError(err)}`);
      }
    } catch (err) {
      setError(describeError(err));
    } finally {
      setBusy(false);
    }
  };

  const pick = (dir: string) => {
    setPath(dir);
    if (!nameTyped.current) setName(basename(dir));
    close();
  };
  const close = () => {
    setPicking(false);
    browseBtn.current?.focus();
  };

  const pct = socket.progress && socket.progress.total > 0 ? Math.round((socket.progress.done / socket.progress.total) * 100) : null;
  const input = "h-10 w-full rounded-md border border-line bg-ink-850 px-3 text-sm text-slate-200 placeholder:text-slate-500";
  return (
    <form onSubmit={(e) => void submit(e)} aria-label="Add project" className="mx-auto mt-6 w-full max-w-sm space-y-3 text-left">
      <label className="block text-xs text-slate-300">
        Project name
        <input required value={name} onChange={(e) => {
          nameTyped.current = true;
          setName(e.target.value);
        }} placeholder="my-service" className={`mt-1 ${input}`} />
      </label>
      <div>
        <label className="block text-xs text-slate-300">
          Absolute folder path
          <input required value={path} onChange={(e) => setPath(e.target.value)} placeholder="/home/you/code/my-service" className={`mt-1 font-mono ${input}`} />
        </label>
        <button
          ref={browseBtn}
          type="button"
          onClick={() => setPicking(true)}
          className="mt-2 rounded-md border border-line bg-ink-850 px-3 py-1.5 text-xs text-slate-200 hover:border-accent"
        >
          Browse…
        </button>
      </div>
      {picking && <FolderPicker onSelect={pick} onClose={close} />}
      {error && <div role="alert" className="text-xs text-risk-crit">{error}</div>}
      {busy || socket.analyzing ? (
        <div role="status" className="text-xs text-slate-300">
          {socket.analyzing ? `Analyzing${pct === null ? "" : ` ${pct}%`}...` : "Adding project..."}
        </div>
      ) : null}
      <button type="submit" disabled={busy || socket.analyzing} className="rounded-md bg-accent px-3 py-2 text-xs font-medium text-accent-fg disabled:opacity-60">
        Add and analyze
      </button>
    </form>
  );
}
