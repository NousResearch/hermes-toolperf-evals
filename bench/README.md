# bench_tools.py — baseline task battery (11 tasks)

The earlier, broader benchmark that ran BEFORE the fixes were designed: 8
generic core-tool tasks + 3 hint-targeted tasks, driven through `hermes chat`
with NeMo Relay ATOF/ATIF tracing. It established the baseline waste profile
that `analysis/CANDIDATES.md` quantifies; the sharper 9-task A/B harness in
`abeval/` superseded it for before/after measurement.

Tasks: `edit_dedup`, `big_file_nav`, `search_misc`, `term_state`,
`bg_server`, `refactor`, `diag_fail`, `git_flow` (generic), plus
`hint_python`, `hint_module`, `hint_fields` (targeted at the recovery-hint
PRs).

Scores per trajectory: total turns, tool calls, tool errors, wasted turns
(retry-after-error, exact duplicates), wall time, tool-result bytes.

## Note on paths

This file is preserved as recovered from the original run (replayed out of
the Hermes session DB after `/tmp` was wiped). `ROOT`, `REPO`, and `HOME` at
the top are hardcoded to the original run box — point them at your own trees
before running. The `abeval/` harness is the parameterized, maintained
entrypoint; this battery is kept for provenance and for the 3 hint tasks not
carried into the A/B set.

```bash
python bench_tools.py run   --tag baseline --repeat 2
python bench_tools.py score --tag baseline
```
