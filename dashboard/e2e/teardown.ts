// teardown.ts — removes this run's private production build once the e2e run ends.
import { rmSync } from "node:fs";
import { join } from "node:path";

export default function teardown(): void {
  rmSync(join(import.meta.dirname, "..", `dist/e2e-${process.env.AXIOM_E2E_PORT}`), { recursive: true, force: true });
}
