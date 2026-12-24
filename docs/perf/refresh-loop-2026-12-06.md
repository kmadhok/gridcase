```bash
PYTHON_DOTENV_DISABLED=1 UV_OFFLINE=1 UV_CACHE_DIR="$PWD/.perf-tmp/uv" burst run --local -- uv run --no-sync python experiments/perf/refresh_bench.py --report .perf-tmp/verify.json
```

Run from the checkout root with its installed, locked dependencies. The default compares all
four timestamps, with separate cold and warm pins and five measured warm refreshes per
timestamp. It creates and
deletes its own synthetic DuckDB under the ignored `.perf-tmp/` directory. No network or model
calls are involved. `--record` is an explicit baseline-only operation and refuses to overwrite
the golden.

The final decision uses new **interleaved baseline/candidate measurements on a heavily loaded
shared four-core machine**. The earlier calibration timings below are historical context,
not the acceptance comparator. The calling session was restarted; that interruption was not
a test or product failure.

| Contemporaneous paired measurement | Baseline | Final | Median paired reduction |
|---|---:|---:|---:|
| Median total process CPU s | 9.56786 | 8.64085 | **9.82%** |
| Median total wall ms | 12,482.95 | 10,621.49 | **13.70%** |

**Kept: round 1 only.** All 48 cold/warm computations matched the golden; the selected tests
passed. Baseline/final columns are separate medians over 20 warm samples each; reduction is
the median of the 20 pairwise percentage reductions, so it need not equal their ratio.

## Pin and measurement contract

Baseline source: `8cc932b808913d0e06e37afedf744f9ee9944c09`, both the starting branch HEAD and
local `origin/main`. No fetching was done. The starting working tree was clean. Product code
is left untouched until the baseline and negative control finish. The user explicitly asked
for uncommitted changes; the sandbox cannot stage or commit through this worktree's git dir.
The baseline golden and raw timing report are therefore saved as reviewable files before
product edits, rather than committed or staged.

Each refresh runs `now_payload`, JSON-encoded `catalog`, and `now_context` in that order, inside
one read transaction anchored with `evidence_generation`, within the server's `shared_reads`
scope. Connections use the real `connect`, including UTC, one DuckDB thread, `1200MB` memory
and `4GB` spill limits. This measures the requested three builders and read transaction, not
snapshot persistence, lock waiting, ingestion, HTTP transport or a model call.

The canonical JSON retains both page bodies, the entire context, the returned receipt map,
and every receipt built by all three stages (including page/catalog alarm receipts that those
builders discard). Full receipts include id, tool, inputs, as_of, data_version, output,
effect_size, runtime_ms, and every SQL statement and rows hash. Only the tool/alarm modules'
receipt clocks are held at zero, because runtime_ms necessarily changes on every execution.
No evidence field, SQL text or rows hash is normalized. Real wall and process CPU clocks are
measured independently. Every measured output must also equal its steady warm reference.

The four UTC cutoffs are 2026-10-13 14:20, 14:25, 15:01, and 2026-10-14 14:20. Caches are
cleared before each timestamp's cold capture, then retained through one warm reference and
five measured repeats. Both cold and warm outputs are independently in the golden.
This isolates comparisons at each cutoff and exercises existing warm caches. Reports retain
all samples; headline numbers are the median across the 20 measured refreshes, with each
timestamp's median of five also reported. Wall time on the shared host is assessed alongside
CPU time and sample spread before retaining an idea.

### Fixture calibration

- The first 1.5-million-trade calibration took 7.1–8.7 seconds per measured refresh; rejected
  as too small. Its database was 51,392,512 bytes and was deleted automatically.
- Increased to 3 million trades. Also decoupled price from market id and added cents before
  the final pin, so price crossings, sure-thing volume, and floating sums exercise more than
  trivial zeros or exactly representable whole-dollar sums. The intermediate whole-dollar
  timings are calibration only and do not count as an optimization round.
