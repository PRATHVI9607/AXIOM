<!-- Preregistered protocol of the orphan measurement; committed before the run. -->
# Dead-code recall on orphaned functions

Mature repositories hold too little dead code to measure recall, and a function their tests never
run is often called by a framework. So dead functions are made, from real ones, the way an
unfinished refactor makes them.

## Repositories

The twelve in `REPOS` of `scripts/eval_orphans.py`, at the commits listed there. None was used to
build or tune AXIOM. Those in `DEV` were, so their numbers are not reported. After the first run
neither the list, the method nor the detector changes. Only an install recipe may be corrected,
when the repository's own tests cannot start; a repository that still cannot run is listed as such.

## Truth

1. Eligible: product functions whose body the repository's tests execute (coverage 7.10.7), not
   nested, no dunder, not registered by a decorator, defined once. In a library only private names
   and private modules: nobody can show that a public API is dead.
2. Up to 60 per repository, drawn with seed 0.
3. Each is copied beside itself under a new name, and every use jedi 0.19.2 finds, in product and
   tests, is pointed at the copy.
4. The tests run with a probe in both bodies. Dead means: the copy ran and the original never did.
   A target whose original ran is dropped and the tests run again, at most four times.

Nothing of AXIOM (names, tokens, graph) takes part.

## Measured, on the same code without the probes

- Recall of `insights.dead_code`, per band (high; high and medium; any), and of vulture 2.14 at
  `--min-confidence 60`. Repositories are clusters; 95% intervals. Goal: 0.90 in any band.
- False alarms on the untouched checkout: functions the tests execute that a tool calls dead.
- The same for AXIOM 3.1.0, for comparison.

## Known limits

- Step 3 keeps functions whose uses a static tool can find, so it favours ordinary calls over
  dynamic ones. Recall on code used only dynamically before it died may be lower.
- False alarms are counted on functions tests reach, often directly, which helps every tool that
  reads the tests. They are a lower bound on false alarms in untested code.
- Dead code that is itself called only by dead code is not made here.

## Amendment before the reported run

A first attempt was stopped: with today's dependency releases the tests of starlette, black and
kombu did not start, and cleaning the checkout deleted generated files. Lark, gunicorn and kombu had
already printed a result. Since then dependencies are installed as of each commit's date, ignored
files are kept, coverage ignores the repositories' own settings, and three install recipes changed.
Every baseline except scrapy's was run to the end before AXIOM was. The detector, the repositories and the method are the same.

## After the run

Each repository had 50 minutes. Scrapy's tests take 26 minutes and the method runs them up to five
times, so it was stopped without a result.

Refreshing another benchmark on packaging and prompt_toolkit then showed two errors: a `#` inside a
string hid the call after it, and methods looked up by a built name were listed. Both were fixed, and
the same orphans judged again ("final" in `results.json`; "summary" is the detector as frozen). No
function of the twelve repositories was read for this, only the counts.
