// CutsNote.tsx — warns that the suggested cycle cuts could not be minimised.
export function CutsNote({ minimal }: { minimal: boolean }) {
  if (minimal) return null;
  return (
    <p role="note" className="mb-3 text-xs text-slate-300">
      This cycle is too large to minimise, so some suggested cuts may be unnecessary.
    </p>
  );
}