- Before implementation, the new tool-read regression tests ran red: **2 failed, 1 passed**.
  Identical reads executed twice and metadata reads three times; cursor/as_of separation
  already held when no tool caching existed.
- The cents fixture exposed existing cold-versus-warm differences on unchanged code:
  `emitted_receipts[10].sql[0].rows_hash` (the Sports category alarm) changed from
  `344589b3b263555938773d315c2b010bc3ece1a7917b38828f839da711a4e26c` to
  `ad2f9af47658bb6a2db6bbd02725af48618025146662960d554c418aec91e259`.
  Existing full-history versus tail-query summation can differ at the last bit even on
  one thread. The final harness pins both states separately, retaining unmodified hashes;
  it does not round or discard SQL hashes to make this pass. Diagnostic stores were deleted.

### Original baseline pin and historical calibration (not the final comparator)

Saved before product edits: [raw samples](../../experiments/perf/refresh_baseline.json) and
[golden](../../experiments/perf/refresh_golden.json). DuckDB **1.5.6**, Python **3.12.15**,
database **100,151,296 bytes**, with three million trades. Every cutoff's cold refresh exceeds
10 seconds (15,499.79–19,926.40 ms). SHA-256:

- Golden: `6a6c7d515562d5ff8f6b6a9d0ccf7613dd8cf7a4b2eb694042bfa3f63f268ba1`
- Baseline timing JSON: `2da8c2ad639da5dfaef6f5ad3750097ac4d0c1de93853d122b8a7a1570e63b23`
- Harness at capture: `e1ced25cd1cc0ba54742abaef99e5d0f558057f8975ab49005929e15a3a6a9a3`

| Cutoff (UTC) | Median wall ms (5 runs) | Median CPU s (5 runs) |
|---|---:|---:|
| Oct 13 14:20 | 12,333.50 | 9.66696 |
| Oct 13 14:25 | 10,533.62 | 9.12010 |
| Oct 13 15:01 | 10,831.41 | 9.47085 |
| Oct 14 14:20 | 11,996.35 | 10.28466 |

| Stage | Median wall ms (20 runs) | Median CPU s (20 runs) |
|---|---:|---:|
| Now | 4,947.28 | 4.19058 |
| Catalog | 110.51 | 0.10059 |
| Ask context | 6,207.22 | 5.26223 |
| Total | 11,688.78 | 9.60887 |

Total wall samples span **9,165.24–16,896.21 ms**, with a median absolute deviation (MAD) of
**1,259.92 ms (10.78%)**. A small uncorroborated wall-median improvement will not qualify as
exceeding noise. Stage medians do not add to the median total, as they are separate statistics.

## Pin negative control

Before changing product code, ran the full harness with `--runs 1 --negative-control`. The
flag adds exactly one dollar to `warm.ask_context.series[0].value` at the first cutoff after
the real builders finish. The comparison exited **1**, reporting
`GOLDEN MISMATCH: page, context or full receipt bytes changed`. The flag was removed for every
subsequent comparison; no product mutation or changed golden was left behind. The unchanged
control's totals were 9,533.63, 9,545.33, 10,403.03 and 10,691.60 ms (one repeat per cutoff,
not five-run medians), illustrating the shared host's wall variation.

## Round 1 — extend exact-read sharing to tools and metadata

**Hypothesis:** the existing alarm-only memo leaves duplicate whole-record tool metadata,
baseline volume statements, gap checks, generation reads and catalog fingerprints running
again against the same read snapshot. Share exact `(connection, SQL, parameters)` results
through the existing refresh scope, with no entries surviving it. Connection identity also
prevents two cursors on the same file but different snapshots from sharing results.

