<!-- Hand-written backlog from the benchmark results; appended to eval/SUMMARY.md by eval_all.py. -->
## How to read the numbers

- INSUFFICIENT is not a pass. It means fewer than 30 cases, no interval, or an interval that
  straddles the target. With two to six repositories the cluster intervals are wide on purpose.
- Held out: the CVE rows use only repos hashed into the test split. Dead-code history uses jinja,
  werkzeug, httpx and flask as held-out repos. Corpus and call-graph rows are tuning repos.
- Clone "spec conformance" compares AXIOM with a second implementation of its own definition.
  The hand-labelled and jscpd rows are the independent ones.
- The hand labels were written by an AI agent (`eval/clones/labels.json`, protocol inside); a
  human should review them.
- The LLM gates are AXIOM's own gates, by definition of the metric.
- Embed and SIMILAR-edge benchmarks have not merged: pending, no numbers. The GNN rows are the
  recorded result of a model that has since been removed (`eval/cve/manifest.json`).

## Backlog, weakest first

### 1. CVE functions detected and rule ranking (target 0.85)

Every miss is listed in `eval/cve_rules/results.json` (`cwe_detection.by_class.*.misses`).

- Labels are noisy: a fix touches about 5.5 functions. On fixes that touch exactly one, detection
  is far lower (1 of 30), so the headline rate is partly luck with neighbouring functions.
- ssrf: `dahlia/fedify runtime/docloader.ts:fetchDocumentLoader`,
  `dahlia/fedify src/webfinger/lookup.ts:lookupWebFinger`. The URL is a plain parameter of a
  library function; there is no request object, so there is no source.
- open_redirect: `amannn/next-intl middleware/utils.tsx:sanitizePathname`,
  `node-fetch/node-fetch src/index.js:fetch`. A missing or weak check has no sink shape.
- path_traversal: `copier-org/copier copier/_main.py:template_copy_root`,
  `anthraxx/diffoscope .../libarchive.py:get_member_names`. Paths come from archives, templates
  and config, not from HTTP.
- xss: `apache/echarts LinesSeries.ts:formatTooltip`,
  `basecamp/trix html_parser.js:parseTrixDataAttribute`. Library code builds HTML.
- code_injection: `dchester/jsonpath lib/handlers.js:evaluate` (custom evaluator).
- Many snapshots have only CWEs with no rule (DoS, authorisation, prototype pollution). No static
  rule can fix that share.

Right target: function-level ROC-AUC 0.85 is above published results (about 0.7-0.8) and only
0.32% of functions are positive. Track detection of the vulnerable function per covered CWE and
the precision of what is flagged; report ROC-AUC without gating on it.

### 2. Dead code

- Recall on removals that commit messages call unused or dead is the honest number, and it is
  low at high+medium. Misses are listed in `eval/dead_code/results.json` (`history_cases`):
  `click/core.py:Command._format_extra_help`, `click/_optparse.py:OptionParser.get_option_group`,
  `httpx/concurrency/base.py:BaseEvent.is_set`, `jinja2/optimizer.py:ContextStack.undef`,
  `click/utils.py:_get_binary_stream`. Causes: the name exists elsewhere, so a name match
  keeps it alive or demotes it to low. Resolve the receiver type instead of matching names.
  Some commits in this set say "unused imports" and remove whole classes; they are kept, unfiltered.
- medium precision: wrong on methods the standard library calls by protocol
  (`click/_compat.py:_FixupStream.read1`, `requests/cookies.py:MockRequest.has_header`,
  `click/testing.py:EchoingStdin.read1`). Treat duck-typed protocols as entry points.
- medium is mostly undecidable: public API the tests never run. Report those as low when the
  package exports the class.
- low is unusable: most low flags were executed by the test suite (registration decorators,
  `Scaffold.before_request`). Hide low by default.
- Only 2 functions in the three pinned repos are provably dead, so snapshot recall says little.
- `dead_files` flagged nothing: not measured.

### 3. LLM patches

- Verified acceptance is not measurable: the property check runs only pure module-level
  functions, and every finding sits in a route handler, a method or code with side effects, or is
  a class of fix that changes behaviour on purpose. It needs a request-context harness.
- Each finding's outcome and rejecting gate is in `eval/llm_patch/results.json` (`cases`).
  Rejected: two replies that were not one function with the same signature
  (`Vulnerable-Flask-App app/app.py:setup_users`, PyGoat `software_integrity_lab`), and
  DSVW `ReqHandler.do_GET`, which did not answer within 600 s on this machine. Ask for a smaller
  edit than a whole long handler.
- Never sent: module-level secrets (no function to rewrite) and the other findings inside a
  function already sent once.
- n is small; a larger labelled finding set is needed.

### 4. Clone recall

- Against the hand labels recall is much lower than against the spec oracle: people call
  near-identical tests and sibling decorator methods clones well below Jaccard 0.85. Misses are in
  `results.json` (`labelled.misses`). Decide whether AXIOM should report that class.
- Against the spec oracle, each miss carries its cause (`misses[].cause`): mostly the regex
  tokenizer scoring a pair under 0.85 where the `tokenize` oracle scores it over, then delegating
  wrappers skipped on purpose (`click/_compat.py:_force_correct_text_reader`), then eligible pairs
  lost in grouping. f-strings collapsing to one literal cause the false "exact" pairs
  (`click/tests/test_basic.py`). Use real lexing for Python.

### 5. Call graph recall

- decorator-returned objects: calls to `click/core.py:Group.command` and `Group.group`, uses of
  `pass_context`.
- methods on values of unknown type: `Request.prepare`, `Response.json`, `Session.get`.
- properties read on locals: `Result.output`, `Response.content`. Type the result of
  `runner.invoke(...)` and `requests.get(...)`.

### 6. Vulnerability precision and recall on the corpus

Two false positives remain (`PyGoat challenge/views.py:start_lab`,
`NodeGoat Gruntfile.js:exports`); 47 findings are too few to prove 0.90. Add labelled repos the
rules were never tuned on. `eval/PRECISION.md` reports CVE recall 0.24 on its own held-out set
(`eval/cve_detect/heldout`), consistent with the CVE rows here.

### 7. Test selection

- The share of commits with no missed test is the gate. The fail-safe union misses none but 23
  commits cannot prove 0.90: run more commits and more repos.
- Listed-only misses tests on many commits (`tests/test_compat.py::test_is_jupyter_kernel_output`).
  Never advertise it as safe.
- static alone: `click 74f0191909`, `b15f28270a`, `flask d73fa1cdcb` miss most affected tests.
- The cached rows predate the newest selector; re-run `eval_test_selection.py` after it merges.
