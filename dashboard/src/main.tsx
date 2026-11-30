// main.tsx — React entry, mounts the router.
import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import "@fontsource/geist-sans/400.css";
import "@fontsource/geist-sans/500.css";
import "@fontsource/geist-sans/600.css";
import "@fontsource/geist-mono/400.css";
import "@fontsource/geist-mono/500.css";
import "./index.css";
import { setProject, setToken } from "./lib/session";

// Accept ?token=&project= or the OAuth redirect's #token= once
// (token -> sessionStorage, project -> localStorage), then scrub the URL so tokens don't linger.
const params = new URLSearchParams(window.location.search);
const hash = new URLSearchParams(window.location.hash.replace(/^#/, ""));
const urlToken = hash.get("token") ?? params.get("token");
const urlProject = params.get("project");
if (urlToken) setToken(urlToken);
if (urlProject) setProject(urlProject);
if (urlToken || urlProject || hash.has("refresh_token")) {
  window.history.replaceState({}, "", window.location.pathname);
}

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </React.StrictMode>
);
