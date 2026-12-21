# Grid 2100 data review, 21 December 2026

Reviewed commit `f694432`. A sub-agent completed the simplification pass
before starting the correctness pass. I independently checked the findings
and ran an additional queue and recovery campaign. This review leaves the
implementation, live environment, archives and workers unchanged.

## Follow-up after the review

The original findings and line numbers below refer to `f694432`. The review
itself was committed as `4bbfdf3` before making code changes.

1. **Correctness and tests** (`78aece6`). Five failing regressions reproduced
   the four issues, including separate scale and offset cases. Recovery now
   requires a successful sync and preserves the OS error. A sync write-back
   error requires [operator verification](operations.md#operation) before retry.
   Short responses exhaust the object retry budget and isolate that task.
   CAMS replay checks the pinned snapshot and complete expected metadata.
   Migration rejects unexpected CF transforms. All 121 tests passed at this step.
2. **Simplification** (`59eb5f8`). Shared the ERA5 tile definitions, replay
   checks, packing metadata, ZIP validation and migration encoding checks.
   Removed the unreachable HTTP branch. Added a regression for edge tiles
   and inconsistent saved coverage geometry. All **122 tests passed**, including
   the two local GRIB fixtures. Offline comparisons of IDs, payloads,
   priorities and order matched for all 1,500 fresh-plan tasks in `gb_large`
   and 1,680 in a test region with bounds `[52, -6, 41, 10]`. These counts
   describe fresh plans and exclude workstation-specific reuse decisions.

The [mutation rerun](diagnostics/mutation-recheck-2026-12-21.json) detected
**73 of 73** targeted edits, up from 35. Each isolated copy received one edit
and ran the recorded pytest selection with `-x`. Seven edits needed updated
expressions after the refactor. Only test failures counted. This measures
sensitivity to this particular set of faults. The disk failures were simulated.

Read-only checks against the three active layout 2 snapshots verified coordinates,
coverage shape and encoding for 33 single-level fields, six pressure-level
fields and eight CAMS fields. No archive conversion or queue reseeding was
needed. Both weather workers resumed without any blocked or quarantined tasks.

## Pass 1 — Simplification

- **Define the ERA5 tile geometry once.** [Planning](../src/grid2100_data/seed.py#L46),
  [array creation](../src/grid2100_data/weather.py#L214),
  [tile validation](../src/grid2100_data/weather.py#L397) and
  [coverage reads](../src/grid2100_data/reader.py#L87) each assume 32-cell
  tiles. Keep the dimensions with the layout version, check them against
  the stored axes and use one calculation for edge tiles. Preserve the
  interpretation of existing queue selections and older snapshots.
- **Share the encoding checks.** Use the same layout validator for a
  [previously upgraded store](../src/grid2100_data/upgrade.py#L92) and the
  [candidate snapshot](../src/grid2100_data/upgrade.py#L161). Keep the CAMS
  scale, valid range and fill code in one place. Share the ZIP member checks
  between [receipt and assembly](../src/grid2100_data/cams.py#L142), keeping
  CRC and scientific validation at their respective stages.
- **Unify the durability and replay paths.** Factor out the repeated ERA5
  manifest and commit checks for ARCO, GRIB and static fields. A common
  archive sync helper should protect fresh commits and recovered ones.
  Remove the unused repository argument to `finish_commit` when updating callers.
- **Remove an unreachable HTTP condition.** [Range resume](../src/grid2100_data/http.py#L165)
  requires a checksum. A 206 without an offset already fails at line 208.
  The [validator change check](../src/grid2100_data/http.py#L218) requires
  a missing checksum, so it can never fire. Keep the final digest check.

## Pass 2 — Correctness

### High priority — Recovery can report success after a failed disk sync

[Commit and replay](../src/grid2100_data/weather.py#L306) and
[upgrade replay](../src/grid2100_data/upgrade.py#L91) need the same durability
check. The reviewer injected persistent `syncfs` failure into a temporary
ARCO ingestion. The first attempt committed and raised an `OSError` with
no errno. A second call returned the snapshot successfully. Across both
calls there was only one attempt to sync. A crash between commit and sync
also leaves a visible marker. The missing errno prevents the worker from
identifying a storage error via its [normal pause path](../src/grid2100_data/worker.py#L116).

Preserve the OS error, check the mount and require a successful sync before
reporting a recovered commit as complete. After an actual I/O error, verify
the affected data against the retained source before clearing the fault.
Test interruption after commit and persistent sync failure separately.

### High priority — A truncated response can stop an entire backfill

The [streaming handler](../src/grid2100_data/http.py#L266) converts
`ChunkedEncodingError` into a generic transient failure. The explicit length
check immediately below instead raises `ObjectTransferFailure`. The
[worker](../src/grid2100_data/worker.py#L145) quarantines only the latter
after retry exhaustion. On a local HTTP server advertising 128 bytes and
sending three, the sixth attempt blocked the lane. The next independent
task remained pending on restart. No partial data was published.

Classify a truncated response body as an object transfer failure before the
broader Requests handler. Test both outcomes with a second independent task,
including an assertion that the failed file stays unpublished.

### Medium priority — CAMS replay can mislabel a snapshot

If layout 1 commits before the manifest is written and migration occurs
before replay, [ingestion](../src/grid2100_data/cams.py#L322) correctly
recovers the old snapshot. [Manifest creation](../src/grid2100_data/cams.py#L476)
then labels it with today's layout 2. We reproduced this with a synthetic
store. Replaying an existing manifest also accepted an invented layout,
incorrect path and empty validation because the comparison occurs before
the recovered fields are added.

Derive the version from the pinned ingest snapshot. Compare the complete
expected record, including path and validation, after resolving the snapshot.
Keep raw tile receipts distinct from the standardised array layout.

### Lower priority — Unexpected CF scaling can pass migration

A synthetic layout 1 ERA5 field with `scale_factor=0.1` and `add_offset=1`
passed [conversion](../src/grid2100_data/upgrade.py#L55). CF-aware consumers
could interpret the field differently from direct Zarr readers. Reject
unexpected scaling and offsets for decoded float32 inputs. Check the target
against its full encoding contract before promotion.

### Workstation impact

Read-only checks covered all 262 completed regional CAMS manifests at the
time of inspection, including 252 original and 10 expanded months. Layout,
Icechunk path, marker reference and validation agreed with each pinned
snapshot. All 188 weather array metadata checks across six regional stores
and their six pinned pre-upgrade snapshots passed for the relevant dtype,
scale, offset, fill and precision attributes. These checks cover metadata.
They do not simulate a physical disk failure or revalidate each source byte.
Both backfills were acquiring and the queue listed no blocked or quarantined tasks.

## Mutation testing

All 94 unmodified tests passed before and after the sub-agent campaign.
The independent control also passed all 94. Tests detected **35 of 73
distinct changes**. All 38 survivors passed the full suite. A survivor
means that the existing tests accepted an edited version. The original
implementation may still be correct. These cases were deliberately chosen
to challenge important behaviours, so the detection rate applies only to
this set. Some changes exercise overlapping protections.

| Campaign | Source edits | Detected by pytest | Survived all 94 |
| --- | ---: | ---: | ---: |
| Sub-agent, R01–R58 | 58 | 28 | 30 |
| Additional queue and recovery checks, Q02–Q16 | 15 | 7 | 8 |
| Distinct edits | 73 | 35 | 38 |

Q01 repeated the retry boundary edit R56 and yielded the same result.
The [case list](diagnostics/mutations-2026-12-21.json) gives the pinned commit,
exact source changes, results and first failing test for each detected edit.

### Tests to add first

1. **Check scientific results independently.** R21 wrote every pressure
   level to slot zero. R34 always read slot zero. R22 zeroed GRIB timing
   and version metadata. R20 left the ARCO coverage flag unset. Test two
   distinct nonzero pressure slots against decoded source values, including
   the level labels, reference times and versions. Read a fully covered ARCO
   window through the public reader. Check hourly interval bounds at midnight
   and the one-byte-under memory limit (R37, R36).
2. **Exercise the failures described above.** Inject a failed sync, a real
   short HTTP body and a crash before manifest creation. For R56, Q02 and
   Q04 assert exact attempt count, persisted backoff and independent progress.
   For Q07 and Q09–Q13 test competing cooldowns, an absent dependency,
   explicit job reset and zero, one or several matching provider jobs.
3. **Protect precision and units with independent expectations.** R07–R10
   altered precision settings. Some tests derive their expectations from
   the policy being mutated. Pin specific physical values, bit counts and
   error limits independently, including exact precipitation. Check error
   maxima and fallback counts accumulated over more than one block (R13–R14).
4. **Test negative cases in storage and replay.** Reject incorrect metadata,
   partial tiles, changed receipts and duplicate months (R06, R15, R19,
   R24–R25, R28–R29, R42). Inject mismatched read-back and check that no
   snapshot is published (R18, R31, R45). Verify GRIB error reporting (R23).
   Simulate missing chunks, a wrong checkpoint parent, a concurrent branch
   advance and a failed final sync (R41, R43, R47–R49).

### Reproduction

Use a clean checkout at the pinned commit and the locked Python environment.
Include the two small local `scratch/cds-{single,pressure}-2001-01-01T12.grib`
fixtures to exercise both integration cases. The files are excluded from
Git. The host must support local Icechunk I/O, Landlock and loopback HTTP.
No provider access is needed.

For each case make a fresh private copy. Apply only its listed substitution
to `src/grid2100_data/<module>.py` at the one-based line. Set a private
`HOME` and `TMPDIR`, point `PYTHONPATH` at that copy's `src`, disable bytecode
and pytest plugin autoload, and verify the imported package resolves inside
the copy. Run `python -B -m pytest -q -p no:cacheprovider tests` there.
The sub-agent used selected test files first, then reran each survivor with
the full suite. The queue campaign ran the full suite for every change.
Only a pytest test failure counted as a detection. There were no timeouts,
collection failures or skips.
