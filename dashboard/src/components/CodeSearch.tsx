// CodeSearch.tsx — header search by plain-language description; a result opens in the function panel.
import { useRef, useState, type FormEvent } from "react";
import { MagnifyingGlassIcon } from "@phosphor-icons/react";
import { api, describeError, type SearchResponse } from "../api";
import { useApp } from "../context";
import { RiskBadge } from "./ui";

export function SearchResults({ data, onSelect }: { data: SearchResponse; onSelect: (id: string) => void }) {
  return (
    <>
      {!data.semantic && (
        <p className="mb-2 text-xs text-amber-300">No embedding model in use: these results match words only, not meaning.{data.hint ? ` ${data.hint}` : ""}</p>
      )}
      {data.indexed < data.total && (
        <p className="mb-2 text-xs text-amber-300">
          {data.indexed} of {data.total} functions are searchable. Scan the project again to index the rest.
        </p>
      )}
      {data.results.length === 0 ? (
        <p className="mb-2 text-xs text-slate-400">No functions found.</p>
      ) : (
        <ul className="mb-2 space-y-1">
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

/** Header search box; a result opens the function panel through the `?fn=` deep link. */
export default function CodeSearch() {
  const { projectId, openFunction } = useApp();
  return projectId ? <SearchBox key={projectId} projectId={projectId} onSelect={openFunction} /> : null;
}

function SearchBox({ projectId, onSelect }: { projectId: string; onSelect: (id: string) => void }) {
  const [query, setQuery] = useState("");
  const [data, setData] = useState<SearchResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const latest = useRef(0); // replies can arrive out of order: only the newest one counts

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!query.trim()) return;
    const mine = ++latest.current;
    setBusy(true);
    setError(null);
    setOpen(true);
    try {
      const found = await api.search(projectId, query.trim());
      if (mine === latest.current) setData(found);
    } catch (err) {
      if (mine !== latest.current) return;
      setData(null);
      setError(describeError(err));
    } finally {
      if (mine === latest.current) setBusy(false);
    }
  }

  return (
    <section
      aria-label="Search code by description"
      className="relative"
      onFocus={() => setOpen(true)}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false);
      }}
      onKeyDown={(e) => {
        if (e.key !== "Escape" || !open || !(data || error)) return;
        e.preventDefault(); // close the results only, not the function panel
        setOpen(false);
      }}
    >
      <form onSubmit={(e) => void submit(e)} className="relative">
        <label>
          <span className="sr-only">Describe the code you are looking for</span>
          <MagnifyingGlassIcon size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400" aria-hidden />
          <input
            type="search"
            value={query}
            maxLength={500}
            onChange={(e) => {
              setQuery(e.target.value);
              setOpen(true);
            }}
            placeholder="Search code by description"
            aria-busy={busy}
            className="h-8 w-44 rounded-md border border-line bg-ink-850 pl-8 pr-2 text-xs text-slate-200 placeholder:text-slate-500 sm:w-72"
          />
        </label>
      </form>
      {open && (busy || error || data) && (
        // keeps focus in the box, so clicking a result does not close the list first
        <div onMouseDown={(e) => e.preventDefault()} className="absolute right-0 top-10 z-30 max-h-96 w-96 max-w-[90vw] overflow-y-auto rounded-lg border border-line bg-ink-900 p-2 shadow-lg">
          {busy && <p className="text-xs text-slate-400">Searching…</p>}
          {!busy && error && (
            <p role="alert" className="text-xs text-red-300">
              Search failed: {error}
            </p>
          )}
          {!busy && data && (
            <SearchResults
              data={data}
              onSelect={(id) => {
                setOpen(false);
                onSelect(id);
              }}
            />
          )}
        </div>
      )}
    </section>
  );
}
