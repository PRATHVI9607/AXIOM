// Login.tsx — email and password sign-in for servers with auth on; keeps the access token for this tab.
import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { api, ApiError, describeError } from "../api";
import { Card, PageHeader } from "../components/ui";
import { useApp } from "../context";

const INPUT = "mt-1 h-10 w-full rounded-md border border-line bg-ink-850 px-3 text-sm text-slate-200";

export default function Login() {
  const { signIn } = useApp();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    setBusy(true);
    setError(null);
    try {
      const { access_token } = await api.login(String(form.get("email")), String(form.get("password")));
      signIn(access_token);
      navigate("/");
    } catch (err) {
      // here a 401 means a wrong password, not a missing token
      setError(err instanceof ApiError && err.status === 401 ? err.message : describeError(err));
      setBusy(false);
    }
  };

  return (
    <>
      <PageHeader title="Sign in" description="With the account on this AXIOM server." />
      <Card title="Email and password" subtitle="The access token is kept for this browser tab only." className="max-w-md">
        <form onSubmit={(e) => void submit(e)} aria-label="Sign in" className="space-y-3">
          <label className="block text-xs text-slate-300">
            Email
            <input name="email" type="email" required autoComplete="username" className={INPUT} />
          </label>
          <label className="block text-xs text-slate-300">
            Password
            <input name="password" type="password" required autoComplete="current-password" className={INPUT} />
          </label>
          {error && (
            <p role="alert" className="text-xs text-risk-crit">
              {error}
            </p>
          )}
          <button type="submit" disabled={busy} className="rounded-md bg-accent px-3 py-2 text-xs font-medium text-accent-fg disabled:opacity-60">
            {busy ? "Signing in..." : "Sign in"}
          </button>
        </form>
      </Card>
    </>
  );
}
