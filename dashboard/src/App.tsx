// App.tsx — lazily loaded routes wrapped in the shared Layout shell.
import type { ReactNode } from "react";
import { Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import { PAGES } from "./pages";

export default function App({ search }: { search?: ReactNode }) {
  return (
    <Layout search={search}>
      <Routes>
        {Object.entries(PAGES).map(([path, Page]) => (
          <Route key={path} path={path} element={<Page />} />
        ))}
      </Routes>
    </Layout>
  );
}