**Files touched:** `gridcase/store/reads.py` (new scope/helper), `gridcase/tools/base.py`,
`gridcase/store/db.py`, `gridcase/market_alarm.py`, `gridcase/catalog.py`, and
`tests/unit/test_tool_refresh_reads.py`. The server keeps its existing transaction/scope.
SQL strings, compiler, KPI definitions and receipt logging are unchanged; the tool logs the
same actual SQL and rows hash even when another invocation already executed it on that
connection. Unhashable SQL parameters fall back to ordinary execution. Returned row lists
are copied, so a caller cannot append/delete another tool's cached rows.

**Initial golden:** byte-identical at all four cutoffs, both cold and warm, SHA-256 unchanged.
The one-repeat comparison is diagnostic; the retain/revert decision uses five repeats.

**Tests:** the first completed adapted run reported **129 passed, 2 failed, 2 skipped**.
Both failures were caused by routing newly shared metadata through the alarm's old `_rows`
spy/injection hook: one injection fired recursively during `_store`, while another counted
a metadata read as an hourly read. Kept `_rows` at its original hourly/span call sites and
routed metadata directly to the same `read_rows` helper. This preserves the existing test
hook without changing SQL, memo keys or actual reads. No test assertion was edited.
The resumed full selection passed **131 tests, 2 skipped** in **211.16 s** before measurement.
The two skips are built-UI checks; `web/` was not built or edited. The saved result is
[refresh_round1_tests.txt](../../experiments/perf/refresh_round1_tests.txt).

```bash
PYTHON_DOTENV_DISABLED=1 UV_OFFLINE=1 UV_CACHE_DIR="$PWD/.perf-tmp/uv" \
burst run --local -- uv run --no-sync python experiments/perf/sandbox_pytest.py \
  tests/unit/test_ask_snapshot.py tests/unit/test_refresh_reads.py \
  tests/unit/test_ask_answers.py tests/unit/test_page_snapshots.py \
  tests/unit/test_tool_refresh_reads.py tests/unit/test_catalog_hour_cache.py \
  tests/unit/test_store_memory_limit.py tests/unit/test_store_temp_cap.py \
  tests/exit/test_m5.py tests/exit/test_m7c.py tests/exit/test_m8.py \
  --basetemp=.perf-tmp/pytest-check -q
```

### Resumed paired measurement

The user's resumed instructions replace the earlier standalone timing comparison. Exported
the exact baseline with `git archive 8cc932b808913d0e06e37afedf744f9ee9944c09 | tar -x` into
`.perf-tmp/baseline-8cc932b`, then removed its write permissions. The
[paired runner](../../experiments/perf/refresh_pairs.py) starts two persistent interpreters
and verifies the actual imported `gridcase/server/app.py` paths: one in that read-only export,
one in this checkout. Both open **one identical synthetic file** read-only. No source files
are switched underneath an interpreter, and their Python caches are separate.

For each cutoff: reset both caches, compare each cold output to its existing cold golden,
then alternate **baseline, candidate** for five warm pairs. Every warm result is checked
against its existing warm golden before it is accepted as a timing sample. The first warm
pair is included in the five; the original standalone capture instead used a separate warm
reference. The old timing run is therefore not used to calculate any improvement.

Use paired process CPU as the primary decision measure and wall time second. Raw samples,
per-stage medians, min/max, MAD, paired percentage changes and faster-pair counts are saved
after each pair in
[refresh_round1_paired.json](../../experiments/perf/refresh_round1_paired.json). The process
has a 30-minute cap, leaving time for the user's 20:20 local reporting/cleanup deadline.

Reproduce the paired run from a fresh temporary directory:

```bash
mkdir -p .perf-tmp/baseline-8cc932b
git archive 8cc932b808913d0e06e37afedf744f9ee9944c09 | tar -x -C .perf-tmp/baseline-8cc932b
chmod -R a-w .perf-tmp/baseline-8cc932b
PYTHON_DOTENV_DISABLED=1 UV_OFFLINE=1 UV_CACHE_DIR="$PWD/.perf-tmp/uv" burst run --local -- uv run --no-sync python experiments/perf/refresh_pairs.py --pairs 5 --max-seconds 1800
```

