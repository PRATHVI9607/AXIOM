// Settings.tsx — API token entry/clear, current project info and adding another project.
import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import AddProject from "../components/AddProject";
import { RuntimeCard } from "../components/Runtime";
import { Card, PageHeader } from "../components/ui";
import { useApp } from "../context";
import { clearToken, getToken } from "../lib/session";

export default function Settings() {
  const { projectId, refresh, signIn } = useApp();
  const [saved, setSaved] = useState(getToken() !== null);

  const save = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const v = String(new FormData(e.currentTarget).get("token") ?? "").trim();
    if (!v) return;
    e.currentTarget.reset();
    setSaved(true);
    signIn(v);
  };
  const clear = () => {
    clearToken();
    setSaved(false);
    refresh();
  };

  return (
    <>
      <PageHeader title="Settings" description="Access token and current project." />
      <div className="grid grid-cols-12 gap-6">
        <Card title="API token" subtitle="Needed only when the backend requires sign-in. Kept for this browser tab only." className="col-span-12 lg:col-span-6">
          <form onSubmit={save} className="space-y-3">
            <label className="block text-xs text-slate-300" htmlFor="tok">
              Access token or API key
            </label>
            <input id="tok" name="token" type="password" autoComplete="off" placeholder="eyJ... or axk_..." className="w-full rounded-md border border-line bg-ink-850 px-3 py-2 font-mono text-xs text-slate-200 placeholder:text-slate-500" />
            <div className="flex items-center gap-3">
              <button type="submit" className="rounded-md bg-accent px-3 py-2 text-xs font-medium text-accent-fg">
                Save token
              </button>
              <button type="button" onClick={clear} disabled={!saved} className="rounded-md border border-line px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-400 disabled:opacity-50">
                Clear token
              </button>
              <span className="text-xs text-slate-400">{saved ? "A token is saved for this tab." : "No token saved."}</span>
            </div>
          </form>
          <Link to="/login" className="mt-3 inline-block text-xs text-accent hover:underline">
            Sign in with a password instead
          </Link>
        </Card>
        <Card title="Project" subtitle="Switch projects from the sidebar." className="col-span-12 lg:col-span-6">
          <dl className="text-sm">
            <div className="flex justify-between gap-3">
              <dt className="text-slate-400">Project ID</dt>
              <dd className="truncate font-mono text-slate-100">{projectId ?? "none"}</dd>
            </div>
          </dl>
        </Card>
        <Card title="Add a project" subtitle="Pick a folder; AXIOM scans it and switches to it." className="col-span-12 lg:col-span-6">
          <AddProject />
        </Card>
        <RuntimeCard projectId={projectId} className="col-span-12 lg:col-span-6" />
      </div>
    </>
  );
}
