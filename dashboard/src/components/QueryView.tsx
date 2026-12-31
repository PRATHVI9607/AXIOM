// QueryView.tsx — the loading, not-analyzed, error and empty states shared by every data view.
import type { ReactNode } from "react";
import { describeError, isNoGraph } from "../api";
import type { Query } from "../hooks/useQuery";
import { EmptyState, ErrorState, Skeleton } from "./ui";

interface Props<T> {
  q: Query<T>;
  icon: ReactNode;
  empty?: (d: T) => boolean;
  emptyTitle?: string;
  emptyHint?: string;
  notAnalyzed?: { title: string; hint: string };
  children: (d: T) => ReactNode;
}

const NOT_ANALYZED = {
  title: "Nothing analyzed yet",
  hint: "Scan this project from VS Code (AXIOM: Scan workspace); this view fills in live.",
};

export default function QueryView<T>({ q, icon, empty, emptyTitle = "Nothing found", emptyHint = "This analysis found nothing of this kind.", notAnalyzed = NOT_ANALYZED, children }: Props<T>) {
  if (q.error) {
    if (isNoGraph(q.error))
      return (
        <EmptyState
          icon={icon}
          {...notAnalyzed}
          action={
            <button type="button" onClick={q.reload} className="rounded-md bg-accent px-3 py-2 text-xs font-medium text-accent-fg">
              Check again
            </button>
          }
        />
      );
    return <ErrorState message={describeError(q.error)} onRetry={q.reload} />;
  }
  if (q.data === null)
    return (
      <div aria-busy="true" className="space-y-3">
        <Skeleton className="h-16" />
        <Skeleton className="h-64" />
      </div>
    );
  if (empty?.(q.data)) return <EmptyState icon={icon} title={emptyTitle} hint={emptyHint} />;
  return (
    <div aria-busy={q.loading} className={q.loading ? "opacity-60 transition-opacity" : "transition-opacity"}>
      {children(q.data)}
    </div>
  );
}
