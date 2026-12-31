<!-- Hand-written backlog from the benchmark results; appended to eval/SUMMARY.md by eval_all.py. -->
## How to read the numbers

- Small n: check the interval, not only PASS. Dead-code "high" is 1/1; dead-code snapshot recall is 2/2.
- Held out: the CVE rows use only repos hashed into the test split. Dead-code history uses jinja,
  werkzeug, httpx and flask as held-out repos. click and requests are in the tuning corpus.
  Vulnerability precision and recall are measured on apps the rules were developed against, so
  recall 1.00 there says nothing about unseen code (compare the CVE rows).
- Not independent: the SIMILAR-edge truth is AXIOM's own clone groups. Replace it before trusting it.
- The LLM gates are AXIOM's own gates, by definition of the metric.

## Backlog, weakest first

### 1. CVE functions detected (0.20, target 0.85) and rule ranking (ROC-AUC 0.71, target 0.85)

Full list per class in `eval/cve_rules/results.json` (`cwe_detection.by_class.*.misses`).

- ssrf 0/13: `dahlia/fedify runtime/docloader.ts:fetchDocumentLoader`,
  `dahlia/fedify src/webfinger/lookup.ts:lookupWebFinger`. The URL is a plain parameter of a library
  function; no request object in sight, so there is no source.
- open_redirect 0/5: `amannn/next-intl middleware/utils.tsx:sanitizePathname`,
  `node-fetch/node-fetch src/index.js:fetch`. The bug is a missing or weak check, with no sink shape.
- path_traversal 4/26: `copier-org/copier copier/_main.py:template_copy_root`,
  `anthraxx/diffoscope .../libarchive.py:get_member_names`. Paths come from archives, templates and
  config, not from HTTP.
- xss 5/17: `apache/echarts LinesSeries.ts:formatTooltip`, `basecamp/trix html_parser.js:parseTrixDataAttribute`.
  HTML is built by library code, not written with `innerHTML` in the changed function.
- command_injection 4/12: `astropy/astropy transformations.py:to_dot_graph`,
  `jonschlinkert/mixin-deep index.js:copy` (prototype pollution filed under CWE-77).
- code_injection 3/9: `dchester/jsonpath lib/handlers.js:evaluate` (custom evaluator).
- 117 of 205 snapshots have only CWEs with no rule (DoS, authz, prototype pollution, ...). No static
  rule can fix that share.
- An independent held-out run on the detection branch (`eval/cve_detect/heldout`, not reproduced
  here) reports 68/282 = 0.24, which agrees.

Right target: **function-level ROC-AUC 0.85 is above published results (about 0.7-0.8)** and the
positives are 0.36% of functions. Function size alone scored about the same as the rules on the
ML branch's test split. Track instead (a) detection of the vulnerable function per covered CWE
(this table, target 0.85 for injection classes with a request-to-sink flow) and (b) precision of
what is flagged. Report ROC-AUC, do not gate on it.

### 2. Dead code

Precision (high 1/1, medium 0/5, low 1/106; ambiguous excluded):

- medium is wrong on protocol methods called by the standard library, not by name:
  `click/_compat.py:_FixupStream.read1` / `seekable`, `click/testing.py:EchoingStdin.read1`,
  `requests/cookies.py:MockRequest.get_full_url` / `has_header` (`http.cookiejar` duck typing).
  Fix: treat file-object and cookiejar protocol names (and methods of classes passed to stdlib
  APIs) as entry points.
- medium is mostly undecidable: 16 of 21 flags are public API the tests never run. A library
  cannot call its own public method dead; report these as "low" when the package exports the class.
- low is 1/106: 76 flagged functions were executed by the tests (decorator registration, `click`
  callbacks, `Scaffold.before_request`). "low" is not a usable finding; hide it by default or do
  not flag when the only evidence is "no static caller".
- Target: precision 0.95 is meaningful for high and medium only. Only 2 functions of 1025 in the
  three pinned repos are provably dead, so snapshot recall (2/2) carries little weight.

Recall over git history (27/31; high+medium 13/31):

- missed: `httpx/concurrency/*.py:create_queue` (3) and `trio.py:Event.is_set`: the same name exists
  on a base class or elsewhere, so overrides and name matches hide them. Resolve the receiver type.
