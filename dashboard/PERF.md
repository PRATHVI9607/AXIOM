<!-- PERF.md — dashboard performance on a large project, before and after server-side paging. -->
# Dashboard performance

Project: Django from the eval corpus (9,527 non-test functions). Production build
(`vite build` + `vite preview`), Chromium 1440x900, 12-core machine with load average 10-11, one
run each: treat differences under about 1 s as noise. Server restarted before each run, graph
loaded once, insights not cached.

"Before" is the dashboard at d4a9e75 against this server, whose default responses are
unchanged. Reproduce with `node perf.mjs <preview-url> <project-id> <dist-dir>`.

## Time to first render, and main-thread long tasks

| Page | Before | After | Long tasks before (worst / total) | After |
|---|---|---|---|---|
| Overview | 276 ms | 421 ms | 0 / 0 ms | 0 / 0 ms |
| Graph | 1047 ms | 1429 ms | 77 / 270 ms | 0 / 0 ms |
| Insights overview | 7512 ms | 7057 ms | 0 / 0 ms | 0 / 0 ms |
| Dead code | **error at 10.5 s** | 13580 ms | 0 / 0 ms | 0 / 0 ms |
| Cycles | 429 ms | 503 ms | 0 / 0 ms | 0 / 0 ms |
| Hotspots | 306 ms | 523 ms | 0 / 0 ms | 0 / 0 ms |
| Modules | 969 ms | 963 ms | 0 / 0 ms | 73 / 73 ms |
| Duplicates | 8171 ms | 7490 ms | 127 / 236 ms | 0 / 0 ms |
| Security | 471 ms | 275 ms | 0 / 0 ms | 0 / 0 ms |

The slow rows are the server computing that insight for the first time after an analysis, not
transfer or rendering. Later views of the same analysis come from the server cache. The old
client gave up on dead code after 10 s. Graph now waits for a neighbourhood computed over the
whole graph plus its own route chunk.

## Payload per request

| Data | Before | After |
|---|---|---|
| Graph (graph page) | 790 KB (2,000 of 9,527 nodes) | 47 KB subgraph + 7 KB list |
| Overview function list | 790 KB | 2 KB |
| Security files | 790 KB | 7 KB |
| Clones | 3241 KB | 75 KB |
| Modules | 1261 KB | 77 KB |
| Dead code | not received (timeout) | 8 KB |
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
