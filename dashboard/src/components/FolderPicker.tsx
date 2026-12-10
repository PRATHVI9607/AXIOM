// FolderPicker.tsx — accessible modal that browses server folders via /fs/dirs and returns the chosen absolute path.
import { useCallback, useEffect, useRef, useState } from "react";
import { api, describeError, type FsDirs } from "../api";

interface Props {
  onSelect: (path: string) => void;
  onClose: () => void;
}

const FOCUSABLE = "button:not([disabled]), [href], input:not([disabled])";

export default function FolderPicker({ onSelect, onClose }: Props) {
  const [data, setData] = useState<FsDirs | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const box = useRef<HTMLDivElement>(null);

  const go = useCallback(async (path?: string) => {
    setLoading(true);
    setError(null);
    try {
      setData(await api.fsDirs(path));
    } catch (e) {
      setError(describeError(e)); // keep the previous listing so the user can navigate away
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void go();
    box.current?.querySelector<HTMLElement>(FOCUSABLE)?.focus();
  }, [go]);

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      onClose();
    } else if (e.key === "Tab" && box.current) {
      const items = [...box.current.querySelectorAll<HTMLElement>(FOCUSABLE)];
      if (items.length === 0) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }
  };

  const btn = "rounded-md border border-line bg-ink-850 px-2.5 py-1.5 text-xs text-slate-200 hover:border-accent disabled:opacity-50";
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div
        ref={box}
        role="dialog"
        aria-modal="true"
        aria-labelledby="folder-picker-title"
        onKeyDown={onKey}
        className="flex max-h-[80vh] w-full max-w-md flex-col gap-3 rounded-xl border border-line bg-ink-900 p-4 text-left"
      >
        <h2 id="folder-picker-title" className="text-sm font-medium text-slate-100">
          Choose a folder
        </h2>
        <div className="flex items-center gap-2">
          <button type="button" className={btn} disabled={!data?.parent || loading} onClick={() => data?.parent && void go(data.parent)}>
            Up
          </button>
          <div aria-label="Current folder" className="min-w-0 flex-1 truncate rounded-md bg-ink-850 px-2 py-1.5 font-mono text-xs text-slate-300" title={data?.path}>
            {data?.path ?? "..."}
          </div>
        </div>
        {data && data.roots.length > 1 && (
          <div className="flex flex-wrap gap-1" aria-label="Allowed roots">
            {data.roots.map((r) => (
              <button key={r} type="button" className={`${btn} font-mono`} onClick={() => void go(r)}>
                {r}
              </button>
            ))}
          </div>
        )}
        {error && (
          <div role="alert" className="text-xs text-risk-crit">
            {error}
          </div>
        )}
        <ul aria-label="Folders" className="min-h-40 flex-1 space-y-0.5 overflow-y-auto rounded-md border border-line p-1" aria-busy={loading}>
          {data?.dirs.map((d) => (
            <li key={d.path}>
              <button type="button" onClick={() => void go(d.path)} className="w-full truncate rounded px-2 py-1.5 text-left font-mono text-xs text-slate-200 hover:bg-ink-850">
                {d.name}/
              </button>
            </li>
          ))}
          {data && data.dirs.length === 0 && <li className="px-2 py-1.5 text-xs text-slate-400">No subfolders here.</li>}
          {!data && loading && <li className="px-2 py-1.5 text-xs text-slate-400">Loading folders...</li>}
        </ul>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            disabled={!data || loading}
            onClick={() => data && onSelect(data.path)}
            className="rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-accent-fg disabled:opacity-60"
          >
            Select this folder
          </button>
        </div>
      </div>
    </div>
  );
}
