// useUrlParams.ts — read the URL query and patch it; a debounced search box bound to it.
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { patchParams, type Patch } from "../lib/urlState";

export function useUrlParams(): [URLSearchParams, (patch: Patch, push?: boolean) => void] {
  const [params] = useSearchParams();
  // useNavigate changes identity on every navigation; callers need `patch` to stay the same
  const latest = useNavigate();
  const navigate = useRef(latest);
  navigate.current = latest;
  const patch = useCallback(
    (p: Patch, push = false) => {
      // the live location, not the one this render saw: a navigation may have happened since
      const search = patchParams(new URLSearchParams(window.location.search), p).toString();
      navigate.current({ pathname: window.location.pathname, search }, { replace: !push });
    },
    [],
  );
  return [params, patch];
}

/**
 * The text of a search box kept in URL param `q`: typing commits after 250 ms, and a URL change
 * from elsewhere (back button, nav link) replaces the text instead of being overwritten by it.
 */
export function useSearchText(onCommit: (q: string) => void): [string, (v: string) => void, string] {
  const [params] = useSearchParams();
  const urlQ = params.get("q") ?? "";
  const [state, setState] = useState({ text: urlQ, seen: urlQ });
  if (state.seen !== urlQ) setState({ text: state.text.trim() === urlQ ? state.text : urlQ, seen: urlQ });
  const latest = useRef({ urlQ, onCommit });
  latest.current = { urlQ, onCommit };
  useEffect(() => {
    const t = setTimeout(() => {
      const q = state.text.trim();
      if (q !== latest.current.urlQ) latest.current.onCommit(q);
    }, 250);
    return () => clearTimeout(t);
  }, [state.text]);
  const setText = useCallback((text: string) => setState((s) => ({ ...s, text })), []);
  return [state.text, setText, urlQ];
}
