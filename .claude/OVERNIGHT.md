# Overnight plan (2026-12-01 → 06:00 IST). The user is away and has authorised continuing plus pushing to main when green.

Order of work. Builders are axiom-builder (sonnet); reviews are axiom-reviewer (opus).
1. Finish the running builders.
   - Security precision/recall: eval/corpus.yaml and scripts/eval_corpus.py. Targets: recall ≥0.8, and 0 findings ≥0.7 on click/requests/express.
   - Dashboard left-sidebar redesign. The lead must view the screenshots in /tmp/claude-1000/axiom-shots/.
   - Insights core: axiom/services/insights.py, per the contract in the session scratchpad INSIGHTS.md.
2. Insights wiring:
   - API: /api/v1/insights/{pid}/... with summary, deadcode, cycles (+ break_suggestions), hotspots, articulation, modules, clones, impact.
   - CLI: `axiom insights|deadcode|impact`. `axiom check` notes stay report-only.
   - Clone members need source_text. Dead-code items need end_line.
3. Single-core speed. Baseline on 1 CPU: Django 22.7 s, click 2.1 s, express 0.55 s. Target: Django under 6 s on 1 CPU.
   - Run tree-sitter queries in C instead of a Python tree walk.
   - Mask comments/strings using the tree-sitter tree instead of tokenize.
   - Parse each Python file to an AST once and share it.
   - One combined regex per language.
   - Read each file once.
   - Run patches only on files with signals.
   - Then add a multi-core ProcessPool and a content-hash cache at .axiom/cache, and add a scripts/bench.py single-core benchmark.
4. Usefulness review: Opus plays a skeptical first-time user on the corpus outputs and the dashboard. Fix anything unclear or not actionable.
5. Push gate (all must pass):
   - ruff, black, isort, mypy
   - pytest with ≥80% coverage
   - Postgres integration (docker, a db name containing "test")
   - dashboard lint/build/vitest/playwright
   - extension compile/test
   - the corpus benchmark
   - an Opus review with no critical or high findings
   Then push, then `gh run watch`.
6. Update HANDOFF.md with an overnight report: numbers before and after, and open decisions for the user.

Rules:
- Commit only green work. No force-push, no history rewrite, no Co-Authored-By trailer.
- On a rate limit, resume the agents after the reset via SendMessage.
- Record anything risky or ambiguous in HANDOFF.md under "Decisions for you" instead of guessing.

## Progress log
- Step 1 is done and committed as 1cbde16.
  - Benchmark: recall 0.40 → 0.97, precision 0.33 → 0.94, 0 gate hits on the clean repos.
  - Insights core is in, and the sidebar dashboard has been checked from screenshots.
- Running now:
  - (A) wiring builder: API, CLI, dashboard bands aligned to 0.85/0.70/0.40, real-backend e2e, cleanup of `_is_ip` and the patch accept/reject duplicate.
  - (B) single-core perf builder: services only. Target Django ≤6 s on 1 CPU with identical output.
- After A and B: multi-core ProcessPool + .axiom/cache in cli.py, then the Opus usefulness review, the push gate, then the HANDOFF overnight report.
- Remember: the 10k insights perf test is marked slow until B optimises it.
- Builder A (wiring) is done but uncommitted, so it gets committed together with B's work.
  - insights API, CLI insights|deadcode|impact, dashboard bands aligned, real-backend e2e passing.
  - Lead added worker.ensure_functions and replaced the API's access to the private `_states`.
- Waiting on B (perf). After it lands, run the full gate, then commit.
- 04:31: perf builder B resumed after the rate-limit reset (it was mid-way through gnn_service). A's work is still uncommitted, waiting on B.
- 05:00: commit 57c7424 (local only) has insights API/CLI/UI wiring and 2x single-core speed: Django went from 22.0 s to about 10 s on the same core, with identical output. All gates were green, including Postgres.
- Running now:
  - Opus pre-push review + usefulness review (read-only)
  - multi-core + content-cache builder (cli.py, scan_cache.py)
- Next: fix HOLD items, commit, push, `gh run watch`, then the HANDOFF overnight report before 06:00.
- 05:10: multi-core and cache done (uncommitted). Django on 12 cores: 5.3 s cold, 3.6 s warm. Lead routed AXIOM_CACHE_DIR through config. Waiting on the Opus review.
- 05:31: pushed 1d34e00; CI watching; HANDOFF status written.
- 05:41: DONE. CI is green on all jobs. The watchdog cron was deleted.
