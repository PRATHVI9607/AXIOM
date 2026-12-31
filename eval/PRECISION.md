# Detection precision: before and after

`scripts/eval_corpus.py`, findings at risk >= 0.5. Before is `2e60d35`.

| | Before | After |
|---|---|---|
| Findings on the 5 vulnerable apps | 53 | 46 |
| Precision | 0.85 | 0.98 |
| Recall | 1.00 | 1.00 |
| Findings on click, requests, express | 0 | 0 |

## Per signal (true / reported; signals not listed did not change)

| Signal | Before | After | Cause of the false positives | Fix |
|---|---|---|---|---|
| `js_inner_html` | 0/6 | none reported | `el.innerHTML = ''` and other fixed markup | dropped when every HTML write in the function (`=`, `+=`, `document.write`, `insertAdjacentHTML`) is a literal |
| `file_inclusion` | 2/3 | 2/2 | a helper opening a file named from a character-filtered username | a same-file `"".join(c for c in s if c.isalnum() or c in "-_")` helper cuts taint |
| `js_child_process` | 1/2 | 1/2 | not fixed, see below | none |

The remaining one is NodeGoat `Gruntfile.js`: `exec(cmd + "node artifacts/db-reset.js")`, where `cmd`
holds `process.env.NODE_ENV || arg` and `arg` comes from the grunt command line. The data flow is
real, the attacker is the developer running the task. The corpus does not label it.

## Held-out set

Reproduce with `eval/cve_detect/heldout/`: `python -I .../fetch.py DIR`, then `python -I .../score.py DIR`.

Not used to design the fixes: the pre-fix files of 282 CVE fix commits (OSV, injection-type CWEs,
at most 40 per class, chosen by hash) plus click, requests and flask. A CVE counts as found when a
finding of its class overlaps a line the fix changed.

| | Before | After |
|---|---|---|
| CVE recall | 68/282 (0.241) | 68/282 (0.241) |
| Findings in the CVE files | 424 | 406 |
| Findings overlapping a fixed hunk | 186 | 180 |
| Findings on click / requests / flask | 0 / 0 / 3 | 0 / 0 / 3 |

The 18 findings that went away are all `js_inner_html` on literal-only writes. The CVEs found are
the same set before and after. Six of the 18 overlapped a fixed hunk, all in `zenitram/malla`:
`chat.js` `resetChat`:636, `node-picker.js` `showLoading`:345 and :742, `showNoResults`:355 and :752,
`relay_node_analysis.js` `showNoDataMessage`:139. In each, the changed line writes a literal with no
interpolation, so no data can reach it: the fix commit swept these lines up, they were not the hole. Recall on real CVEs is low, far below the corpus figure:
`ssrf` 1/32, `path_traversal` 4/36, `xss` 10/39, `open_redirect` 4/27, `verify_disabled` 0/10.
The three flask findings (`exec`/`eval` of user-chosen config files, `open` in the test client)
are unchanged.
