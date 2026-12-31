// CodeSearch.tsx — plain-language code search; a result opens in the function panel.
import { useState, type FormEvent } from "react";
import { api, describeError, type SearchResponse } from "../api";
import { RiskBadge } from "./ui";

export function SearchResults({ data, onSelect }: { data: SearchResponse; onSelect: (id: string) => void }) {
  return (
    <>
      {!data.semantic && (
        <p className="mt-2 text-xs text-amber-300">No embedding model in use: these results match words only, not meaning.{data.hint ? ` ${data.hint}` : ""}</p>
      )}
      {data.indexed < data.total && (
        <p className="mt-2 text-xs text-amber-300">
          {data.indexed} of {data.total} functions are searchable. Scan the project again to index the rest.
        </p>
      )}
      {data.results.length === 0 ? (
        <p className="mt-2 text-xs text-slate-400">No functions found.</p>
      ) : (
        <ul className="mt-2 space-y-1">
          {data.results.map((r) => (
            <li key={r.function_id}>
              <button
                type="button"
                data-testid="search-result"
                onClick={() => onSelect(r.function_id)}
                className="flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left hover:bg-ink-850"
              >
                <span className="min-w-0">
                  <span className="block truncate font-mono text-xs text-slate-200">{r.label}</span>
                  <span className="block truncate text-[11px] text-slate-400">
                    {r.file_path}:{r.start_line}
                  </span>
                </span>
                <RiskBadge score={r.risk_score} />
              </button>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

export default function CodeSearch({ projectId, onSelect }: { projectId: string; onSelect: (id: string) => void }) {
  const [query, setQuery] = useState("");
  const [data, setData] = useState<SearchResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!query.trim()) return;
    setBusy(true);
    setError(null);
    try {
      setData(await api.search(projectId, query.trim()));
    } catch (err) {
      setData(null);
      setError(describeError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label="Search code by description" className="mb-4">
      <form onSubmit={(e) => void submit(e)} className="flex gap-2">
        <label className="min-w-0 flex-1">
          <span className="sr-only">Describe what you are looking for</span>
          <input
            type="text"
            value={query}
            maxLength={500}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Describe code, e.g. where do we charge a card"
            className="h-10 w-full rounded-md border border-line bg-ink-850 px-3 text-sm text-slate-200 placeholder:text-slate-500"
          />
        </label>
        <button type="submit" disabled={busy || !query.trim()} className="h-10 rounded-md border border-line px-4 text-sm text-slate-200 hover:bg-ink-850 disabled:opacity-50">
          {busy ? "Searching…" : "Search code"}
        </button>
      </form>
      {error && (
        <p role="alert" className="mt-2 text-xs text-red-300">
          Search failed: {error}
        </p>
      )}
      {data && <SearchResults data={data} onSelect={onSelect} />}
    </section>
  );
}
