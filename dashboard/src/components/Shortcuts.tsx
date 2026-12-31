// Shortcuts.tsx — global key handling and the "?" help dialog.
import { useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { GO_KEYS, readKey } from "../lib/keys";

const typingIn = (t: EventTarget | null): boolean =>
  t instanceof HTMLElement && (t.isContentEditable || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || (t instanceof HTMLInputElement && t.type !== "checkbox"));

export default function Shortcuts({ open, setOpen, onClose }: { open: boolean; setOpen: (v: boolean) => void; onClose: () => void }) {
  const navigate = useNavigate();
  const dialog = useRef<HTMLDialogElement>(null);
  const pending = useRef(false);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || document.querySelector("[aria-modal=true]")) return; // a modal owns the keys
      const next = readKey(pending.current, e, typingIn(e.target));
      pending.current = next.pending;
      if (next.action?.type === "go") navigate(next.action.to);
      else if (next.action?.type === "help") setOpen(true);
      else if (next.action?.type === "close" && !dialog.current?.open) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navigate, setOpen, onClose]);

  // the native dialog traps focus, closes on Esc and returns focus
  useEffect(() => {
    if (open && !dialog.current?.open) dialog.current?.showModal();
    else if (!open && dialog.current?.open) dialog.current.close();
  }, [open]);

  return (
    <dialog ref={dialog} onClose={() => setOpen(false)} aria-labelledby="keys-title" className="m-auto w-80 max-w-full rounded-xl border border-ink-600 bg-ink-900 p-5 text-slate-200 backdrop:bg-black/60">
      <h2 id="keys-title" className="mb-3 text-sm font-medium text-slate-100">
        Keyboard shortcuts
      </h2>
      <dl className="space-y-2 text-sm">
        {[...Object.entries(GO_KEYS).map(([k, v]) => [["g", k], v.label] as const), [["?"], "This help"] as const, [["Esc"], "Close panel or dialog"] as const].map(([keys, label]) => (
          <div key={label} className="flex items-center justify-between gap-3">
            <dt className="text-slate-300">{label}</dt>
            <dd className="flex gap-1">
              {keys.map((k) => (
                <kbd key={k} className="rounded-md border border-line bg-ink-850 px-2 py-0.5 font-mono text-xs">
                  {k}
                </kbd>
              ))}
            </dd>
          </div>
        ))}
      </dl>
      <form method="dialog" className="mt-4 flex justify-end">
        <button type="submit" className="rounded-md border border-line px-3 py-1.5 text-xs transition-colors hover:border-slate-400">
          Close
        </button>
      </form>
    </dialog>
  );
}
