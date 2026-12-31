<!-- PERF.md — dashboard performance on a large project, before and after server-side paging. -->
# Dashboard performance

Project: Django from the eval corpus (9,527 non-test functions). Production build
(`vite build` + `vite preview`), Chromium 1440x900, 12-core machine.

## Time to first render after an analysis

Each figure is the median of 3 rounds (load average 6.8-9.2, mostly the analysis itself). A round
restarts the server, re-analyses the project, waits for insights to be ready, then opens every page
in a fresh browser context. "Old dashboard" is the one at d4a9e75 against the same server. "At the
start" is the old dashboard with insights computed on the first view (one run, load 10-11).

| Page | At the start | Old dashboard, median | Now, median | Now, 3 runs |
|---|---|---|---|---|
| Overview | 276 ms | 315 ms | 238 ms | 224-290 |
| Graph | 1047 ms | 416 ms | 314 ms | 297-353 |
| Insights overview | 7512 ms | 152 ms | 207 ms | 177-230 |
| Dead code | error at 10.5 s | 153 ms | 197 ms | 168-260 |
| Cycles | 429 ms | 170 ms | 189 ms | 157-191 |
| Hotspots | 306 ms | 211 ms | 185 ms | 161-202 |
| Modules | 969 ms | 288 ms | 218 ms | 210-246 |
| Duplicates | 8171 ms | 1033 ms | 217 ms | 175-246 |
| Security | 471 ms | 300 ms | 235 ms | 189-273 |

Long main-thread tasks in the new build: none. The old dashboard still blocks for up to 147 ms on
duplicates and 53 ms on the graph. A direct load of an insights tab is about 50 ms slower than the
old single bundle, because the page's chunk is fetched after the entry chunk; in-app navigation
fetches it on hover.

Insights are ready 14-16 s after the analysis finishes. A tab opened before that waits for the same
computation. Results are kept in memory only, so they are computed again after a server restart.

## What made it fast

- Insights are computed once per graph version, shared by every tab and the summary, and prepared
  by the analysis worker. Computing them went from about 16 s to 10 s of CPU (same output).
- Pages are code-split without `React.lazy`: React holds a Suspense fallback for at least 300 ms.
- The overview makes one request (`/graph/{id}/overview`) instead of a chain of seven.

## Payload per request

| Data | Before | After |
|---|---|---|
| Graph (graph page) | 790 KB (2,000 of 9,527 nodes) | 47 KB subgraph + 7 KB list |
| Overview | 790 KB list + 5 detail requests | 2 KB |
| Security files | 790 KB | 7 KB |
| Clones | 3241 KB | 75 KB |
| Modules | 1261 KB | 77 KB |
| Dead code | 328 KB | 8 KB |
| Hotspots | 15 KB | 7 KB |
| Cycles | 8 KB | 8 KB |

## JavaScript (gzip)

| | Before | After |
|---|---|---|
| Entry chunk | 127 KB | 111 KB |
| All chunks | 127 KB (1) | 140 KB (9, loaded per route) |

## A server bug found while measuring

The analysis worker parsed on 8 threads that shared one tree-sitter parser per language, so
parsing failed with `the parser is already in use`. The first Django run lost 1,522 parse calls
and showed 2,555 functions instead of 9,527. Parsers are now per thread
(`tests/unit/test_parser_threads.py`).