**Environment and completion:** the paired run completed in **651.85 seconds**. At individual
pair completions the one-minute host load ranged **21.34–54.12**, median **38.53**, on four
cores. Timings were taken on this **heavily loaded shared machine**. Both versions used the
same **100,675,584-byte** store and the same installed interpreter/dependencies. The original
baseline timing file is not used in the following before/after comparison.

| Cutoff UTC | CPU s baseline → candidate (median of 5) | Paired CPU reduction median [range] | Wall ms baseline → candidate (median of 5) |
|---|---:|---:|---:|
| Oct 13 14:20 | 9.26427 → 8.41458 | 9.19% [9.07%, 10.47%] | 10,773.28 → 10,031.01 |
| Oct 13 14:25 | 9.73701 → 8.71123 | 10.49% [6.08%, 12.70%] | 13,865.81 → 11,434.11 |
| Oct 13 15:01 | 9.54513 → 8.61655 | 9.85% [8.93%, 10.14%] | 11,585.05 → 10,530.36 |
| Oct 14 14:20 | 10.32135 → 9.27698 | 10.60% [6.33%, 11.61%] | 13,401.63 → 10,646.20 |

| Stage | CPU s baseline → candidate (median of 20) | Median paired CPU reduction | Wall ms baseline → candidate (median of 20) | Median paired wall reduction |
|---|---:|---:|---:|---:|
| Now | 4.24751 → 3.97414 | 5.73% | 5,288.37 → 4,909.04 | 8.73% |
| Catalog | 0.10153 → 0.04021 | 60.77% | 110.77 → 42.30 | 62.82% |
| Ask context | 5.24635 → 4.63495 | 11.72% | 6,497.51 → 5,662.36 | 13.88% |
| Total | 9.56786 → 8.64085 | 9.82% | 12,482.95 → 10,621.49 | 13.70% |

**Spread:** baseline total CPU **9.25382–10.49509 s**, MAD **0.20074 s**; candidate
**8.39954–9.39700 s**, MAD **0.16031 s**. The paired CPU reductions span
**6.08–12.70%**, MAD **0.74 percentage points**, with **20/20 positive pairs**. This repeated
CPU improvement exceeds the observed paired spread, including at each cutoff, and every
pair saves more than 5% CPU.

Baseline wall totals span **10,165.57–17,159.07 ms**, MAD **1,195.19 ms**; candidate
**9,233.09–12,992.47 ms**, MAD **698.95 ms**. Paired wall reductions span
**−12.57% to +35.91%**, MAD **7.08 percentage points**: **17/20 pairs improve**, three lose
wall time. The wall result is secondary corroboration, not proof of a gain on every refresh.
Process CPU excludes scheduler waiting but still reflects frequency/cache-contention changes;
the paired measurements are evidence for this fixture, not a production latency forecast.

**Golden:** all **8 cold and 40 warm** baseline/candidate results were byte-identical to their
existing canonical pins, including every receipt and SQL rows hash. The golden file remains
`6a6c7d515562d5ff8f6b6a9d0ccf7613dd8cf7a4b2eb694042bfa3f63f268ba1`.

**Decision: kept.** The receipt pin, all selected test assertions, and paired CPU evidence
pass the gates; the loaded-host wall median also improves. No second round was attempted:
the resumed brief permits one only if clearly cheap, and another full validation plus paired
measurement is not cheap on this host. This stop follows the resumed scope/deadline, rather
than claiming the original two-small-round or eight-round stop condition was reached.

### Test environment diagnosis

The first native pytest run was interrupted before completing a test. Stack dumps separated
slow row-by-row fixture setup from an actual stall at `TestClient.__enter__`, waiting for
AnyIO's cross-thread task submission while its event-loop thread slept in `select`. A bare
`TestClient(FastAPI())`, with no MarketCase code, reproduced it and hit a 12-second timeout.
A local socketpair probe created the pair but `send(b"x")` raised
`PermissionError: [Errno 1] Operation not permitted`.

