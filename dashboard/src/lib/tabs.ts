// tabs.ts — the Insights tabs, shared by the page and the breadcrumbs.
export const TABS = [
  { id: "overview", label: "Overview" },
  { id: "dead", label: "Dead code" },
  { id: "cycles", label: "Cycles" },
  { id: "hotspots", label: "Hotspots" },
  { id: "modules", label: "Modules" },
  { id: "duplicates", label: "Duplicates" },
] as const;
export type TabId = (typeof TABS)[number]["id"];
