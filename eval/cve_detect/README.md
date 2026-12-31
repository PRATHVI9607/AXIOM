# CVE detection recall

How often `axiom check` flags the code a real advisory fix changed, in the pre-fix snapshot.

`split.json` lists 282 fix commits from OSV (PyPI and npm), split by repository into dev (169)
and test (113). Repositories linked by one advisory stay on one side. Rules were written
looking at dev misses only. `fresh.json` lists 130 more, from advisories published on or after
2026-09-01 in repositories that are in neither half.

```bash
python -I eval/cve_detect/score.py --data /tmp/cve-data --split dev --fetch \
    --clean ~/.cache/axiom-eval/{click,requests,django}
python -I eval/cve_detect/select.py fresh --osv PyPI.zip npm.zip --since 2026-09-01
```

`select.py` holds the selection and split rules and their seed (`axiom-cve-1`). `split.json`
was drawn before the script existed, from a pre-filtered OSV snapshot, so it cannot be
regenerated bit for bit; `assign_split` is the rule that split it. The fresh set postdates
2026-09-01, not the rules: the OSV snapshot (2026-12-30) is older than they are. Its repositories
were never looked at while writing them.

`--fetch` reads the pre-fix blobs of the changed files through bare git repositories. Nothing
is checked out or executed. Only the changed files are analysed, so a call edge into an
unchanged file is not visible, and recall here is a lower bound for a whole-repository run.

A hit is a finding of the advisory's CWE class at risk >= 0.5:

- **strict**: on a function the fix changed.
- **one-hop**: strict, or one non-guessed call edge away from such a function.

## Results

RESULTS

## Why dev cases were missed

| Cause | Where it shows | Status |
| --- | --- | --- |
| Sink not modelled: path-prefix containment, archive entry names, `sympify`, lxml `XMLParser`, `rejectUnauthorized: false`, `HTTPConnection`, `HTTPFound`, `writeHead` / browser redirects, Vue `innerHTML:` | path, deserialization, code, xxe, TLS, ssrf, redirect | modelled |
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