The explicit [sandbox pytest runner](../../experiments/perf/sandbox_pytest.py) caps selector
waits at 10 ms for that test process, so the existing cross-thread queue gets processed without
a self-socket send. A bare ASGI GET then returned `{"ok": true}`. It changes no test selection,
assertion, fixture, app function or timeout and grants no network access. It is never imported
by product code or the benchmark. Native TestClient scheduling remains unverified in this
sandbox; the log reports adapted test results explicitly. This is test infrastructure,
not an optimization round or part of the measured improvement.

### Final checks and cleanup

- `uv run --no-sync ruff check`: passed across the repository.
- `uv run --no-sync mypy --strict` on all nine touched Python files: passed.
- Ruff format check on those nine files: passed. `git diff --check`: passed.
- The selected unit/exit tests passed **131, with 2 skipped**; the whole suite was not run.
  No product code changed after the passing tests and paired measurement.
- Removed the read-only baseline export, synthetic databases, abandoned pytest stores,
  temporary logs and tool cache. **`.perf-tmp` is empty.** Retained the harnesses, golden,
  historical calibration, paired raw results and test summary under `experiments/perf/`.
- Finished before the user's **20:20 local** deadline. All changes remain uncommitted;
  no PR, merge, deployment or independent review was performed.

## Not taken, needs a decision

- **Needs a separate decision/design:** cross-refresh result reuse. A cache must prove the
  same visible trades, metadata, cutoff, window and store revision; no tolerance for stale
  answers was assumed. Reusing an old receipt SQL string for a different executed query is
  excluded by the brief, not an available shortcut.
- **Not attempted under the shortened scope:** Python `Hourly`/compiled-query memoization
  or coalescing unlogged metadata aggregates. Each needs its own golden/test/paired round.
  Reusing a full hourly object is especially questionable given the existing cold/warm hash
  difference. These are untried ideas, not failed experimental rounds.
- **Separate correctness review:** investigate the unchanged cold/warm row-hash difference.
  Fixing it changes existing evidence bytes and was not part of this speed-up.
- **Not attempted:** increasing DuckDB threads (one thread preserves evidence summation
  order), changing KPI SQL/rounding, additional sources/KPIs/drivers/actions, or modifying
  question-box citation policy. No production experiment, model call, network access,
  deployment or independent review was performed.

## How the synthetic store differs from production

The fixed-seed (`20261206`) integer generator creates 3 million trades over 14 days, 512
markets across all eight watched categories, returning and newly appearing wallets, prices
on both sides of 45/55 cents and above 95 cents, and values with cents across size bands.
It reuses `tests/polymarket_synth.py::add_market`; a set-based insert avoids millions of slow
Python inserts. Collection lags two minutes, with every 97th pseudo-random trade delayed two
days, so cutoffs exclude both future trades and late knowledge. A collector gap and four
coverage marks exercise missing-data boundaries. Three fixed concluded cases populate both
investigation lists. These are constructed case records, not model investigations.

Production is an approximately 11 GB store with a longer, uneven record, much larger and
less regular wallet/market populations, real gaps, metadata churn and late loads. The
synthetic store is below 1 GB, comfortably fits under the memory cap and is read-only while
timing; it does not reproduce production memory pressure, spilling, concurrent ingestion,
service load or model use. Five repeated refreshes at each fixed cutoff keep the existing
hour/catalog caches warm; production usually advances its cutoff and loads a new generation
between refreshes. The paired run shares one synthetic file but uses two isolated processes;
production uses the server's cursor lifecycle. Optional NumPy/pandas are absent locally; the
production dependency environment was not inspected. The benchmark omits lock waits and
snapshot persistence. Native HTTP test scheduling remains unverified under this sandbox;
the assertion results above use the explicit polling runner. No whole-suite run was done.
No production latency claim follows from these measurements.

Built and checked by Codex; independent reviews are left to the lead.
