# CVE detection recall

How often `axiom check` flags the code a real advisory fix changed, in the pre-fix snapshot.

`split.json` lists 282 fix commits from OSV (PyPI and npm), split by repository into dev (169)
and test (113). Repositories linked by one advisory stay on one side. Rules were written
looking at dev misses only; test was scored once, at the end.

```bash
python -I eval/cve_detect/score.py --data /tmp/cve-data --split dev --fetch \
    --clean ~/.cache/axiom-eval/{click,requests,django}
```

`--fetch` reads the pre-fix blobs of the changed files through bare git repositories. Nothing
is checked out or executed. Only the changed files are analysed, so a call edge into an
unchanged file is not visible, and recall here is a lower bound for a whole-repository run.

A hit is a finding of the advisory's CWE class at risk >= 0.5:

- **strict**: on a function the fix changed.
- **one-hop**: strict, or one non-guessed call edge away from such a function.

## Results

Recall, before this work (commit c5510e5) and after, with 95% bootstrap intervals.

| Class | dev n | dev strict | dev one-hop | test n | test strict | test one-hop |
| --- | --- | --- | --- | --- | --- | --- |
| all | 169 | 0.25 -> 0.40 [0.33,0.48] | 0.29 -> 0.44 [0.37,0.52] | 113 | 0.22 -> 0.26 [0.18,0.34] | 0.23 -> 0.27 [0.19,0.35] |
| command_injection | 24 | 0.46 -> 0.54 [0.33,0.75] | 0.54 -> 0.62 [0.42,0.83] | 16 | 0.31 -> 0.31 [0.12,0.56] | 0.31 -> 0.31 [0.12,0.56] |
| code_injection | 23 | 0.26 -> 0.43 [0.26,0.65] | 0.26 -> 0.43 [0.26,0.65] | 16 | 0.31 -> 0.31 [0.12,0.56] | 0.31 -> 0.31 [0.12,0.56] |
| xss | 23 | 0.22 -> 0.30 [0.13,0.48] | 0.35 -> 0.43 [0.26,0.65] | 16 | 0.31 -> 0.31 [0.12,0.56] | 0.31 -> 0.31 [0.12,0.56] |
| path_traversal | 22 | 0.09 -> 0.41 [0.23,0.59] | 0.14 -> 0.45 [0.23,0.64] | 14 | 0.14 -> 0.14 [0.00,0.36] | 0.14 -> 0.14 [0.00,0.36] |
| ssrf | 19 | 0.05 -> 0.32 [0.11,0.53] | 0.05 -> 0.32 [0.11,0.53] | 13 | 0.00 -> 0.08 [0.00,0.23] | 0.00 -> 0.08 [0.00,0.23] |
| open_redirect | 16 | 0.06 -> 0.19 [0.00,0.38] | 0.06 -> 0.25 [0.06,0.50] | 11 | 0.27 -> 0.45 [0.18,0.73] | 0.36 -> 0.55 [0.27,0.82] |
| deserialization | 14 | 0.79 -> 0.86 [0.64,1.00] | 0.79 -> 0.86 [0.64,1.00] | 9 | 0.44 -> 0.44 [0.11,0.78] | 0.44 -> 0.44 [0.11,0.78] |
| sql_injection | 11 | 0.55 -> 0.55 [0.27,0.82] | 0.55 -> 0.55 [0.27,0.82] | 7 | 0.14 -> 0.14 [0.00,0.43] | 0.14 -> 0.14 [0.00,0.43] |
| verify_disabled | 6 | 0.00 -> 0.17 [0.00,0.50] | 0.00 -> 0.17 [0.00,0.50] | 4 | 0.00 -> 0.25 [0.00,0.75] | 0.00 -> 0.25 [0.00,0.75] |
| xxe | 4 | 0.00 -> 0.25 [0.00,0.75] | 0.00 -> 0.25 [0.00,0.75] | 3 | 0.00 -> 0.00 | 0.00 -> 0.00 |
| header, nosql, ssti, secret | 7 | 0.00 -> 0.00 | 0.00 -> 0.00 | 4 | 0.00 -> 0.00 | 0.00 -> 0.00 |

The dev gain (+0.15) is mostly not repeated on test (+0.04). The models added are general, but
each one matches a narrow code shape, and 169 commits hold few repeats of any shape. Read the
test columns as the real effect.

Precision did not move: the findings on click (0), requests (0), flask (3, 0.30/KLOC) and
Django (60, 0.36/KLOC) are the same before and after, and `scripts/eval_corpus.py` prints the
same table (precision 0.96, recall 1.00, no noise on clean repositories).

## Why dev cases were missed

| Cause | Where it shows | Status |
| --- | --- | --- |
| Sink not modelled: path-prefix containment, archive entry names, `tarfile.extractall`, `torch.load`, `sympify`, lxml `XMLParser`, `rejectUnauthorized: false`, `HTTPConnection`, `HTTPFound`, `writeHead` / browser redirects, Vue `innerHTML:` | path, deserialization, code, xxe, TLS, ssrf, redirect | modelled |
| Source not modelled: NestJS `@Query`, `request.raw.url`, Hono, Tornado `get_argument`, template-tag parameters | ssrf, redirect, xss | modelled |
| Taint lost: multi-line object literals, TypeScript annotations, `import requests as x`, a caller one or two JS calls up, `self.method(url)` | ssrf, redirect | fixed |
| The sink is a library API handed a parameter (`def fetch(url): requests.get(url)`), with no request object in sight | ssrf, path, code | not reported: every API client looks like this |
| Library parsing and normalisation bugs (URL parsers, sanitisers, header joining, template compilers, code generators) | redirect, xss, code | no sink to match |
| Missing check or wrong logic: nonce or signature validation, trust anchors, allow-lists, permissions | verify_disabled, ssrf | not a static pattern |
| HTML built in a JS library from its own properties (SVG export, cell renderers) | xss | would need a template-literal rule; too noisy to add blind |
| The fix is in build, config or version files, or the other half of the repository | all | unreachable |
| Protocol input that is not an HTTP request (FTP commands, MCP arguments after parsing) | ssrf, command | no source model |

## What static rules will not reach

0.85 per class is not attainable for `ssrf`, `open_redirect`, `xss`, `path_traversal` or
`verify_disabled` on this data. Most remaining misses are library code whose input is
untrusted only because of how the application uses it, or a validation that exists but is
wrong. Flagging every parameter that reaches a sink would raise recall and make the tool
useless on real repositories. `verify_disabled` (CWE-295) advisories are mostly about
signature and certificate logic, not a `verify=False` switch.
