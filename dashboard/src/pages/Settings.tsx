// Settings.tsx — API token entry/clear, current project info and adding another project.
import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import AddProject from "../components/AddProject";
import { RuntimeCard } from "../components/Runtime";
import { Card, PageHeader } from "../components/ui";
import { useApp } from "../context";
import { setTheme, THEMES, useThemeChoice } from "../lib/theme";
import { clearToken, getToken } from "../lib/session";

export default function Settings() {
  const choice = useThemeChoice();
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
      <PageHeader title="Settings" description="Appearance, access and the project you are looking at" />
      <div className="grid grid-cols-12 gap-6">
        <Card title="Appearance" subtitle="Kept in this browser" className="col-span-12">
          <div role="radiogroup" aria-label="Theme" className="inline-flex rounded-lg border border-line bg-ink-850 p-1">
            {THEMES.map((t) => (
              <label key={t} className="cursor-pointer rounded-md px-4 py-1.5 text-sm capitalize text-fg-2 transition-colors has-checked:bg-ink-700 has-checked:text-fg has-focus-visible:outline-2 has-focus-visible:outline-accent">
                <input type="radio" name="theme" value={t} checked={choice === t} onChange={() => setTheme(t)} className="sr-only" />
                {t}
              </label>
            ))}
          </div>
        </Card>
        <Card title="API token" subtitle="Only for servers with sign-in. Kept in this browser tab." className="col-span-12 lg:col-span-6">
          <form onSubmit={save} className="space-y-3">
            <label className="block text-xs text-fg-2" htmlFor="tok">
              Access token or API key
            </label>
            <input id="tok" name="token" type="password" autoComplete="off" placeholder="eyJ... or axk_..." className="w-full rounded-md border border-line bg-ink-850 px-3 py-2 font-mono text-xs text-fg placeholder:text-muted" />
            <div className="flex items-center gap-3">
              <button type="submit" className="rounded-md bg-accent px-3 py-2 text-xs font-medium text-accent-fg">
                Save token
              </button>
              <button type="button" onClick={clear} disabled={!saved} className="rounded-md border border-line px-3 py-2 text-xs text-fg-2 transition-colors hover:border-muted disabled:opacity-50">
                Clear token
              </button>
              <span className="text-xs text-muted">{saved ? "A token is saved for this tab." : "No token saved."}</span>
            </div>
          </form>
          <Link to="/login" className="mt-3 inline-block text-xs text-accent hover:underline">
            Sign in with a password instead
          </Link>
        </Card>
        <Card title="Project" subtitle="Switch projects in the sidebar" className="col-span-12 lg:col-span-6">
          <dl className="text-sm">
            <div className="flex justify-between gap-3">
              <dt className="text-muted">Project ID</dt>
              <dd className="truncate font-mono text-fg">{projectId ?? "none"}</dd>
            </div>
          </dl>
        </Card>
        <Card title="Add a project" subtitle="Pick a folder and AXIOM scans it" className="col-span-12 lg:col-span-6">
          <AddProject />
        </Card>
        <RuntimeCard projectId={projectId} className="col-span-12 lg:col-span-6" />
      </div>
    </>
  );
}
