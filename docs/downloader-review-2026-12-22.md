# Adversarial downloader review, 22 December 2026

Three independent reviewers examined [commit 840cfb3](https://github.com/Grid-2100/data/tree/840cfb36f6e68e8807287a0b84b82be8fb0ed1d8).
This review covers satellite imagery, weather, UK PV, electricity, prices,
calendars, DER registers and shared download infrastructure. The failure
cases below used temporary queues and synthetic data. The links and line
numbers refer to the reviewed version. All eleven findings were addressed on 23 December 2026.

The existing suite passed 179 tests in the satellite environment and
skipped one GeoTIFF test. All six SEVIRI pilot tests, including that
test, passed separately with Rasterio installed in an isolated environment.
Regression tests now cover corrupt live receipts, price replay and missing
evidence, rate limiting, slot validation, gap parsing, weather failure isolation
and portal edition changes. The descriptions below document the original
behaviour. Operational capacity monitoring remains a separate follow-up.

**Fix live collection first.** A missed revision can become impossible
to retrieve. Address the satellite rate limiter before extending the trial.
For backfills, isolate a bad object while retaining the safeguards that
stop on uncertain identity, schema changes or unsafe storage.

## Live collections

1. **High — a broken gzip prevents every subsequent poll for that feed.**
   [Pending recovery](../src/grid2100_data/power/live.py#L119-L127)
   handles a bad checksum, but a malformed or truncated gzip can raise
   `BadGzipFile` or `EOFError` before the checksum check. The same receipt
   then fails [before each fresh request](../src/grid2100_data/power/live.py#L172-L186).
   Three successive runs made zero fresh INDO requests. Other feeds ran.
   Keep the failed bytes and receipt, flag the gap and continue polling.
   Distinguish decode failures from filesystem I/O errors. Test both a
   damaged header and a truncated stream across repeated restarts.

2. **High — price replay can replace a scheduled live check.**
   [Price storage](../src/grid2100_data/series/archive.py#L45-L89)
   looks up pending work by URL and request parameters. Interrupt a write
   after the raw capture but before Parquet. Replay with the same parameters
   returns success without contacting the provider, yet
   [the poll records a fresh check](../src/grid2100_data/series/archive.py#L160-L169).
   Change the date and the pending Agile capture is left behind. Elexon
   windows can also age out. Recover pending captures independently of
   [today's window](../src/grid2100_data/series/live.py#L12-L19), then
   fetch current prices. Test both paths and assert the network call count,
   original receipt time and fresh check time.

3. **Medium — duplicate suppression can conceal missing price files.**
   After a successful synthetic capture, removing its archive files while
   keeping the local pointer caused an identical response to return
   [the old success record](../src/grid2100_data/series/archive.py#L81-L89).
   None of the three files was restored. Verify the manifest, raw digest
   and corresponding daily table before discarding an unchanged response.
   Report missing evidence and preserve the actual time of any new capture.

## EUMETView

4. **Medium — one extra request can start after a throttle response.**
   The [start gate](../src/grid2100_data/eumetview.py#L136-L180)
   holds the same lock during the disk check that the error handler needs
   to signal a pause. In an offline two-thread test a 429 with a 120-second
   delay arrived during that check. The second request started about
   100 ms later. Start spacing still passed. Move the disk check outside
   the lock, signal failure immediately and recheck the stop condition and
   spacing on admission. Test with an explicit barrier inside the disk check.

5. **Medium — intermittent provider errors can block an entire day.**
   [Day-level retry accounting](../src/grid2100_data/eumetview.py#L563-L585)
   blocked an FCI day after five 503s on five different timestamps despite
   two successful maps between failures. The index held 10 of 144 images
   while the queue had no result. Persist partial counts and distinguish
   provider cooldowns from repeated failure of a specific slot. Keep a
   bound on retries of a persistently invalid response.

6. **Medium — saved metadata can defeat recovery or mislabel a map.**
   [Index loading](../src/grid2100_data/eumetview.py#L309-L316) checks the
   header. [Day completion](../src/grid2100_data/eumetview.py#L487-L516)
   checks file sizes and digests. A synthetic index with 143 mismatched
   selected times passed those checks. A malformed gap timestamp instead
   left the same task running at attempt zero across seven restarts.
   Validate the slot grid, requested and selected instants, receipt
   structure, and allowed paths on load and replay. Keep pilot references
   and same-day image reuse valid. Isolate bad metadata as a validation error.

7. **Medium — a truncated WMS error can become a permanent gap.**
   [The XML branch](../src/grid2100_data/eumetview.py#L254-L257) searches
   raw bytes. Malformed XML containing the expected phrase closed a
   synthetic 144-slot day entirely as gaps. Require a well-formed WMS
   exception with the expected meaning. Retry malformed responses.

8. **Low — a test depends on thread order.**
   [The sibling-gap test](../tests/test_eumetview.py#L340-L362) assumes
   the gap request starts first. If the 429 arrives first, the worker
   correctly prevents the sibling from starting. Use a barrier to ensure
   both requests are already in flight, and test cancellation separately.

## Weather and DER backfills

9. **High — one corrupt ZIP stops the CAMS backfill.** A same-length
   malformed ZIP raised `BadZipFile`. A CRC failure raised
   `PermanentFailure` in [ZIP validation](../src/grid2100_data/cams.py#L157-L160).
   In a two-month fixture the first failure
   [blocked the worker](../src/grid2100_data/worker.py#L145-L171) and
   the next month remained pending on restart. Classify byte corruption
   during transfer as an object failure, retry within bounds and quarantine
   on exhaustion. Retain separate checks for unexpected product structure
   and previously committed bytes.

10. **Medium — a missing saved job stops unrelated weather work.**
    A 404 on [resuming a known job](../src/grid2100_data/providers.py#L253-L257)
    blocked the worker in a two-month fixture. A 404 on result download
    instead isolated the month. Distinguish a confirmed missing individual
    job from endpoint, account and authentication failures. Keep the saved
    ID and account checks. Never automatically resubmit an ambiguous job.

11. **Medium — a DER edition change can separate bytes from provenance.**
    In a simulated crash after raw download and receipt, a changed portal
    edition after midnight caused [the old task to be superseded](../src/grid2100_data/der/worker.py#L271-L285)
    before its manifest was finalised. Two raw files had one final
    manifest. A same-day change with the same row count can also pass as
    the previous edition. Recover validated local receipts first, then
    compare portal versions around fresh exports and schedule new editions
    separately.

## Operational observations

- At review time the queue had no blocked or quarantined tasks. No pending
  live receipt was present. All 19 current price pointers referenced
  existing raw, manifest and Parquet files. Across 75 satellite indexes,
  9,046 image entries had matching requested and selected instants. The
  two recorded gaps comprised one substitution and one no-match. These
  were metadata checks. No conclusion about every image byte or provider
  response follows from them.
- **Capacity risk.** [Every reservation](../src/grid2100_data/storage.py#L250-L272)
  holds a shared lock through two full archive scans. The first post-boot
  electricity poll took 249 seconds versus a 14-second median over 20 runs.
  The first satellite invocation reached its eight-minute timeout. These
  are total runtimes. The contribution from scanning is unknown. Measure
  lock wait, scan time and provider latency separately as the archive grows.
  Preserve the storage cap and free-space checks in any optimisation.