- 14 of the 31 are only "low", mostly private-class methods whose name occurs elsewhere
  (`werkzeug/serving.py:_SSLConnectionFix.sendall`, `click/_optparse.py:OptionParser.get_option_group`).
- dead_files flagged nothing on the three repos: not measured.

Oracle limits: a private method that stdlib calls by protocol and no test runs could still be
labelled dead (`click/_termui_impl.py:_PagerWriter.writelines` is now counted ambiguous); name
matches count as "alive", which is conservative against AXIOM.

### 3. LLM patches (verified 0/9, gated 7/9)

- `verified` needs a passed property check, which was `skipped` for all seven gated patches: the
  functions are Flask handlers or modules the sandbox cannot run, and deserialization / eval fixes
  are excluded by design. So verified acceptance cannot exceed about 0 on web apps. Either give the
  property check a request-context harness or define acceptance for these classes differently.
- 12 of 21 security findings never reach the model: module-level secrets
  (`Vulnerable-Flask-App app/app.py:26-28`) and DSVW's handler are outside `_top_function`.
- rejected: `Vulnerable-Flask-App app/app.py:63` (answer took 138 s, over the product's 120 s),
  `PyGoat software_integrity_lab/app.py:44` (deserialization).
- n=9: the interval is wide. A larger labelled finding set is needed.

### 4. Clone recall (130/167 = 0.78 code+tests; jscpd 10/16)

Of the 37 missed pairs, 28 are in tests. Cause by AXIOM's own eligibility:

- 24: AXIOM's regex tokenizer scores the pair 0.75-0.85 where the `tokenize` oracle scores >= 0.85
  (`click/_compat.py:116` vs `:128`). f-strings are one literal and `True`/`False` stay distinct.
- 6: delegating wrappers are skipped on purpose (`click/_compat.py:_force_correct_text_reader` /
  `_writer`). If that stays, document it; the duplicates are real.
- 4 score below 0.75 in AXIOM's tokens; 3 score >= 0.85 and are lost in LSH or leader clustering.
- Precision (128/130): the two false "exact" pairs are `click/tests/test_basic.py:197/220/271`, where
  different f-string expressions collapse to one literal. Use real lexing for Python f-strings.

### 5. Call graph recall (default 0.91, REF 0.74)

- decorator-returned objects: `tests -> click/core.py:Group.command` (42 missed calls),
  `Group.group`, `pass_context` (35 missed REF).
- methods on values of unknown type: `Request.prepare` (24), `Response.json` (19),
  `Session.get` (16), `ParamType.fail`.
- property access as REF: `Result.output` (38), `Result.stdout`, `Response.content` / `text` / `ok`.
  Most are attribute reads of properties on locals; type the result of `runner.invoke(...)` and
  `requests.get(...)`. 66-90% of misses have a test as caller.

### 6. Vulnerability precision on the corpus (0.85)

Six `js_inner_html` on literal-only writes (`PyGoat introduction/static/js/lab_manager.js`),
`NodeGoat Gruntfile.js:exports`, `PyGoat challenge/views.py:start_lab`. The signals branch reports
0.98 after its fix (not merged here; re-run `eval_all.py --run corpus` after merging).

### 7. Test selection

- static alone 0.83: `click 74f0191909`, `b15f28270a`, `flask d73fa1cdcb` miss most affected tests.
- listed-only union passes on the mean (0.95) but misses tests on 9 of 23 commits
  (`tests/test_compat.py::test_is_jupyter_kernel_output`). Only the fail-safe union is safe.
- cached rows predate the newest selector; the impact branch has a new `results.json` (fail-safe
  recall 1.00 but it then selects the whole suite; its `fast` mode is 0.95-0.98).

### 8. AI retrieval and ML

- code search R@10 0.887, MRR@10 0.676: the query is a docstring sentence, a proxy. MRR 0.95 is not
  realistic for natural-language code search (several functions answer one sentence); gate R@10.
- SIMILAR edges precision 0.17: embedding neighbours are not clones. Either drop the claim that the
  edge means duplicate, or label a sample by hand to measure relatedness.
- GNN ROC-AUC 0.67, below the rules; keep it off. The ML branch is retraining on a rebuilt
  dataset; re-run `eval_all.py --ref gnn=<branch>` when its report is committed.
