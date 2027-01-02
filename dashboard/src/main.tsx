// main.tsx — React entry, mounts the router.
import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import CodeSearch from "./components/CodeSearch";
import "@fontsource/geist-sans/400.css";
import "@fontsource/geist-sans/500.css";
import "@fontsource/geist-sans/600.css";
import "@fontsource/geist-mono/400.css";
import "@fontsource/geist-mono/500.css";
import "./index.css";
import { setProject, setToken } from "./lib/session";
import { startTheme } from "./lib/theme";
import { scrubbed } from "./lib/urlState";

// Accept ?token=&project= or the OAuth redirect's #token= once (token -> sessionStorage,
// project -> localStorage), then scrub the secrets so they don't linger; the rest of a deep link stays.
const params = new URLSearchParams(window.location.search);
const hash = new URLSearchParams(window.location.hash.replace(/^#/, ""));
const urlToken = hash.get("token") ?? params.get("token");
const urlProject = params.get("project");
if (urlToken) setToken(urlToken);
if (urlProject) setProject(urlProject);
if (urlToken || hash.has("refresh_token")) {
  window.history.replaceState({}, "", scrubbed(window.location.pathname, window.location.search));
}

startTheme();
ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    {/* URL state drives controlled inputs: a transition would revert them for a frame */}
    <BrowserRouter useTransitions={false}>
      <App search={<CodeSearch />} />
    </BrowserRouter>
  </React.StrictMode>
);
