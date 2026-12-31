// Pager.tsx — page controls for a server-paged list: range, previous/next, page size.
import { useEffect } from "react";

export const PAGE_SIZES = [25, 50, 100] as const;

interface Props {
  total: number;
  page: number;
  size: number;
  sizes?: readonly number[];
  label: string;
  onChange: (patch: { page?: number | null; size?: number | null }) => void;
}

const BTN = "h-8 rounded-md border border-line px-3 text-xs text-slate-200 transition-colors hover:border-slate-400 disabled:opacity-40 disabled:hover:border-line";

export default function Pager({ total, page, size, sizes = PAGE_SIZES, label, onChange }: Props) {
  const pages = Math.max(1, Math.ceil(total / size));
  // a shared link or a re-analysis can leave us past the last page
  useEffect(() => {
    if (total > 0 && page > pages) onChange({ page: pages === 1 ? null : pages });
  }, [total, page, pages, onChange]);
  if (total <= sizes[0]) return null;
  const from = (Math.min(page, pages) - 1) * size + 1;
  return (
    <nav aria-label={`${label} pages`} className="flex flex-wrap items-center justify-end gap-3 text-xs text-slate-400">
      <span data-testid="page-range" aria-live="polite" className="tabular-nums">
        {from.toLocaleString("en-US")}-{Math.min(total, from + size - 1).toLocaleString("en-US")} of {total.toLocaleString("en-US")}
      </span>
      <label className="flex items-center gap-2">
        Per page
        <select value={size} onChange={(e) => onChange({ size: Number(e.target.value), page: null })} className="h-8 rounded-md border border-line bg-ink-850 px-2 text-slate-200">
          {sizes.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
      </label>
      <button type="button" className={BTN} disabled={page <= 1} onClick={() => onChange({ page: page - 1 === 1 ? null : page - 1 })}>
        Previous
      </button>
      <button type="button" className={BTN} disabled={page >= pages} onClick={() => onChange({ page: page + 1 })}>
        Next
      </button>
    </nav>
  );
}
