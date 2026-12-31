// App.tsx — lazily loaded routes wrapped in the shared Layout shell.
import { lazy, Suspense, type ComponentType, type ReactNode } from "react";
import { Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import { ErrorState, Skeleton } from "./components/ui";

const LoadFailed = () => <ErrorState message="This page could not be loaded. The server may have been updated." onRetry={() => window.location.reload()} />;

const page = (load: () => Promise<{ default: ComponentType }>) => lazy(() => load().catch(() => ({ default: LoadFailed })));

const Dashboard = page(() => import("./pages/Dashboard"));
const GraphExplorer = page(() => import("./pages/GraphExplorer"));
const Insights = page(() => import("./pages/Insights"));
const Security = page(() => import("./pages/Security"));
const Settings = page(() => import("./pages/Settings"));

export default function App({ search }: { search?: ReactNode }) {
  return (
    <Layout search={search}>
      <Suspense fallback={<Skeleton className="h-64" />}>
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/graph" element={<GraphExplorer />} />
          <Route path="/insights" element={<Insights />} />
          <Route path="/security" element={<Security />} />
          <Route path="/settings" element={<Settings />} />
        </Routes>
      </Suspense>
    </Layout>
  );
}
