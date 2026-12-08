# Operations, diagnostics, and ingestion tools

[Back to README](../README.md) · [中文说明](./operations_zh.md)

This runbook covers logs, live diagnostics, MinerU, offline ingestion, retrieval replay, migrations, and backfills. Script-oriented shortcuts are also indexed in [scripts/README.md](../scripts/README.md).

## Unified command entry

### SQLite connections for offline maintenance

Use the project's database, snapshot and merge commands for writable maintenance.
SQLite v106 includes exact-UTC expression indexes using the deterministic
`sn_utc_us` schema function. Application connections and the bundled offline
backup, migration, shadow-validation and merge paths register it automatically.
The app-free database diagnostic also registers an equivalent stdlib callback
on its read-only snapshot so cascading-delete query plans remain available.
For a custom Python connection that writes Ask rows, runs `VACUUM`, or performs
`PRAGMA integrity_check` or `EXPLAIN QUERY PLAN DELETE` with cascades, call
`app.repositories.sqlite_functions.register_sqlite_functions(connection)` before
the operation, using the matching checkout and `PYTHONPATH=backend`. This pure
registration changes no data and performs no SQL. Ordinary read-only `SELECT`,
SQLite's backup API and `quick_check` do not require the callback; a standalone
SQLite shell does not supply it for writes or full integrity checks.

### Upgrading chat context capacity

Before starting the upgraded service, add actual endpoint limits
`context_window_tokens` and `max_output_tokens` to every chat service in the
file selected by `MODEL_SERVICES_CONFIG`; optionally declare its separate
`max_input_tokens`. There is no inferred compatibility default. Missing/invalid
capacity refuses startup; an invalid live edit keeps the previous configuration.
Embedding/rerank and offline operation need no chat capacity fields. See the
[deployment reference](./deployment-and-configuration.md#system-model-services-scheduling-and-diagnostics).

For legacy environment migration, supply `--context-window ROLE=N` and
`--max-output-tokens ROLE=N` for each configured chat role; these options are
repeatable. Inspect the generated preview before applying. Roles sharing one
physical service use the most restrictive supplied capacity. The tool never
rewrites an existing deployment configuration automatically.

During large reports, check the material-processing receipt for extra calls,
compression depth and per-stage omitted/partial/invalid material counts. These
are processing counts, not unique source counts or proof of full coverage.
Context overflow, exhausted processing budget and invalid compression have
distinct stable errors and do not imply an unavailable service. Reducing research
scope or correcting the declared endpoint capacity is preferable to repeating
unchanged requests. Diagnostics contain counts and budgets only; do not log
evidence or compression content while investigating.

Use `bash scripts/cli.sh --help` or `npm run cli -- --help` to discover the grouped
operator commands. The [command index](../scripts/README.md#统一-cli-入口) owns
the group catalog and minimal examples; this section owns the operating boundaries.
`batch` accepts every existing `batch_ingest.py` phase and option;
`batch-ingest` is an alias.
The `ingest`, `all`, and `reparse` phases automatically skip notebook
name/description refresh throughout source processing, including failures, and
do not refresh at the end. No extra flag is required. Source summaries and paper
metadata still run; notebook field values and automatic/manual ownership are
preserved, so subsequent online operations can refresh automatic fields normally.
The `ingest`, `all`, `reparse`, and `kg` phases also skip the per-source automatic
scale-index build and fold queueing and the agent-understanding consolidation
trigger (the trigger counter still accumulates, so consolidation runs at the
notebook's next source change or a manual rebuild). `ingest` never extracts KG,
even into a notebook that already has one; run `kg` afterwards. `kg` and `all`
rebuild the unified KG at their end and rebuild the scale index only for a
base-tier notebook or one that already has an index; `ingest` and `reparse` print a
notice when an existing index was not updated (run `kg` or `index`).
Existing scripts remain supported; their trailing arguments, exit codes, locking,
confirmation flags and signal handling are retained. The shell/Python entry keeps
the caller's working directory, so relative input/output arguments keep their meaning
(npm runs from the project root). Ordinary application commands do not automatically
start plugin services; the explicit `extensions services start` command does.
`extensions check` checks the configured imports and settings without constructing
a repository; it does not establish service readiness or inspect runtime admin toggles.

Deployment-aware commands use the [shared Python launch environment](./deployment-and-configuration.md#shared-python-launch-environment).
The independent tools retain their existing environment policies: `diag`, standalone
log/process diagnostics, explicit trace export, and tools owning `--env-file`
(MinerU batch parsing, selected-source preparation, and the reflect shadow rig)
do not receive an implicit root-dotenv preload. The same applies to model-env migration,
Markdown image embedding, source-fact auditing and trace-file analysis, which operate
on explicit inputs. Their own parsers and environment selection remain authoritative.
Top-level/group help does not read deployment settings
or import application/plugin code. Leaf help uses the existing parser; positional
legacy maintenance commands receive safe usage help before opening any repository.
Selected-source preparation and non-dry-run reflect `report`/`search` additionally merge only
`PYTHONPATH` from their selected file, leaving all other environment values to their
original configuration owners. Reflect selects these paths after its own argument parser;
other reflect operations do not preload deployment paths. Its child backend uses the shared launcher with
the actual selected file, including a file restored from saved restart state.

Consolidation is at the public entry and environment layer. In particular, rebuilding
chunks is different from filling missing vectors, forced re-extraction/denoising is
different from resumable ingestion, and online scale builds keep their own per-notebook
lock instead of the offline batch-index maintenance lock. Developer gates, examples,
benchmarks and hardcoded historical scripts remain outside the operator catalog.

### Schema ownership: only the service and `database migrate` migrate

Two processes migrate the schema: the service at startup (which also seeds the built-in
accounts) and the explicit migration command:

```bash
# stop the API and every background writer first
bash scripts/cli.sh database migrate --confirm-service-stopped
# or name the deployment's env file explicitly (it alone selects the database):
bash scripts/cli.sh database migrate --env-file /path/to/deployment.env --confirm-service-stopped
# in the offline package, from its root:
PYTHONPATH=backend .venv/bin/python -m app.scripts.migrate_database --confirm-service-stopped
```

Without `--env-file` the command reads the ordinary deployment settings: exported environment
variables first, then the file `SILICON_NOTEBOOK_ENV_FILE` names, else the root `.env`. With
`--env-file` it reads that file alone and ignores exported variables — the same contract as the
selected-source preparation below.

Three conversion tools also write schema, and are deliberately outside this rule because each one
works on a target or copy no service is using, never on the live database in place:
`database migrate-postgres` (`migrate_sqlite_to_postgres.py`, a dedicated empty PostgreSQL target
it refuses to reuse), `database shadow start-forward` (the forward-shadow target, which never
receives application traffic), and `database merge` (`merge_dbs.py`, which migrates private
temporary copies and writes a brand-new output database).

Every other command that opens the database is a *schema guest*: `batch` (every phase,
including `backfill-images`), the `maintain`, `kg` and `scale` commands (including `maintain
delete-leftovers` and `maintain promotion-targets`, which open the database directly), `maintain
selected-source`, `maintain knowhow` with `--use-llm`/`--apply`, `maintain global-attribution`,
`maintain navigation`, `eval replay`, the reflect rig's `search`/`report`, and the developer eval helpers. A guest
never migrates and never seeds, so it never rewrites the admin password, whatever
`SILICON_NOTEBOOK_ADMIN_PASSWORD` the operator's shell carries. Before it opens anything it
checks, on one bare connection, that the database is at exactly this build's schema (SQLite
`user_version`; the PostgreSQL ledger is exactly `1..N` with matching checksums). Otherwise it
exits with status 3 (`build_scale_index.py` keeps its documented status 2) and a message naming
the reason and the remedy — both spellings of the migration command, the unified entry and the
offline package's module form — and creates nothing: no SQLite file, no `-wal`/`-shm` pair, no
PostgreSQL ledger. When the PostgreSQL check cannot connect at all (a malformed URL, wrong
credentials, an unreachable host) it exits with status 2 and one fixed message that names no
user, password, host, port or database; when it connects but cannot read the ledger (a
statement timeout, a lock wait, a missing privilege) it exits 2 with a second fixed message,
equally free of connection details and of the server's error text. The handshake is bounded by
`POSTGRES_POOL_ACQUIRE_TIMEOUT_SECONDS` and the two reads by `POSTGRES_STATEMENT_TIMEOUT_SECONDS`.
Stopped-service maintenance commands re-check the schema after taking the maintenance lock, so a
`database migrate` that ran in between is never worked against.

| What the check found | Remedy the message gives |
| --- | --- |
| One or more versions behind (`SQLite v97`, this build needs `SQLite v98`) | stop the service and run `database migrate`, or start the upgraded service once (startup migrates); if the database belongs to a service still running the older version, run the command from that version's checkout |
| Never initialized (no SQLite file, `user_version` 0, no PostgreSQL ledger) | start the service once — only it creates the database and writes the built-in accounts |
| Newer than this build, or a ledger with gaps or different checksums | run the command from the checkout the service runs |

An upgrade that is followed by offline maintenance is therefore: stop the service → upgrade the
checkout → `database migrate --confirm-service-stopped` (or start and stop the upgraded service
once) → run the maintenance commands → start the service.

`database migrate` requires `--confirm-service-stopped` on both backends (the flag is an
operator assertion; it does not stop anything). It runs the same migrations the service runs at
startup, holds the same database-wide maintenance lock as every PostgreSQL maintenance command
(a held lock is reported, not waited on), never seeds, and is a no-op on a current database. It
refuses a database that was never initialized, one newer than this build, or a mismatched ledger.
Exit status: 0 migrated or already current, 2 missing confirmation, an unreadable `--env-file`,
the maintenance lock is held, or the database cannot be reached, 3 the database cannot be migrated
by this build. The database URL is never printed.

## Plugin companion services

The development, production, backend-only, and packaged startup entries prepare
the shared Python environment, start explicitly configured companion services,
wait for readiness, then start the application. Their stop/exit paths release
the managed processes they own. Declare services in `EXTENSIONS_CONFIG` using the
[configuration reference](./deployment-and-configuration.md#companion-service-configuration).
No configured services means no companion processes.

Companion readiness does not replace the main application's existing readiness
contract: `npm run start` still launches the application in the background without
waiting for backend readiness. An application failure after that handoff requires
the ordinary stop command; it is not a failed companion-start attempt.

```bash
bash scripts/cli.sh extensions services validate
bash scripts/cli.sh extensions services start
bash scripts/cli.sh extensions services status
bash scripts/cli.sh extensions services logs
bash scripts/cli.sh extensions services stop
```

`validate` checks service configuration, executable entries, environment references,
and plugin imports/settings without starting services or connecting to a database.
`start` performs the same preflight, serializes lifecycle changes, starts dependencies before
dependents, and returns only after readiness. A matching healthy session can be
reused; a changed configuration or effective launch environment requires explicit
stop/start. The comparison includes the inherited environment except shell
bookkeeping (`_`, `SHLVL`, `PWD`, `OLDPWD`): npm-added variables or a different
`PATH` may therefore prevent reusing a session first started directly through CLI.
Use the same entry/environment consistently, or stop the old session first.
Reuse rechecks every required service, including external dependencies, without
blocking another terminal's stop command. A failed recheck leaves the existing
session under its original ownership. Launchers forward cancellation while waiting
for companion startup, so interruption does not wait for the full readiness timeout.
The start controller acts on the first cancellation only: a second Ctrl-C or TERM
during its rollback is absorbed, so the rollback finishes. To force it out, `kill -9`
the controller process and then run the ordinary stop command. SIGQUIT (Ctrl-\)
also works when `extension_services.py start` runs in a terminal's foreground, but a
launcher's background controller inherits SIGQUIT ignored. If the launcher itself
disappears while companions are starting (killed, even with SIGKILL), the
controller treats that as a cancellation, up to and including the moment the
session turns ready: it rolls back what it started (a reused session is left alone)
and removes the launcher's receipt. A controller has exited by the time startup completes, so a
running session never depends on the launcher that started it.

A failed attempt rolls back only its own new processes, never a previously reused
session or an external service. `stop` runs in reverse dependency order, verifies
the saved process ownership, and uses graceful termination before forced cleanup.
It does not identify targets by occupied ports or a PID alone.

`npm run dev` (`scripts/dev.sh`) keeps both servers in the foreground, so Ctrl-C, TERM and
HUP are its ordinary way out. It shares its wind-down with `scripts/prod.sh`
(`scripts/launcher_cleanup.sh`, which prod.sh uses when it is interrupted before its
hand-off). uvicorn and `next dev` are the launcher's direct children (each started with
`exec`, with no npm or shell layer in front), so the launcher sends SIGTERM to both at
once and the signal reaches the server itself. It then waits up to
`START_CLEANUP_GRACE_SECONDS` (default 10 seconds; a positive integer, anything else exits
2 before anything starts), SIGKILLs a server that is still running (stderr says `startup
child PID <n> did not stop after SIGTERM; sending SIGKILL`), reaps both and only then
stops the companion services this launch started. The exit status is 130 for Ctrl-C, 143
for TERM and 129 for HUP.

A further Ctrl-C, TERM or HUP during that wait (uvicorn prints "CTRL+C to force quit")
does not kill the launcher: it ends the wait at once, SIGKILLs the servers still running
and still stops the companion services and removes the receipt, with the exit status of
the first signal. This holds for the signal a terminal sends: Ctrl-C reaches the whole
foreground process group, so it interrupts the launcher's own wait as well, and that
interruption no longer aborts the wind-down (the launcher runs with `set -e`; the
wind-down does not). A second Ctrl-C is noticed through that interrupted wait, so one that
lands in the instant between two polls is missed (press it again), and so is a repeated
SIGINT sent to the launcher's pid alone (`kill -INT`), because bash runs no trap for the
signal whose handler it is still inside; either is only noticed when the grace window ends.
Repeated TERM and HUP sent to the pid are noticed at once. A child whose pid
a signal arrived too early to record (the signal lands between the fork and the
assignment) is found through `$!` and stopped as well.

Before `dev.sh` starts `next dev` it runs the frontend's UI plugin sync
(`node scripts/sync-ui-plugins.mjs` from `frontend/`, what `npm run dev` ran as the
`predev` hook) as a direct child of its own. A failed sync starts no frontend, stops the
backend and exits with the sync's status; a cancellation during the sync stops the sync
and the backend the same way; a backend that exits meanwhile ends the launcher with the
backend's status and stops the sync. When one server stops on its own later, the launcher
exits with that server's status after stopping the other the same way. Neither launcher
passes `--timeout-graceful-shutdown` to uvicorn: the grace window is the only bound on
shutdown.

`status`, `logs`, and `stop` use stored run state, so repairing/removing the current
TOML does not make an older run unmanageable. `logs` shows safe lifecycle events,
not raw child output, probe bodies, command arguments, paths, or environment values.
The service must separately own any sanitized application log it needs. Unexpected
managed-process exit marks the session failed and stops its remaining managed
services; there is no automatic restart or optional-service degradation.

For troubleshooting, first run `extensions services status` and `logs`, then
validate the current configuration. Check installed executables, config-relative
working directories, required environment references, readiness behavior, and
dependency references. Correct the cause and perform stop/start. `extensions check`
is a separate import/settings diagnostic and cannot prove a service is ready.
Batch ingestion never starts services implicitly; start them explicitly or use
the full application launcher first. The admin plugin switch affects access only.

## Global Ask recovery

Global Ask jobs survive browser disconnection; reopen `/ask` to poll the saved conversation.
Server startup marks unfinished global jobs `interrupted` and prompts resubmission. Ordinary
repository construction and offline tools do not recover jobs owned by a running server.
Graceful shutdown signals cancellation and waits within the configured shutdown budget before closing
shared model and database resources. Workers cannot save after that close boundary; unfinished durable
jobs remain running until startup recovery marks them interrupted. A cancelled or interrupted job cannot
later overwrite its terminal state. Inspect skipped/degraded notebook receipts before interpreting a partial
answer: reduce the selected scope after timeouts, and prepare scale indexes to improve semantic recall.
Skip reasons deliberately do not name a cause; the machine-readable one is the `chunk_federation_skipped`
event, which under a global run additionally carries a `reason` beside the notebook, the failing exception's
class name and the elapsed milliseconds — never a message, SQL or question text. A leg abandoned because the
phase budget expired while it was still executing carries `lane="abandoned"`, so an operator can tell a leg
this run gave up on from one that finished. The reasons are `timeout` (the per-notebook budget expired,
PostgreSQL cancelled the statement, or SQLite interrupted it), `saturated` (no connection could be leased
in the remaining budget — the pool is full, the query never ran, and the operator lever is pool size or
concurrency, not the user's scope), `queue_deadline` (the phase budget expired while the notebook was still
queued behind the shared retrieval pool — nothing was asked of the database, so "narrow your scope" would be
the wrong advice) and `unavailable` (everything else). Rows carrying `arm="keyword"` belong to the global
bilingual keyword recall supplement, which has NO coverage receipt: exclude them when counting skip events
against receipts. That arm reports once per call (a `reasoning` run may call it more than once) as `ask_stage` with `stage="global_keyword_arm"` (participant,
notebooks-with-hits, merged and failed-notebook counts plus latency, no text). The single-notebook keyword supplement
(shared by `chunk` mode, `reasoning`'s first-round seed lexical arm and `search_chunks`'s `keywords`) likewise
records no model error and shows no banner when it fails; it emits one `ask_stage` event with
`stage="chunk_keyword_union"`, `status="failed_open"`, carrying only `notebook_id` and the exception class name
`error_type`. A failed `reasoning` corpus-language probe (planning/reflect, or the understanding step that writes the
confirmed-intent keywords) likewise emits only one `ask_stage` event
(`stage="reasoning_corpus_langs"`, `status="failed_open"`, `error_type` only); keywords fall back to zh/en and the
ask proceeds. Rows carrying `arm="exact"` belong
to the global exact-identifier lookup arm and are excluded the same way; that arm reports once per call (only
when the query names something probe-worthy; a `reasoning` run may call it several times) as `ask_stage` with `stage="global_exact_arm"` (participant,
notebooks-with-hits, merged-passage, merged-section and failed-notebook counts plus latency, no identifier,
question or path text). `chunk_federation_evidence_unavailable` reports that
a call's evidence fingerprints could not be read, which makes the affected citations reportable by name as
unverifiable. The terminal citation recheck never withdraws an answer: it judges every citation and anchor,
marks the failed ones (`changed`, `source_gone`, `unverifiable` on the wire) and delivers the answer whole.
A by-id pointer snapshot counts as a run's first real snapshot, so an element whose knowledge-graph pointer was
read before an edit and whose text an enumeration read after it, within the same run, is reported `changed`
although the answer was written from the later text; this errs toward reporting a change and is kept on purpose.
`global_ask_citations_partial` reports such an answer with counts only (`checked`, `failed`, the three
per-kind counts and a `reasons` map over the internal codes `changed`, `source_gone`, `unattested`,
`unreadable`, `unattributed`, `out_of_ceiling`); `unattested` means no producer registered a retrieval-time
snapshot for that element. `global_ask_citation_scope_diagnostic` is emitted beside it only for
`unattributed` / `out_of_ceiling` references — those can only come from a retrieval-layer defect (a channel
that skipped attribution or leaked past the frozen ceiling) and need a fix; the rest are races with an
editing user. `global_ask_citation_check_read_failed` (`read`, `error_type`) reports a terminal read that
failed, whose references are then reported unverifiable. `producer_evidence_attested` (`producer`;
`method` = `read` with an `elements` count, `pointers` with `elements`, `read` and the `attested` / `live` /
`dead` / `unknown` / `already_unknown` counts — `attested` counts ids this run already registered with a real
snapshot, `already_unknown` ids it already declared unreadable, which are not read again — or `passages` with a `passages` count for the mix branch's KG-overlay passages,
producer `kg_overlay_passages`) and `producer_evidence_unavailable` (`producer`, `reason` =
`read_failed`/`no_reader`, `elements`, optional `error_type`) cover the retrieval-time registration outside
the federated fan-out; a cancelled run raises its cancellation and emits neither. Rows written before this change that the old recheck voided keep their stored
sentence. The retired global
retrieval lane's `global_retrieval_skipped` and `global_retrieval_ann_starved` events no longer exist.
Lexical degradation is no longer disclosed per notebook; it emits `chunk_bruteforce_skipped` like any other
run, and `degraded_notebook_ids` now means only that some of that notebook's retrieval legs failed.
Libraries are retrieved in parallel, bounded per process by
`GLOBAL_ASK_RETRIEVAL_CONCURRENCY` and shared fairly between IN-FLIGHT FEDERATED CALLS (a `reasoning` job
federates several times at once); a widened scope therefore costs connections, not only wall time.
A global run uses the engine's own retrieval-run kinds (`ask_chunk` / `ask_reasoning`) rather than a
category of its own, and a large participant's leg never cold-loads a shared whole-library index. What
tells them apart is `scope: "global"` on the event: every event written inside a global run (each stage's
`ask_stage`, `retrieval_run_stats`, skip receipts and so on) carries it, with `notebook_id` unchanged (the
anchor for run-level stages, the searched library for a federated leg); `scripts/diag_retrieval_latency.py`
lists a global run's run totals separately as `ask_chunk(global)` / `ask_reasoning(global)`.

**Global conversations after a participant notebook is deleted**: the deletion's final transaction (the
one that writes `retained_user_activity`, with the same `USER_ACTIVITY_RETENTION_DAYS` expiry) stamps
`global_ask_jobs.retained_until` on the global Ask jobs that used the notebook. Those turns stay readable to
their owner during the window, are hidden by the read gate the moment it passes, and are deleted
physically by startup recovery or the next notebook deletion (with any conversation they leave empty).
When "the global conversation will not open after a library was deleted" is reported, look at that column
first: empty means the turn was never stamped (the library was deleted before this mechanism existed, or
through the orphan clean-up path) and the 404 is the old rule; a value with a 404 usually means another,
still-existing participant the owner can no longer read -- a deliberate conservative rule, not a fault;
a read over MCP / an Agent token is always 404, also by design. On PostgreSQL the stamp reads only the
matching jobs through `idx_global_ask_jobs_participants` (GIN); SQLite has no such index, so there the
stamp is a full table scan (an `instr` byte prefilter on the raw payload, then `json_each` on the rows that
pass) inside the deletion's final write transaction -- SQLite is a mirror deployment of bounded size, and
this is a known trade-off.

### Global Ask attribution backfill (`scripts/backfill_global_ask_attribution.py`)

From SQLite v98 / PostgreSQL 0078 on, the transaction that moves a global Ask job to `done` writes the
notebooks it is attributed to into `global_ask_job_notebooks(job_id, notebook_id)` (searched ∪ cited; when
both are empty, the participants minus the skipped ones — `global_ask_attribution.job_attribution`) and sets
`global_ask_jobs.attributed = 1`. The notebook analytics panel's 「提问」 counts the global answers attributed
to the notebook from it. The migration does **not** backfill: jobs that finished before the upgrade carry
`attributed = 0` and no rows, and the panel keeps counting them through the old payload predicate
(`attribution_sql`) — the same number as after the backfill, only slower.

**Automatic backfill**: on every start, once the service is ready (beside `memory-orphan-sweep`; it never
delays readiness), the startup log first writes `global ask attribution: N done job(s) with attributed=0`;
when N is above 0 it submits **one** background pass (job name `global-ask-attribution-backfill`) that ends
with `global ask attribution backfill: written=… skipped=… unreadable=… pending_after=…` (counts and an
exception class only). Normally nothing has to be done by hand after an upgrade.

**Manual re-run / preview**:

```bash
PYTHONPATH=backend python scripts/backfill_global_ask_attribution.py --dry-run   # read-only, reports what is pending
PYTHONPATH=backend python scripts/backfill_global_ask_attribution.py             # write
```

- Both share `run_backfill`: pages by job id (`--batch-size`, default 500), one transaction per page. On
  PostgreSQL the page's rows are first locked with `SELECT … ORDER BY id FOR UPDATE SKIP LOCKED`, **never
  waiting**: a row another transaction holds (a notebook deletion's `stamp_retained_turns`, say) is skipped
  and left for the next pass (counted in `skipped`, reported by `pending_after`), so the pass cannot form a
  lock cycle with a deletion; one UPDATE … RETURNING that re-checks `attributed = 0` then flags them and the
  rows are inserted. A `40P01` all the same retries the page. Idempotent; a plain re-run after an
  interruption handles only what is left; `--after-id` resumes after a given id, `--limit` caps one run.
- The command **does not own the schema**: like every maintenance command it is a
  [schema guest](#schema-ownership-only-the-service-and-database-migrate-migrate) — no migration DDL against a
  live database, no seed step (which rewrites the admin password unconditionally). A database not at this build's
  schema (so never one short of v98 / 0078) is refused (exit status 3, with the reason and the remedy), never
  migrated. Safe while the service runs.
- A job whose payload does not read back as a `GlobalAskJob` is only reported (`--report` writes one
  `{"job_id", "reason": "payload_unreadable"}` line each, never content) and left as it is, still counted
  through the payload predicate. Exit status: 0 done, 1 such jobs exist, 2 usage error or the database
  cannot be reached, 3 the database is not at this build's schema (behind, never initialized, newer than
  this build, or a ledger with gaps or different checksums).
- Progress: `SELECT COUNT(*) FROM global_ask_jobs WHERE status='done' AND attributed=0` is what is left (it
  reads the partial index `idx_global_ask_jobs_unattributed`, empty once the backfill is done). After a large
  backfill run `VACUUM ANALYZE global_ask_jobs` (and `global_ask_job_notebooks`) on PostgreSQL: the pass
  rewrote most done job rows, and the planner only picks plans for the new distribution once statistics and
  the visibility map are refreshed.

**Cost until the backfill has caught up**: on PostgreSQL the unattributed part reads only the unattributed
jobs **this notebook took part in**, through the partial index intersected with the participation GIN index,
so its cost is proportional to that number — #935 measured ~270–300 ms for 1535 participating jobs with
production-size payloads; SQLite has no participation index, so the unattributed part parses the payload of
**every** unattributed job of the site, proportional to the site's unattributed count. Local ABAB (5000 done
global jobs site-wide, ~8 KB payloads; the panel read's extra time over not counting global answers at all):

| Notebook took part in | Backend | Nothing backfilled | Half | Backfilled |
| --- | --- | --- | --- | --- |
| 50 | PostgreSQL | +1.2 ms | +1.4 ms | +0.3 ms |
| 50 | SQLite | +34 ms | +17 ms | +0.04 ms |
| 1500 | PostgreSQL | +23 ms | +19 ms | +3.2 ms |
| 1500 | SQLite | +34 ms | +17 ms | +0.33 ms |

That is why the service backfills on its own after readiness; once it has, the panel's count reads the
attribution table only. The rows the completion path writes add a negligible amount to the job's final
write transaction (PostgreSQL about +0.05 ms; within noise on SQLite).

### Navigation-page marker backfill (`scripts/backfill_navigation_chunks.py`)

From SQLite v101 / PostgreSQL 0082 on, chunk construction judges which chunks are navigation pages — a
table of contents, a list of figures or tables — from the document's own structure only: a chunk whose
text is mostly the titles of *other* parts of the same source, in document order, covering a whole stretch
of them, outside the part they belong to (`app/services/navigation_chunks.py`; no label words, no TOC-line
patterns; the five conditions and their thresholds are in
[Navigation-page detection](./product-and-api.md#navigation-page-detection)). Where the document's
numbering or breadcrumbs show its hierarchy, a chapter's own overview paragraph or a summary table of its
own subsections is chapter content and is not flagged; a document with neither gives no such signal, and
such a paragraph or table is judged by the other conditions alone. The
build writes `chunks.navigation = 1` for them and, in the same transaction as the chunks, sets
`sources.navigation_scanned_at` to the same instant as `chunked_at`: the stamp is a generation token, and a
source is judged exactly when the two are equal. Retrieval leaves navigation chunks out of ranking. A source
with more headings than the detection cap is not judged (its chunks stay 0) and the build or pass records
the content-free event `navigation_detection_skipped` (`notebook_id`, `source_id`, `stage`,
`reason=too_many_titles`, `title_count`); a detector error never fails a build — its chunks are written
unflagged and unjudged and `navigation_detection_failed` (`notebook_id`, `source_id`, `stage`,
`error_class`) is recorded. The migration does **not** backfill: sources chunked before the upgrade (or
while `NAVIGATION_DETECTION_ENABLED=false`) carry a NULL stamp, or one that differs from their `chunked_at`,
and rank as before until judged.

**Automatic backfill**: on every start, once the service is ready (beside the global Ask attribution
backfill; it never delays readiness), the startup log writes `navigation backfill: N source(s) to judge`;
when N is above 0 it starts a pass in the light maintenance pool (job name `navigation-backfill`). Each job
judges one page of pending sources and submits the next page as a new job, so the pass never holds a
light-pool worker for long; the last job writes `navigation backfill: judged=… sources_changed=…
chunks_changed=… busy=… abandoned=… failed=… pages=… pending_after=…` (counts and an exception class only).
Per source it takes the ingestion service's per-source chunk lock without waiting, reads the source's
headings and chunks, judges, and writes only the rows whose flag changed plus the stamp in one
compare-and-set transaction that commits only while the source's `chunked_at` is unchanged; otherwise the
source is abandoned and stays pending. On PostgreSQL that transaction runs under a lock timeout below
`deadlock_timeout`, so when it meets a source deletion (which locks in the opposite order) the backfill is
always the side that gives way. A source whose lock is held is *busy*: the lock is held by a parse or
re-chunk of that source (which stamps it itself), but also by the checkup's vector backfill, the source
catalog's write barrier and the MCP source probes, which do not — busy sources get one bounded retry
round at the end of the pass, and whatever is still busy then waits for the next start. Each notebook whose
chunks changed is marked dirty once per page. Mirrored notebooks (`notebooks.sync_origin` set) are never
touched (below). The pass does nothing while detection is switched off, and stops at the next source once
an offline batch scope is active. Normally nothing has to be done by hand after an upgrade.

**Preview, manual re-run, rollback** (the scope is explicit: `--notebook-id <id>` or `--all-notebooks`):

```bash
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --all-notebooks --dry-run                  # read-only: per-source chunks / flagged / changed
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --notebook-id nb-… --dry-run --show-sections # also lists the flagged chunks' section labels
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --all-notebooks --confirm-service-stopped    # judge what is pending
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --all-notebooks --rescan --confirm-service-stopped  # re-judge every chunked source
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --all-notebooks --clear --confirm-service-stopped   # data-level rollback
```

- The command is a [schema guest](#schema-ownership-only-the-service-and-database-migrate-migrate) (`maintain
  navigation` in the unified CLI): no migration, no seed; a database not at this build's schema is refused with
  exit status 3. Writes use the same compare-and-set as the service pass and need no in-process lock; on
  PostgreSQL a write (re-run or `--clear`) requires `--confirm-service-stopped`, a dry run does not.
- `--clear` sets every flag in scope back to 0 and every stamp back to NULL in one transaction (it scans
  `chunks`; on PostgreSQL under the maintenance statement-timeout floor) and marks the affected notebooks
  dirty. With detection still on, the next start
  judges those sources again: to keep them cleared, set `NAVIGATION_DETECTION_ENABLED=false` first. To stop a
  misjudgement at once without writing anything, switch the read side off with
  `RETRIEVAL_NAVIGATION_FILTER_ENABLED=false`. A write while detection is off is refused (exit status 2); a
  dry run is allowed.
- Mirrored notebooks (incremental-sync targets) carry the source environment's flags and stamps: neither the
  pass nor the CLI (including `--clear`) writes them. Judge or clear them on the source environment and let the
  next import bring the result; on the target itself the only lever is the read-side switch above.
- Exit status: 0 done; 1 some sources were not judged (generation changed under the pass, the write gave way
  to a lock, the source chunk lock still held after the retry round, or a source failed) — re-run; 2 usage
  error or the database cannot be reached; 3 the database is not at this build's schema.
- Progress: what is left is
  `SELECT COUNT(*) FROM sources s WHERE s.chunked_at IS NOT NULL AND (s.navigation_scanned_at IS NULL OR
  s.navigation_scanned_at IS DISTINCT FROM s.chunked_at) AND s.notebook_id NOT IN (SELECT id FROM notebooks
  WHERE sync_origin <> '')` (SQLite: `IS NOT` for `IS DISTINCT FROM`). A backfill or `--clear` rewrites
  `chunks` rows: with incremental sync enabled, the next export carries them and the target rebuilds its
  derived indexes on import ([incremental sync](./incremental-sync-design.md)).

## Sources past 9 999 elements: derived data built out of order

A parsed source's element ids are `el-<source_id>-NNNN` (the parse index, zero-padded to four
digits). Before SQLite v105 / PostgreSQL 0086 every reader took the byte order of those ids as
the document order, which breaks from the 10 000th element on: `...-10000` sorted between
`...-1000` and `...-1001`. Since this release every reader orders a source's elements by
`created_at`, then the number of digits of the index, then the id
(`backend/app/repositories/element_reading_order.py`). Sources of at most 9 999 parsed elements,
knowhow cells and promotion evidence read exactly as before. Deep copies and imported
notebooks reading out of order is a separate, pre-existing defect, fixed separately: see
[Deep copies and imports: element order](#deep-copies-and-imports-element-order). Nothing
is rewritten: the order is computed from the
id, so the source detail view, citations' containing pages, the document overview, typed
listings (formulas, tables, images) and procedure-step order are right at once.

What was **built** from the old order for such a source stays as built until it is rebuilt:

- **chunks** (and their embeddings, generated questions and navigation-page flags): a passage
  near element 1 000 could hold elements 10 000-10 999 between 1 000 and 1 001;
- **KG extraction**: its windows read the elements in the old order;
- a **command catalog** previewed or extracted from such a source, and an `--dry-run` of the
  image backfill planned against one (re-plan before applying).

Find the affected sources: exactly the elements whose index has more than four digits (both
backends; this reads every element row once, so run it off-peak on a large database):

```sql
SELECT s.notebook_id, e.source_id, COUNT(*) AS elements_past_9999
FROM source_elements e JOIN sources s ON s.id = e.source_id
WHERE (CASE WHEN substr(e.id,1,length(e.source_id)+4)=('el-'||e.source_id||'-')
       THEN length(substr(e.id,length(e.source_id)+5))
            -length(ltrim(substr(e.id,length(e.source_id)+5),'0123456789'))
       ELSE 0 END) > 4
GROUP BY s.notebook_id, e.source_id;
```

Rebuild each affected source:

- **Retrieval only (chunks, navigation flags, chunk embeddings):**
  `PYTHONPATH=backend python scripts/build_chunks.py <notebook_id> --source <source_id>`
  rebuilds that one source without re-parsing or re-extracting; its embedding cost is that
  source's own chunk count. Without `--source` the command rebuilds every user source of the
  notebook and pays embeddings for **all** of the notebook's chunks -- prefer `--source`. On
  PostgreSQL this is offline maintenance: stop the API and every background writer first and
  add `--confirm-service-stopped` (the flag only declares that you did; it stops nothing).
- **Everything (also KG extraction):** **「重新解析」** in the source detail view re-parses the
  document and rebuilds everything derived from it, in the new order.
- **Mirrored notebooks** (`notebooks.sync_origin` set) are rebuilt in their **source
  environment**; incremental sync carries the rebuilt rows over. Do not rebuild a mirror in
  place.
- **Image backfill:** images an earlier `backfill-images` run skipped as `alignment_drifted` on
  such a source (the old order broke the alignment walk) can be restored by running it again
  for that source (`--source-id`) after the rebuild.

Sources below the boundary need nothing.

## Deep copies and imports: element order

A deep copy and a `.snbk` import keep each element's `created_at`, but used to mint every
non-knowhow element a random `el-<uuid>`. Readers order by `created_at`, the number of digits
of the index, then the id, and the digits term of such an id is always 0, so a copied source
read in random id order within each instant -- out of order at any size: the source detail
view, citations' containing pages, the document overview, typed listings, procedure-step
order, and the element order any **later** re-chunking, re-extraction or image backfill of
the copy reads. A chunk's own `element_ids` list kept its order, so retrieval was unaffected.

Since this release a copy or import **carries** the original id's index over:
`el-<old source id>-<suffix>` becomes `el-<new source id>-<suffix>` (`-NNNN`, indexes past
four digits and the backfill's `-gMMM` kept as they are), and an id of any other form
(promotion evidence `el-promo-<hash>`, the `el-<uuid>` of an earlier copy) becomes
`el-<new source id>-~<old id>`; knowhow cells are still recomputed from the projection's
formula. Every reader therefore orders the copy element for element as it orders the
original, a copy of the copy too, and no id grows with each generation of copies
(`copied_element_id` in `backend/app/repositories/element_reading_order.py`). Chunks, the
evidence of knowledge objects and facts, fact elements and element vectors are rewritten
through the same map as before and still name the same element.

**Existing copies:** copies and imports made before this release **still read out of
order**; this release does not rewrite them. To find such sources (both backends; reads every
element row, so run it off-peak on a large deployment):

```sql
SELECT s.notebook_id, e.source_id, COUNT(*) AS minted_elements
FROM source_elements e JOIN sources s ON s.id = e.source_id
WHERE s.source_type NOT IN ('knowhow', 'promotion', 'memory')
  AND substr(e.id,1,length(e.source_id)+4) <> ('el-'||e.source_id||'-')
GROUP BY s.notebook_id, e.source_id
HAVING COUNT(*) > 1;
```

It also lists sources that no copy made but whose ids have an unusual form (development seed
data, for example); check that a listed source came from a copy or an import before acting.

What can be done today (either one, both done by users):

- **The original still exists:** copy it, or export and import it, again; the new copy reads in
  the original's order. Delete the old copy once it is no longer needed.
- **The original is gone:** click **「重新解析」** (reparse) on the source in the copy. It mints the elements
  from the document again (`el-<source id>-NNNN`) and rebuilds that source's chunks and
  knowledge-graph extraction (model calls); images backfilled before need another
  `backfill-images` run for that source (`--source-id`).

There is no maintenance command that rewrites existing ids in place, and none is planned
(decided 2026-10-29): element ids are also named by citations in answer history, reports and
share snapshots, and by the incremental sync change log, so an in-place rewrite would have to
rewrite those too or leave their anchors dangling.

## Automatic memory suggestion operations

Personal mode, numeric rails and reader scopes are defined in
[Automatic user-memory suggestions](./product-and-api.md#automatic-user-memory-suggestions);
bindings, online index prebuild and rollback order are in the
[deployment reference](./deployment-and-configuration.md#system-model-services-scheduling-and-diagnostics).
Check `/api/system/config` for wiring and model readiness separately. A user's
`manual` mode is normal, not a stalled job. Deployment/class gates stop new work;
they do not stop candidate expiry.

The unreleased SQLite v106 / PostgreSQL 0087 migration also creates local
`memory_suggest_read_fences` and an enabled-user partial index. Fences contain only
notebook/user ids and the latest complete read-loss instant; they prevent delayed
old Ask completions replaying a previous membership. There is at most one row per
pair, with no TTL. Notebook deletion cascades it; account cleanup treats it as
scaffolding. It is excluded from notebook copies and cross-environment sync;
shadow cutover preserves it and database merging retains only the primary side.
No historic read-loss periods are reconstructed or backfilled during upgrade.

PostgreSQL mode writes use a dedicated transaction advisory barrier exclusively;
read-loss transactions share it, before any group/notebook/user/switch/job row
locks. This prevents an uncommitted opt-in escaping the captured reader set.
Different notebooks' revocations still run in parallel. Ordinary mode reads and
answer-completion hooks take no such lock. These short, database-only transactions
may briefly queue a low-frequency mode change behind a revocation; no model or
provider operation runs while the barrier is held. Account-switch cleanup follows
the exclusive side before row locks (after its existing auth advisory).
The opt-in instant is sampled after acquiring the SQLite write lock or PostgreSQL
mode barrier. Group membership gains (including invites and owner promotion) lock
their granted notebooks after the group root, so overlapping gains and revocations
cannot record a false read loss or discard a continuously readable window.
Unsharing samples its read-loss instant after deleting the link memberships in
that same transaction, separately from the preceding token update's instant.

Use `AUTO_MEMORY_SUGGEST_ENABLED=false` to stop suggestion runs, or the clarified /
repeated / corrected class switches to isolate one signal; corrected uses
`AUTO_MEMORY_SUGGEST_CORRECTED_ENABLED`. Restart with the changed deployment
settings. Unadopted drafts remain available for review and bounded expiry; ignored
and expired rows are not automatically deleted. Storage can therefore grow even
with the creation budget. Users may delete their own rows explicitly. Disabling
with `delete_unadopted` reaches only still-candidate rows in currently readable
notebooks, not inaccessible or rejected records.

The server recovers running jobs alongside the existing agent-profile recovery,
counts each interruption as a failed batch attempt, then schedules expiry after
readiness. The existing periodic deletion-sweeper thread runs an independent
expiry pass; a delete-sweep failure cannot suppress it. Claimed suggestion jobs
also expire their owner's overdue drafts before backlog checks. Hygiene runs
even when deployment or all class switches are off. There is no extra sweeper
thread to start manually; offline repository clients must not run server recovery
against an active job owner.

`memory_suggest_run` records only owner/notebook ids, outcome, per-signal counts,
deduplication/decline/write counts, model status and latency. `memory_lifecycle`
adds `suggestion_created` and `suggestion_expired`, with `suggested_signal`.
No question, answer, title, content or exception message belongs in these events.
Investigate `failed` by its exception **class** / reason code, `model_unavailable`
by bindings, and `backlog` / `daily_cap` as normal budget gates. A repeatedly
failing or interrupted batch eventually reports **`model_status="gave_up"`** in
the run event; it is not a `last_outcome="gave_up"` job state. Its cursor passes
that batch, so later triggers can proceed. No automatic immediate retry occurs.

Read-only, model-free aggregate inspection:

```bash
python scripts/auto_memory_stats.py --db .local/silicon_notebook.db
python scripts/auto_memory_stats.py --database-url "$DATABASE_URL" --since 2026-10-01
```

An optional `--notebook-id` narrows scope. The script opens SQLite read-only with
`query_only`, or a PostgreSQL read-only connection, and writes no rows. Its JSON
contains signal/status totals, adoption/ignore/expiry funnel, matured deprecation
cohorts, job outcomes/reason codes and persisted citation-card counts. It prints
no content or memory ids. It cannot count retrieval hits that never became
citation cards, and deleted rows cannot contribute to historical deprecation
rates; treat these as explicit measurement limits. `--since` accepts an ISO date
or datetime (naive means UTC); SQLite answer filtering compares stored timestamp
text and can differ at mixed-offset boundaries. Prefer a consistent UTC snapshot
when comparing cohorts. Do not treat these aggregates as an end-to-end answer
quality evaluation; model-consuming evaluations require separate authorization.

Evaluate `clarified`, `repeated` and `corrected` separately against the
[D11 class-exit thresholds](./product-and-api.md#automatic-user-memory-suggestions).
The third class has its own deployment switch; low adoption of one class does not
require disabling the others. Use the per-class funnel's `adoption_rate` (adopted
divided by adopted, ignored and expired decisions; pending rows are excluded),
with retained aggregate evidence for cumulative proposals. A current database
snapshot cannot reconstruct deleted proposals, so it cannot alone establish that
the cumulative threshold was reached. This is an operator review, not an automatic
shutdown. Record the decision in the
[evaluation exit ledger](../fangan_todo.md#实验开关评估出口), change the relevant
class switch and restart; existing suggestions remain reviewable and expiry continues.

## Ownerless Memory sources

After the service reports ready, every server start runs one background pass (job name
`memory-orphan-sweep`) that deletes Memory-derived sources whose Memory is gone: a source whose
`memory_id` is NULL or empty (left by notebook copies made before copies stopped carrying Memory), or
whose `memory_id` points at a row that is missing or not `confirmed` (residue of a hard delete). They go
through the same Memory-source removal as a member's exit or a hard delete, in calls of at most 200
sources of one notebook (a page is split by notebook, so one call's transaction touches one notebook): the orphan's evidence is stripped from any shared object it was merged into (the shared object
stays), every concept cluster one of its objects belongs to or was minted from goes whole together with
the review candidates naming it, and its elements, element/object/relation vectors, knowledge objects and
relations, facts, cluster members, extraction runs and any chunk rows go with it; the notebook is marked
for a knowledge-graph rebuild. The pass never calls a model. A start with nothing to sweep runs no job and
writes no event.

The events carry identifiers and counts only: `memory_orphan_sweep_started`;
`memory_orphan_sweep_failed` with `source_id` and `error_class` for one source that could not be deleted;
`memory_orphan_sweep_completed` with `deleted`, `gone` (removed by another writer between the read and the
removal: a call's sources minus what it removed) and `failed`. A call that fails is retried one source at a
time, so one failing source never holds back the others; any error of that source counts as `failed`,
including a refusal because it is not a Memory source (the orphan query never returns one). A failed
source is skipped and retried at the next start; three failed sources in a row end the pass and leave the
rest for the next start. A read of the orphan list that fails (for example a statement timeout) emits `memory_orphan_sweep_failed` with `error_class` only and ends the pass the same way. There is no progress marker: the orphans themselves
are the queue, read in id order 1,000 at a time (the page size only bounds one statement, never the
outcome).

To confirm completion, `SELECT count(*) FROM sources s WHERE s.source_type = 'memory' AND
NOT EXISTS (SELECT 1 FROM memory_items m WHERE m.id = s.memory_id AND m.status = 'confirmed' AND
m.id <> '')` should return 0 after a clean start; checkup item `H12`
(read-only, repair action `none`) reports the same count for one notebook. The probe is one pass over
`sources` per page. Measured on PostgreSQL 16 with 1,000,000 sources (300,000 of them Memory sources, random ids, 320,000 Memory items, machine load average about 45): the startup probe (`EXISTS`, zero orphans) 1.7 s, one page of the read 0.5 s (200 rows) to 0.7 s (1,000 rows) with no orphans and 1.5 s when 5,000 orphans exist, checkup's per-notebook count 28 ms; the earlier spelling with `OR` walked `sources` by primary key and needed 59 s for the probe. The predicate is deliberately one decorrelatable `NOT EXISTS` (no `OR`) so the planner uses an anti join. Every deletion also redacts the notebook's retained model-output diagnostics, once per orphan source, exactly as any source deletion does, so a sweep quietly clears those diagnostics for the affected notebooks. `H12` is a count only: it names no source, owner or content. On SQLite
the removal also drops the `kg_objects_fts` rows of the deleted objects (the Memory removal does, unlike an
ordinary source deletion); `chunks_fts` keeps its rows for deleted chunks, exactly as after any other
source deletion (a Memory source normally has no chunks).

## Memory export size limit

`MEMORY_EXPORT_MAX_BYTES` (default `268435456`, 256 MB; minimum 1) caps the content a member's
Memory export (`GET /notebooks/{id}/memories/export`) holds in memory. The export reads all of
the member's Memory in that notebook in one snapshot before sending, so the server keeps it
in memory for the duration of the download; past the limit the read stops and the request
answers 413 `export_too_large` with the item count and the limit, before anything is sent.
Size it to the worker's memory: one export holds at most this much content (plus per-item
metadata), and concurrent exports add up. Each item's content is at most 40,000 characters.

## Memory isolation in the knowledge graph

Knowledge-graph rows derived from a member's Memory belong to that member only (product contract:
[Memory in the knowledge graph](./product-and-api.md#memory-in-the-knowledge-graph)). Upgrading to
PostgreSQL 0067 / SQLite v87 removes what earlier versions mixed into the shared derived layers,
and one background pass after startup rebuilds what the migration cannot.

**Before deploying: the census.** Run
`PYTHONPATH=backend python3 scripts/memory_isolation_census.py --database-url <snapshot URL> --storage-dir <storage dir> --all-signals`
on a production snapshot taken **before** the upgrade. It is read-only and calls no model. It
prints:

- every notebook the post-readiness pass will rebuild: set F (holds a Memory source, always
  rebuilt) and the queued notebooks of set G, each with the signal that queues it (and, with
  `--all-signals`, every signal on its own);
- every notebook it will queue a full scale build for (set SCALE: a pre-isolation scale index, or
  a pre-isolation standalone visualisation over `VIZ_SYNC_BUILD_MAX_OBJECTS` objects, on a
  non-copyable notebook);
- for each notebook its object count and `merge_review_pairs`, the ambiguous seed pairs its last
  rebuild sent to the model; one more rebuild sends about as many.

Three limits of the census: `merge_review_pairs` is read from `kg_rebuild_checkpoint`, which the
migration deletes for F, so a census run after the upgrade shows 0 for F; the pairs do not include
the concept-description calls, so read them as a lower bound; and the SCALE list is the set that
will eventually be queued, not when (a scale build is queued only once the notebook's knowledge
graph is isolated, see below). Concept descriptions are written for multi-member concepts only,
and regenerated only where the name or the quotes changed or where the last attempt failed and
left the description empty (the quotes are the first 8 after de-duplication and sorting; an old
description is reused by a signature of the name and those quotes, even when the canonical id
moved); communities need no model. A dirty notebook has already moved its `kg_mutation_seq`
since its last rebuild, so its input version has changed anyway: for a notebook that will be
refreshed sooner or later, this merge-review cost is paid earlier, not added; it is added only
for a notebook nobody would ever refresh. Cost of the check itself, measured: 3.3 s and 610
statements for a clean 1M-object notebook (3.2–11.1 s depending on cache).

**The migration.** Upgrading to PostgreSQL 0067 / SQLite v87 runs one transaction. Its summary
line goes to the **PostgreSQL server log** (`RAISE LOG`) on PostgreSQL and to the **application
log** (`silicon_notebook.sqlite.maintenance`) on SQLite:
`memory-kg-isolation migration: affected_notebooks=… memory_objects=… clusters_removed=…
communities_removed=… memory_chunks_removed=… private_kept=… promotions_rejected=…
conflicts_applied_on_shared_nodes=… conflicts_applied_on_shared_edges=… cross_owner_stripped=…
evidence_scan_notebooks=… seed_check_notebooks=…` (counts only). `private_kept` counts
Memory-derived objects that keep shared evidence a manual merge folded into them; only the
Memory's owner sees them.

- If the migration exceeds `POSTGRES_STATEMENT_TIMEOUT_SECONDS`, or cannot take its lock within
  `POSTGRES_LOCK_TIMEOUT_SECONDS`, the transaction rolls back and startup reports "not ready".
  Raise the value and restart; nothing is half-applied. Measured: slowest statement 1.9 s at 2M
  objects.
- Statements on narrow tables that have no index on the side being deleted read the whole table
  once: mention edges by concept took 3.0 s at 15.6M rows. The evidence scan grows linearly with
  the largest notebook in F that is not a public library, or is a public library whose reverse
  index is not attested: 2.3 s at 1M objects × 8 evidence items, 13.5 s to read all evidence of a
  2M-object library.
- With sync change capture enabled, the migration's deletes are captured (161k log rows at the
  measured scale, about 10% slower) and the next export carries them. Either disable capture
  before upgrading and re-enable it afterwards, or let the export carry the deletes (the 0065
  precedent).

**Applied conflicts that changed shared rows.** The migration deletes every conflict candidate
that references a Memory-derived object or relation, applied ones included. The summary line's
`conflicts_applied_on_shared_nodes` / `_edges` count the applied conflicts that had changed a
shared object or relation for a Memory one: a node `modify` merged a payload into the shared
object, a node `discard` set the shared object to status `conflict`, and an edge `discard` that a
Memory relation won set the shared relation's review status to `rejected`. The migration does not restore those rows. The only way to get
their list is to run this read-only SQL **before** upgrading (same text on both backends), because
the candidate rows no longer exist afterwards:

```sql
WITH m AS (SELECT ko.id FROM knowledge_objects ko JOIN sources ds ON ds.id = ko.source_id WHERE ds.source_type = 'memory'),
     mr AS (SELECT kr.id FROM knowledge_relations kr JOIN sources ds ON ds.id = kr.source_id WHERE ds.source_type = 'memory')
SELECT k.id, k.notebook_id, k.kind, k.resolution, k.winner_ref, k.left_ref, k.right_ref
FROM kg_conflict_candidates k
WHERE k.status = 'applied' AND (
  (k.kind = 'node' AND (
     (k.resolution = 'modify' AND (k.left_ref IN (SELECT id FROM m) OR k.right_ref IN (SELECT id FROM m))
      AND (CASE WHEN k.winner_ref IN (k.left_ref, k.right_ref) THEN k.winner_ref ELSE k.left_ref END) NOT IN (SELECT id FROM m))
     OR (k.resolution = 'discard' AND k.winner_ref IN (k.left_ref, k.right_ref) AND k.winner_ref IN (SELECT id FROM m)
      AND (CASE WHEN k.winner_ref = k.left_ref THEN k.right_ref ELSE k.left_ref END) NOT IN (SELECT id FROM m))))
  OR (k.kind = 'edge' AND k.resolution = 'discard' AND k.winner_ref IN (k.left_ref, k.right_ref)
      AND k.winner_ref IN (SELECT id FROM mr)
      AND (CASE WHEN k.winner_ref = k.left_ref THEN k.right_ref ELSE k.left_ref END) IN (SELECT id FROM knowledge_relations)
      AND (CASE WHEN k.winner_ref = k.left_ref THEN k.right_ref ELSE k.left_ref END) NOT IN (SELECT id FROM mr)))
ORDER BY k.notebook_id, k.id;
```

**Approved promotions of Memory content (checkup H10).** H10 > 0 means approved generic
promotions copied Memory content into a public library. The migration and checkup leave approved
promotions as they are; the deployment owner decides, after listing them with (same text on both
backends):

```sql
SELECT pc.id AS candidate_id, pc.notebook_id AS source_notebook_id, pc.object_id AS memory_object_id,
       b.notebook_id AS public_notebook_id, b.id AS public_object_id,
       CASE WHEN b.source_candidate_id = pc.id THEN 'created_from_memory' ELSE 'absorbed_memory_evidence' END AS how
FROM promotion_candidates pc
JOIN knowledge_objects b ON b.source_candidate_id = pc.id OR (pc.base_match_id <> '' AND b.id = pc.base_match_id)
WHERE pc.status = 'approved' AND pc.object_type <> 'memory'
  AND EXISTS (SELECT 1 FROM knowledge_objects ko WHERE ko.id = pc.object_id AND ko.notebook_id = pc.notebook_id
      AND EXISTS (SELECT 1 FROM sources ds WHERE ds.id = ko.source_id AND ds.source_type = 'memory'))
ORDER BY pc.id, b.id;
```

**The marker.** `unified_kg_state.memory_isolation_version`:

- 0 = awaiting the isolated rebuild (notebooks that held a Memory source — a public library that
  holds one included; it is rebuilt by the same startup pass, no manual step, and checkup H11
  tells you such libraries exist — and notebooks the check queued);
- 2 = awaiting the post-readiness check (every other notebook with clusters, including public
  libraries and notebook copies; a copy gets a state row of defaults);
- 1 = isolated.

**The pass after readiness.** One background pass runs after the service reports ready:

- it checks every 2 (event `memory_isolation_seed_checked`, outcome `queued` or `clean`, with the
  signal name `dirty` / `seed` / `stale_reference`); a queued notebook is reset like the migration
  reset F and set to 0;
- it rebuilds every 0 (`memory_isolation_rebuild_started` / `_completed`) through the ordinary
  rebuild path; the marker goes to 1 only after the rebuild returned normally;
- `_deferred` means the notebook's rebuild slot was busy (a user rebuild or relink, or the offline
  CLI); a timer re-runs the pass up to 20 × 30 s per process start, then the next start continues;
- `_failed` (stage and exception class) keeps the marker; the notebook is retried at the next
  start.

The startup orphan-Memory sweep (`memory-orphan-sweep`) is submitted before this pass, but the two
run concurrently — the sweep on an ordinary daemon thread, this pass in the heavy maintenance pool —
so submission order is the only ordering. An orphan the sweep deletes while its notebook is being
rebuilt leaves that notebook dirty for its next rebuild; the result is correct either way, at worst
one rebuild more.

The pass never deletes a curator's merge decision: when a notebook is queued, only a merge
candidate whose sentinel side was minted from an object that no longer exists is removed. Text of
a deleted Memory can survive in a superseded generation of clusters or communities. No reader reads
it, since every reader reads the published generation only; it is removed by the reclamation that
runs before the next rebuild, or by startup recovery (`_reap_stale_community_generations` and its
cluster twin). Startup recovery reclaims at most 40 pages per start
(`_RECOVERY_REAP_PAGES_BUDGET`) and skips a notebook while it has a catch-up debt
(`derived_catchup_from`), so a large notebook may need several starts to be clean.

After this release a manual 刷新图谱 or `backend/app/scripts/recluster_kg.py` also completes a
notebook. A rebuild clears the notebook's dirty flag only if no knowledge-graph change arrived
while it ran; otherwise the notebook stays dirty and the next rebuild picks the change up. Any
rebuild that actually reclusters also sets `memory_isolation_version = 1` (the skip path of an
unchanged input does not reach that end-write). The isolation pass never takes that skip path: it
clears the queued notebook's stored input version first, so the rebuild reclusters and its
end-state totals (`unified_kg_status`) are the shared graph's; it then sets the marker.

**Done when** this returns 0 (same SQL on both backends), i.e. checkup H9 is 0 on every notebook:

```sql
SELECT count(*) FROM unified_kg_state u JOIN notebooks n ON n.id = u.notebook_id
WHERE u.memory_isolation_version <> 1 AND n.status NOT IN ('copying','deleting','importing');
```

**and** the index status of every notebook reports no pre-isolation artifact (below). Authority
split: the database rebuild queue is this marker; artifacts on disk are judged by their own
manifest field.

**Visualisations and scale indexes.** After the isolation upgrade no index or visualisation built
before it is used any more, in any notebook (with or without Memory, public libraries included),
until it has been rebuilt: an artifact whose manifest lacks the `memory_isolation` field is never
served, the index status reports it stale with 0 nodes and 0 ANN entries, a notebook with at most
`VIZ_SYNC_BUILD_MAX_OBJECTS` objects rebuilds its visualisation on the first read, and a larger one
shows no preview until its scale index build publishes. Knowledge-graph semantic search reads the
index exactly, so until a notebook's index is rebuilt its search returns lexical results only.
Every index built before the upgrade therefore gets one full build; it reads stored vectors and
rows and calls no model (about 100 s at 1M objects).

- With `SCALE_INDEX_AUTO_ENABLED` true, the post-migration pass queues that full build (event
  `memory_isolation_scale_queued`), any tier, with or without Memory, for every non-copyable
  notebook whose knowledge graph is isolated (marker 1) and that has a pre-isolation scale index,
  or has only a pre-isolation standalone visualisation and more than `VIZ_SYNC_BUILD_MAX_OBJECTS`
  objects. A notebook whose rebuild was deferred or failed gets its build after that rebuild
  succeeds; a start re-queues only what is still unstamped.
- Otherwise run the scale index build yourself: when the switch is off, and always for a copyable
  notebook (at most `NOTEBOOK_COPY_MAX_ROWS` rows) that has a hand-built scale index or a
  visualisation over that threshold.

A fold onto an index built before the upgrade is refused and replaced by a full build (event
`scale_fold_refused`, reason `memory_isolation`). When only the notebook's memories changed — the
shared rows the index was built over are the same (objects, relations and their reviews, chunks,
clusters, object and relation vectors) and the knowledge graph was not rebuilt since —
the next fold republishes only the manifest (under a second at 1M objects; the source-partition
companion is republished as after any fold); otherwise it runs a full build (event
`scale_fold_refused`, reason `kg_rebuilt_since_build`, `build_settings_changed` — a graph-build
setting such as the synonym or mention-edge settings differs from the index's — or
`shared_content_changed`). The re-stamp publishes the version and source watermark read before the
shared rows were verified, so a shared source ingested meanwhile leaves the index stale and the next
fold takes it in. A build during
which memories keep reaching the index is discarded after one retry (event
`scale_index_build_discarded`, reason `memory_appeared_during_build`); the live index stays as it
was, and the next KG write re-arms automatic indexing, or you can run the build again by hand. A
fold that finds Memory among what it would publish publishes nothing and runs the full build
instead (event `scale_fold_refused`, reason `memory_reached_fold`). Cost for a notebook without
Memory: the statements it always ran, plus Memory id reads that find no Memory source and an
in-statement exclusion. On PostgreSQL that exclusion costs the same as an unfiltered read. On
SQLite a whole-table read costs 13–30 % more (measured at 300k rows: objects 147 → 195 ms,
relations 149 → 174 ms, viz objects 271 → 293 ms).

**Graph views before a notebook is isolated.** Until a notebook's isolated rebuild has finished
(`memory_isolation_version <> 1`), its graph and neighbour views never serve a stored preview: a
small notebook answers from the live tables; a large one shows no preview in the graph view, and in
a large notebook the neighbour view says the node cannot be located yet — that no preview has been
built, or that the current preview does not hold this node — until the next index build. A
neighbour focus the stored preview does not hold is answered the same way.

## Knowledge graph maintenance: concept-rank refresh

User clicks on “重新合并” or “更新分析” check the concept-rank header and both generation
sequences. When the graph and its other analysis artifacts are fresh but ranks are missing
or stale, the job uses the ledger-backfill path to publish the ranks without repartitioning
the graph. Each notebook's first such update after an upgrade can take several minutes.
The job holds that notebook's maintenance slot throughout; competing “补上关联” or
“删除知识图谱” starts return 409. Automatic maintenance does not request this rank-only
backfill; a rebuild that already recomputes graph analysis publishes ranks with it.
Deployed large notebooks return `not_computed` until their next “更新分析” produces ranking data.

## Merge rule upgrade: concept seed space 2

This version switches concept merge seeds to a new rule (product contract: "Concept merge seeds" in
[Unified KG](./product-and-api.md)): a name first loses the whitespace, hyphens and underscores of its
original text, then other punctuation becomes spaces, so "Q-Former" and "Qformer" are one merged
knowledge object from now on. `CLUSTER_ALGO_VERSION` moves to 4 at the same time, and the pending-merge
review gains a "same name, different spelling" candidate tier.

**Release order.** Release after the version that carries the cluster-map write fix (PR #948): this version makes every deployed library's next "update analysis" a full re-merge, and
without that fix the generation-write stage of a first full merge on PostgreSQL can hit
`POSTGRES_STATEMENT_TIMEOUT_SECONDS`.

**Lazy convergence (nothing is queued).** The upgrade rebuilds no library at startup. Each library is
re-merged in full by its next "update analysis" or rebuild, and then:

- the merge is redone under the new rule: almost every multi-word concept's merged knowledge object id
  changes once, and the same rebuild partitions the topic boards once from scratch under the new
  partition algorithm ([Topic-board partition](#topic-board-partition-warm-starts-and-the-one-time-re-partition):
  both arrive with one migration, v102 / 0083, and land in that one rebuild); concept descriptions are
  reused by signature, only those whose representative name changed are written again;
- stored merge decisions are recomputed into new seed pairs from the current objects' names and land in
  that merge's pending-merge refresh transaction, with the event `kg_merge_decisions_recomputed`:
  `translated` rows recomputed, `suspended` rows left as they are because no current object carries a
  side, `decision_rows_added` decision rows added, `override_keys` keys kept on their old seed
  (`~v1:<old seed>`) because a rejection would otherwise collapse onto one new seed, `unresolved`
  rejections that conflict with a confirmation (the confirmation wins), `v2_rows_moved` decisions
  already stored under the new rule that were re-keyed because a key kept on its old seed in this merge
  moved their objects (a decision follows its objects; when it then joins the two sides of a rejection,
  the confirmation wins and the rejection counts as `unresolved`), `superseded` decision rows removed
  because the pair they name now carries a stronger decision (one seed pair keeps one decision:
  confirmed, then rejected, then deferred; every reader applies the same order to rows already
  stored, whatever their order). Suspended rows stay in the old space and are retried by every later
  full merge;
- until then the KG analysis panel says "merge rules updated, update once", and the "needs
  development" S1 item says "fixed, applied by the next update analysis".

Until a library has been re-merged, new uploads keep joining the old merged knowledge objects under the
old rule (`unified_kg_state.concept_seed_version` stays 1); a placement during which that merge
publishes is placed again under the new rule — and likewise when a later full merge in the same
rule keeps one more old seed apart (a rejection translated late), since that changes the ids too. So one library never mixes the two id forms. A library
created after the upgrade uses the new rule from the start. A deep copy keeps the rule of its source's
published merge; a copy of a source that was waiting for a rebuild carries no merge and places under
the new rule. A library imported with `scripts/merge_dbs.py` keeps the rule of its source's published
merge as well.

**Mixed cross-library period.** Graph retrieval and federated reasoning treat the same canonical id in
the active library and a reference library as one hub. While one of them has switched and the other
has not, cross-library bridges of multi-word concepts are lost until both have been re-merged;
single-word concepts are unaffected. Re-merge reference libraries (public libraries) first, at low
peak: online, open the reference library and click "update analysis"; or, in a stopped-service
maintenance window, run

```bash
PYTHONPATH=backend python -m app.scripts.recluster_kg <notebook_id> --confirm-service-stopped
```

and let active libraries switch on their next "update analysis".

**Libraries without a state row.** A deep copy made before the upgrade and never written to since holds
a merge built under the old rule but no `unified_kg_state` row, which would read as the new rule. The
migration gives each such library (one holding concept clusters) a state row on the old rule (1), every
other column at its default — not dirty, never rebuilt, so it reads exactly as before for "already
built" and freshness — and it converges like every other library on its next "update analysis".
`scripts/merge_dbs.py` likewise gives each imported library that keeps concept clusters a state row
carrying the rule of its source's published merge.

**Progress queries** (both backends):

```sql
-- libraries still on the old rule that hold a merge (a migrated copy's state row has cluster_count 0)
SELECT u.notebook_id FROM unified_kg_state u
WHERE u.concept_seed_version = 1
  AND EXISTS (SELECT 1 FROM concept_clusters c
              WHERE c.notebook_id = u.notebook_id AND c.object_type = 'concept');
-- a library's decisions not recomputed yet (suspended)
SELECT count(*) FROM concept_merge_candidates
WHERE notebook_id = '<id>' AND seed_version = 1 AND status IN ('confirmed','rejected','deferred');
```

**Measured** (nb-b37185f4ae on a local PostgreSQL copy: 9,400 concept objects, 1,880 stored merge
decisions; `POSTGRES_STATEMENT_TIMEOUT_SECONDS` temporarily raised to 900 s to keep the generation write
from timing out):

| | Full rebuild, code before the upgrade | First "update analysis" after it | "Update analysis" again |
| --- | --- | --- | --- |
| Concept seeds → merged knowledge objects | 7,151 → 6,649 | 7,080 → 6,611 | skipped (inputs unchanged) |
| Total time | 86.8 s | 85.3–87.7 s | 0.1 s |
| of which writing concept clusters | 4.5 s | 4.7–5.0 s | — |
| of which the claim stage (with its generation write) | 58.0 s | 55.3–58.0 s | — |
| Peak RSS | 399 MB | 390–398 MB | — |
| Concept descriptions written again | — | 64 (the other 1,128 reused by signature) | 0 |
| Decision recompute | — | 1,875 recomputed, 5 suspended, 7 rows added, 0 kept on the old seed, 0 conflicts | — |

The two columns take the same time: what the first "update analysis" adds (the decision recompute, the
spelling-variant tier) stays under 1 s; the claim stage's generation write is still the bulk.

`KG_MERGE_SQUASH_CANDIDATES_MAX` (default 1000) caps the "same name, different spelling" pairs one
refresh writes; hitting it emits `kg_merge_squash_candidates_capped` and keeps the groups with the most
members.

Deployments with change capture on (`sync capture`): migration v102 / 0083 backfills two columns and
the missing state rows, and each backfill logs one change per row it writes -- on SQLite every existing
state row (its concept seed space set to 1; the PostgreSQL column default fires no capture), on both
backends every state row it inserts for a library holding a merge without one, and on both backends
every existing topic board (`communities.board_key` set to the board's id). The next export re-sends those rows and the
receiving side backfills the same values, so no content changes, but the import is not free: importing a
`unified_kg_state` row always advances that notebook's `kg_mutation_seq` on the target (the import's rule
for every state row, so a cached graph can never match a version it was not built from). Every notebook
whose state row arrives therefore reads as stale there: its KG caches and analysis ledger are rebuilt on
next use and the topic-board freshness gate is open until the next refresh. On SQLite that is every
existing notebook, at upgrade time. It is the same invalidation the upgrade's own first full rebuild per
library causes on the receiving side when its rewritten state row is exported next (that rebuild is due on
every library anyway), so a capture-on deployment gets one additional, earlier round of it per notebook,
not a different kind of effect.

## Promotion provenance in public libraries

A knowledge object promoted into a public library now carries the library's own provenance: one
visible source of type `promotion` (「收录自：<original title>」) per original and one element per
evidence entry (product contract: the promotion paragraphs of
[Memory and Agent MCP](./product-and-api.md#memory-and-agent-mcp)). Approvals
write it from this version on; upgrading to **PostgreSQL 0068 / SQLite v88** rewrites what was
approved before.

**The migration.** One transaction, data only (no schema change), no model call. Per public library
(`notebooks.tier = 'base'`) it takes the objects whose evidence names a source that is not one of the library's own —
through the evidence reverse index where that index is attested complete
(`unified_kg_state.source_index_backfilled = 1` and no unfinished `source_index_backfills` row), plus one scan of the
library's evidence for entries with no source id (the reverse index holds none for them); a library whose index is not
attested has every object's evidence read — and rewrites each such entry:

- an entry whose original is a member's **Memory source is dropped** (fail closed, ruling M1: only data approved before
  the Memory guards can carry one);
- an object created by an approved **Memory promotion** is rewritten as the approval does now: one
  「晋升自个人记忆：<Memory title>」 source per Memory (the sealed migration keeps writing this earlier wording; readers
  show it as 「收录自个人记忆：…」 and nothing is rewritten), and its cards keep only their stored excerpt. A Memory promotion
  that was merged into an existing object cannot be told apart from a generic one there, and takes the generic rule;
- any other entry: the original element's current text if it still exists, else the stored excerpt; an entry with
  neither is dropped.

Every library it touched is marked dirty with its `kg_mutation_seq` bumped (as an approval does), so the derived layers
rebuild from the new evidence. Its summary line goes to the PostgreSQL server log (`RAISE LOG`) or the SQLite
application log (`silicon_notebook.sqlite.maintenance`):
`promotion-provenance migration: libraries=… objects_rewritten=… entries_rewritten=…
entries_dropped=… objects_without_evidence=…` (counts only). `objects_without_evidence` counts objects whose every
entry was dropped; every source ceiling leaves them out of answers from now on, and a curator can delete or re-promote
them.

- Cost: every public library's evidence is read once, because an entry without a source id can sit on any object and
  no index finds it; an attested reverse index (`idx_kos_notebook`, anti-joined on the library's own sources) therefore
  no longer spares that read, and only narrows which objects are expanded to those holding a foreign entry. Measured on
  PostgreSQL (the full-read case): a 1.04M-object library with 2.04M evidence items and 10k foreign entries took about
  7 s in all, the slowest statement 4.3 s. The pool's
  `POSTGRES_STATEMENT_TIMEOUT_SECONDS` / `POSTGRES_LOCK_TIMEOUT_SECONDS` apply; on a timeout the transaction rolls back,
  startup reports "not ready", and a restart with a larger value retries.
- Take a backup before upgrading: the rewrite is not reversible by the application. Reverting the code afterwards
  leaves the data readable (the promotion sources are ordinary visible sources).

**Confirming it ran.** `SELECT count(*) FROM sources WHERE source_type = 'promotion'` shows the promotion sources
created. No public-library entry may still name another notebook's source or no source; on PostgreSQL (it reads all
public-library evidence, so run it off-peak):

```sql
SELECT ko.notebook_id, count(*) AS foreign_entries
FROM notebooks n
JOIN knowledge_objects ko ON ko.notebook_id = n.id
CROSS JOIN LATERAL jsonb_array_elements(
  CASE WHEN jsonb_typeof(ko.evidence) = 'array' THEN ko.evidence ELSE '[]'::jsonb END
) AS ev(item)
WHERE n.tier = 'base' AND jsonb_typeof(ev.item) = 'object'
  AND NOT EXISTS (SELECT 1 FROM sources s
                  WHERE s.id = COALESCE(ev.item ->> 'source_id', '')
                    AND s.notebook_id = ko.notebook_id)
GROUP BY ko.notebook_id;
```

It returns no rows after the upgrade (an entry without a source id counts here too, and the migration rewrites it).

**Running with promotion sources.** A promotion source's detail shows the type 「收录」; the source list shows the badge
「已收录」 while some object still cites it, 「不在图谱中」 once none does. It does not count against the owner's
uploaded-document limit. No pipeline touches it: KG extraction refuses it at its entry (so `scripts/reextract_notebook.py`
and `extract_source` cannot clear its objects, and the re-extraction and `scripts/build_chunks.py` rosters leave it
out), it is not a KG analysis target, not counted as pending, not asked for paper metadata, not chunked, not part of an
indexing-pipeline source snapshot, not given element vectors, image or source-fact backfills, and not reported by the
missing-chunks checkup, not read by the command catalog, and not counted in the library profile's corpus statistics —
it needs no maintenance. Its `parse_status` is the terminal `extracted`, so the source list never shows it as still
processing. Deleting it removes its entries from the evidence of the objects that
cite it and deletes only the objects left without evidence; a native object a promotion was merged into keeps its own
evidence.

## Topic-board partition: warm starts and the one-time re-partition

The topic boards (`communities`; the board list of the KG analysis view) are partitioned by
`backend/app/services/kg_partition.py`: Leiden run per connected component, warm-started from the
published partition, every board carrying a `board_key` that survives rebuilds (design
`docs/superpowers/specs/2026-10-19-kg-analysis-findings-design_zh.md` section 五 S2). The same graph
and the same published partition always give the same boards under the same keys, whatever order
the relations arrive in.

This re-partition ships in the same upgrade as
[Merge rule upgrade: concept seed space 2](#merge-rule-upgrade-concept-seed-space-2): migration v102 / 0083
carries both, and a notebook's first full rebuild after it re-merges the concepts and partitions the
boards cold in one pass (the change-capture note there covers the `board_key` backfill too).

**One-time re-partition.** Migration v102 / 0083 adds `unified_kg_state.community_partition_version`
and `community_partition_mode` (0 / '' on every existing notebook) and backfills each existing
board's `board_key` with its id. The next rebuild of each notebook that actually rebuilds the board
graph (刷新图谱 after the graph changed, the rebuild after a merge, `recluster_kg`) reads version 0
and starts **cold**: its boards are partitioned from scratch once, by the new algorithm. The first
刷新图谱 after this upgrade is such a rebuild for every notebook, graph changed or not: the same
upgrade raises the clustering algorithm version (`CLUSTER_ALGO_VERSION` 4), so that refresh re-merges
instead of skipping, and the board rebuild that closes a re-merge is forced and reads version 0.
Only a refresh that skips the re-merge, which after that first one is any refresh on an unchanged
graph, leaves the partition alone: it backfills the analysis ledger and partitions nothing (so it
also leaves a pending cold-start request below standing). There is no manual step and no extra pass;
the cost is that rebuild's.
A cold start still reads the published boards to carry keys: a new board whose members are
mostly an old board's (mutual best match, Jaccard >= 1/2) keeps that board's key, so the old id
lives on as its key. Carrying compares members, and the first rebuild after this upgrade also
moves the library to concept seed space 2, which renames most multi-word concepts' merged knowledge
objects: a board made mostly of such concepts gets a new key that once, and keeps it afterwards.
Deleting a notebook's knowledge graph, or publishing a new indexing pipeline,
resets both columns, so the rebuild after either starts cold too.

**Afterwards every rebuild warm-starts, `force` included.** The published partition is the start;
a board changes only when the graph gives a real modularity gain. A forced rebuild is not a cold
start: every real re-merge rebuilds with `force`.

**Cold start on request.** `PYTHONPATH=backend python -m app.scripts.recluster_kg <notebook_id>
--cold-partition --confirm-service-stopped` writes the notebook's version back to 0, then rebuilds:
the partition history is dropped, keys are still carried by membership. The request holds until a
rebuild publishes a partition of its own, so an interrupted run leaves the next rebuild cold as
well. On SQLite the script does not require the service to be stopped, so a rebuild may already be
in flight: the script's own rebuild is then held off and does not re-partition, and it says so
("the request is recorded and the next rebuild that re-partitions the board graph starts cold")
instead of claiming a cold partition. The build in flight publishes its boards but does not
overwrite the request: its version write is a compare-and-set against the version it read, so
the 0 stays and `community_partition_version_held` is logged.

**Without igraph** the partition falls back to networkx Louvain, always cold
(`partition_mode=cold_fallback`), and is published with version 0: it is not the current
algorithm's partition, so the next rebuild with igraph starts cold rather than warm-starting from it.

**What to watch.**

- `communities_rebuilt` carries `partition_mode` (`warm` / `cold` / `cold_fallback`),
  `partition_cold_reason` (`no_published_partition`, `partition_version_changed`,
  `previous_partition_unusable`, `non_default_level`, `igraph_unavailable`; null when warm),
  `board_keys_carried` / `_minted` / `_rehashed`, `previous_boards` and `unstable_components`. The
  KG analysis ledger keeps the same statistics in the `community_edges` row's payload under
  `partition`; a ledger-only backfill partitions nothing and writes none.
- `community_partition_unstable`: a component reached the cap of 64 rounds without a fixed point.
  The partition is still published and still deterministic; a recurring one is worth a report.
- `community_partition_previous_unusable`: the published generation was not a partition; `reason`
  is `canonical_in_two_boards` (one canonical in two boards) or `board_without_key` (a board with
  no `board_key`). The rebuild did not fail; it started cold instead.
- `community_partition_version_held` (reason `version_changed_during_build`): a build published
  its boards while the version was changed under it (a `--cold-partition` request); the request
  stands and the next rebuild starts cold.
- Which notebooks have published boards and will be partitioned cold by their next real rebuild
  (same SQL on both backends) -- the one-time re-partition after v102 / 0083, a pending
  `--cold-partition` request, or a networkx fallback (`community_partition_mode = 'cold_fallback'`).
  Boards still in generation 0 (built before the batch-3 generational swap) are included; notebooks
  whose knowledge graph was deleted or whose indexing pipeline was republished have no boards and
  are not. A notebook imported by `merge_dbs` is listed when it keeps concept clusters (the import
  gives it a clean state row, partition version 0); without them it has no state row and is not listed
  either: its next rebuild starts cold because there is no version to match.

```sql
SELECT u.notebook_id, u.community_partition_mode FROM unified_kg_state u
WHERE u.community_partition_version = 0
  AND EXISTS (SELECT 1 FROM communities c WHERE c.notebook_id = u.notebook_id
              AND c.level = 0 AND c.generation = u.community_generation);
```

## Rewriting concept descriptions after a description model or prompt change

**When to use it.** After the model bound to the `kg_concept_description` workload changes, or
after the description prompt (`concept_description_prompt` in `backend/app/services/prompts.py`)
is edited. A concept description is reused by the signature of its input — the concept name plus
the first eight quotes after de-duplication and sorting — and that signature carries neither the
model nor the prompt: later rebuilds (刷新图谱, `recluster_kg`, `batch_ingest --rebuild-only` /
`--fresh`) rewrite only the concepts whose name or quotes changed and reuse every other old text
without calling the model. That is deliberate (user ruling 2026-10-28: the signature and the
automatic reuse stay as they are); a full rewrite is scheduled by the operator with this command.

```bash
# See the bill first: how many concepts would be rewritten and how many model calls that takes
# (calls no model, writes nothing)
scripts/cli.sh kg rewrite-descriptions <notebook_id> --dry-run
scripts/cli.sh kg rewrite-descriptions --all --dry-run

# Rewrite (one notebook, or every notebook)
scripts/cli.sh kg rewrite-descriptions <notebook_id>
scripts/cli.sh kg rewrite-descriptions --all

# In batches: at most 2000 model calls this run (summed over notebooks with --all, the calls
# of a notebook that later fails included); the rest
# continues on the next run
scripts/cli.sh kg rewrite-descriptions --all --limit 2000
```

(Equivalent entry: `PYTHONPATH=backend python -m app.scripts.rewrite_concept_descriptions ...`,
with the serving process's `.env`.)

**What it does.** It covers exactly the concepts the rebuild's description stage describes:
published multi-member canonicals merged across sources (members counted over non-deprecated,
non-Memory concept objects, with at least one quote); single-member concepts get no description
and are left alone. The input is computed by the same function as the rebuild's, so a concept's
signature here equals the one a rebuild computes. Each **distinct** input costs one model call (two
concepts with the same name and quotes share one), in parallel up to the bound physical service's
`max_concurrency`. It writes only the description and signature columns of `concept_clusters`,
through the published generation's normal write path: `cluster_mutation_seq` advances in the same
transaction (the analysis panel's merge-dependent artifacts read as behind until the next analysis
update), `kg_mutation_seq` does not (clustering inputs did not change; 刷新图谱 may still skip);
with change capture on, the row changes enter the sync log as usual. Rebuilds afterwards reuse the
new texts by signature without calling the model, and the rebuild's own description checkpoint
cannot put the old texts back (the command drops it when it publishes).

**Cost.** The dry run's `model_calls` is the number of model calls to pay for — on a large notebook
possibly hundreds of thousands; size duration and spend from the description model's price and
throughput, and use `--limit` to spread it. Staging and resumption are keyed by "description
model label + description prompt fingerprint":

- every 16 results are staged in `kg_rebuild_checkpoint` (stage `concept_desc_rewrite`); after
  an interruption (Ctrl-C, a killed process, a `--limit` cut) the same command **does not call
  the model again** for an input already generated and only publishes it;
- concepts already written under the same model and prompt are not rewritten (the dry run counts
  them as `up_to_date`);
- another model or prompt change starts a new round that rewrites everything. The fingerprint
  takes only the model label (the model service's `model`) and the prompt: changing only the
  service address, concurrency, key or thinking mode is not a model change and triggers nothing;
- descriptions a rebuild generated under the new model are not staged, so the command generates
  them once more (included in the dry run's count);
- a notebook whose last run ended `done` is not read again while nothing in it has changed: the
  run stores a fingerprint with the result -- the notebook's two change counters, its published
  generation and reset epoch, and its published cluster row count -- and a later run or dry run
  under the same model and prompt answers from it at once (`plans` = 0 in its line; one
  primary-key read and one index-only count). Any write that moves a counter voids the record,
  and so does the one known writer that moves none of them -- a reparse with KG extraction
  switched off, which deletes a source's objects together with their cluster rows (the row count
  changes). Another model or prompt never answers from a record written under the previous one.

Once a notebook completes, staged rows of other model/prompt versions and rows no longer matching
any concept are deleted. Deleting the notebook's knowledge graph deletes this command's staged
rows (user ruling 2026-10-28: they were written from that graph) and keeps the rebuild's own
checkpoint rows as before; deleting the notebook deletes all of them; the rebuild's own checkpoint
cleanup (including `--fresh`) leaves the staged rows alone.

**Failures and exit status.** A failed model call (an exception, a non-JSON reply, an empty
description) is logged once — notebook id, the input's number, a prefix of its signature and the
exception class; never the concept name (canonical ids are normalized names, so they are not
logged either), the prompt or the reply — and counted in `failed`; that concept keeps its old
text, the rest are written, and a rerun retries the failed ones. A database failure inside one
notebook (a lock or statement timeout, a deadlock victim, a dropped connection) ends that notebook
with a line `{"notebook_id": ..., "status": "error", "error": "<class name>"}` and the run goes on
with the next notebook. Exit status: `0` done (or a dry run); `1` incomplete (failures, a `--limit`
cut, concepts whose input changed before publishing, a rebuild in flight, or a notebook that ended
in `error`) — rerun; `2` a usage error, an unknown notebook, `KG_CONCEPT_DESC_ENABLED=false` or no
model bound to `kg_concept_description`; `3` the database is not at this build's schema (the
command never migrates); `130` interrupted — every model call that had returned when the
interrupt was handled is staged (also those not yet taken up by the run), then the process exits
at once through `os._exit`, without waiting for the calls still in flight (their results are
lost and generated again on the next run) and without closing the model provider, so the
provider's health observations of those abandoned calls are lost too. A publish interrupted by
Ctrl-C releases its claim first. Each notebook ends with one JSON line of counts (`canonicals` / `up_to_date` /
`to_rewrite` / `model_calls` / `generated` / `failed` / `remaining` / `rewritten` / `moved` /
`plans`) and one `kg_concept_description_rewrite` event; the closing summary line also lists
`incomplete_notebooks` and `errors`.

**No service stop needed.** The command opens the database as a schema guest (never migrates,
never seeds) and neither needs nor accepts `--confirm-service-stopped`:

- planning and generation read published data and write only their own staged rows, holding no
  lock, for as many hours as they take;
- publishing holds the notebook's derived-generation claim once (the same cross-process single
  flight as 刷新图谱 and `recluster_kg`). Each page is one short transaction of at most 2,000
  cluster rows (counted from the plan): it takes the concept cluster write lock, checks that the
  published generation and `kg_reset_epoch` did not move, renews the claim, re-reads the page's
  concept rows (on PostgreSQL `FOR UPDATE ... SKIP LOCKED`, never waiting on a row someone else
  holds), and writes a concept **only when it holds every one of its rows and its input still
  equals the one the text was generated from** — a concept that gained a member (online fusion),
  lost a deleted source, had its members changed by a Knowhow reprojection, or has a row another
  transaction holds right then is skipped and counted in `moved`, and the rerun finishes it;
- a concept with more than 2,000 rows (a hub) is checked without holding any lock and written in
  batches of 2,000 rows, each its own short transaction that writes only while the notebook's
  change counters are exactly the checked ones plus the batches already written. A write to the
  notebook in between stops that hub (`moved`); its rows may then carry the old text and the new
  one until the next run, both descriptions of that concept;
- every page and batch that changes rows advances `cluster_mutation_seq` once, in its own commit
  (the published-generation write rule). A large notebook therefore advances it by about
  rows ÷ 2,000 within a minute or two. A KG cache keyed on it is rebuilt on the first read after
  an advance, so with steady online retrieval against that notebook a large notebook's caches
  (the PPR graph, cluster map and the like) can be rebuilt up to rows ÷ 2,000 times during one
  publish -- run large notebooks off-peak. The analysis panel's merge-dependent artifacts show
  that many generations behind until the next 更新分析;
- if a rebuild is running when it publishes, that notebook reports `busy` and nothing is written
  (the results are staged; a later rerun only publishes, with no model call); if a rebuild
  published a new generation after the plan, it re-plans on the new generation and publishes
  (at most 3 times);
- while it publishes (usually seconds to a minute or two per notebook) an online 刷新图谱 gets the
  same "already running" answer as when it meets another rebuild. If the command is killed with
  `kill -9` (or the machine fails) while publishing, the claim is not released: rebuilds of that
  notebook answer "already running" until the claim's TTL (`KG_DERIVED_BUILD_TTL_SECONDS`,
  4 h by default) expires or the service restarts (startup recovery clears it). Ctrl-C releases
  it normally;
- the command process and the serving process each have their own model scheduler, and their
  concurrency does not add up in one place: run online, the model service carries the service's own
  load plus this command's `max_concurrency`; check the service's headroom first at peak hours, or
  use `--limit` to move the work off-peak.

## Agent token permission tiers

Upgrading to **PostgreSQL 0069 / SQLite v89** rewrites every Agent token's permissions (revoked ones
included) to five tiers (`read` / `ask` / `contribute` / `manage` / `delete`) by "holding a tier's
main permission grants the whole tier" (full rule in
[Memory and Agent MCP](./product-and-api.md#memory-and-agent-mcp)), and adds the nullable
`token_plain` column, NULL for existing rows (older tokens cannot be copied again). One transaction,
no model calls; its cost is proportional to the number of token rows.

**Migration log** (counts only): SQLite writes
`agent-token-tiers migration: tokens=… rewritten=… emptied=…` to the application log
(`silicon_notebook.sqlite.maintenance`); PostgreSQL writes
`agent-token-tiers migration: tokens=… emptied=…` to the server log (`RAISE LOG`). `emptied` is the
number of **non-revoked** tokens left with no tier — they held only secondary permissions (only
`agent_profile:read`, say), and every data tool now reports a missing tier for them.

**Check after the upgrade.** On PostgreSQL:

```sql
SELECT count(*) FROM agent_access_tokens
WHERE scopes_json = '[]'::jsonb AND revoked_at IS NULL;
```

On SQLite use `scopes_json = '[]'` instead. When the count is not 0, the owners of those tokens must
open **Agent access** (`/agents`), choose **修改权限** (edit access) on each and re-grant the tiers it
needs (or revoke it and issue a new one); until then those tokens can do nothing.

## Observability

The backend emits structured logs through a single `EventLogger` (`app/core/event_logging.py`): one JSONL line per event under `.local/logs/` plus a brief console line. Logging is best-effort — it never breaks the request or pipeline it observes — and is a no-op for the LLM channel when no model is configured.

The browser/API debug log viewer (`/dev/logs` and `/api/debug/logs/...`) is opt-in:
set `DEBUG_LOGS_ENABLED=true` for local inspection. Full LLM records can include
prompt/response text from private source material, so the viewer is disabled by
default.

- `requests.jsonl` — every HTTP request (method, path, status, latency, `request_id`). Requests slower than `SLOW_REQUEST_MS` (default 3000ms) are flagged `SLOW`. Responses carry an `X-Request-Id` header to correlate browser and server. A path segment that carries content or a credential is recorded as a placeholder, here and in Uvicorn's access log: the KG analysis finding key in `…/kg-analysis/findings/{rule}/{subject_key}/dismissal`, invite and public share tokens (`{token}`), custom object type names (`{object_type}`), and the merged object's canonical id when a concept detail, neighbours or object context read is addressed by it (`…/concepts/{canonical_id}/detail`, `…/objects/{canonical_id}/neighbors|context`: the id is a type prefix plus a member's normalized name; an object id starting with `ko-` is not content and is kept); the request itself is unchanged (`backend/app/core/log_paths.py`; the browser debug log follows the same rule, see `frontend/features/kg-maintenance/kg-api.ts`).
- `events.jsonl` — async source pipeline: per-stage timings (`parse` / `embed` / `extract`) and every status-machine transition. A "stuck" upload shows exactly which stage is running and for how long; failures record the real exception (and the source's `error_message`). A KG extraction that lost windows also emits one `kg_window_failures` event per source (`failed` / `total` plus `reasons`: a count per stable cause code such as `provider_unavailable` or `malformed_response:invalid_json`, never reply text). The source's own warning ("部分内容未完成分析（N/T 段失败）") deliberately names no cause — the per-window exceptions are swallowed for isolation, so this event is the only place the cause is recorded.
- `default_ceiling_library_skipped` (`notebook_id`, `reason` ∈ `timeout|saturated|queue_deadline|unavailable`): when a question starts, a mounted reference library whose visible-source list cannot be read within 5 s (10 s for all mounted libraries together) takes no part in that question; nothing is searched in it without a ceiling. The same skip is recorded on the run's scope (`current_skipped_mounted_libraries()`, library id and reason code only) for the answer's result notice: the answer names the library (`skipped_libraries`), in the browser and over MCP. Every Ask entry and every report phase now reads that ceiling when it starts — a question in a notebook with no mounted library pays three reads (four with the Memory channel closed), plus one per mounted library — and every drift check inside the run is one single-row fingerprint read. Measured at 49k sources under machine load 7–8: 9–23 ms per read on SQLite and 5–13 ms on PostgreSQL in an MCP or API question (3 checks for a chunk question, 6 with a rerank, 7–10 for a reasoning question); 11–16 ms on SQLite and 6–10 ms on PostgreSQL inside a Deep Report phase (a 6-section report checks 3 times while planning and 31 times while generating). Report sections run concurrently in one process, so a check that has to wait for the Python interpreter lock (GIL) while the other sections compute takes longer — up to ~130 ms on SQLite and ~50 ms on PostgreSQL measured under load 20–36. A run with every source selected, no drift and no other member's Memory binds no source list, so the lexical lane's routing check is skipped; the checks that remain guard the whole-graph, PPR, relation and exact-lookup channels.
- `ask_report_followup` (`notebook_id`, `receipt_status` ∈ `read|skipped`, `reason_code`, `references`, `restored`, `gone`, `over_budget`, `sections_total`, `sections_read`, `summary_truncated`): one per Ask turn that attached a deep report (retrieval-only output included), emitted from the final receipt when the turn is saved -- counts and the reason code only, never the report's title, body or the question. The field is `receipt_status` rather than `status` because the event log reads `status` as a severity. `ask_report_followup_failed` (`notebook_id`, `error_type`, `status="failed"`): reading the report row, the cited items' owners, the participant set or the restore failed, and the turn went on without the report (receipt `read_failed`); exception class name only. Product behaviour: [Follow-up questions on a deep report](./product-and-api.md#follow-up-questions-on-a-deep-report).
- `llm.jsonl` — every LLM call: chat (prompt/response/tokens/latency, truncated to `LLM_LOG_MAX_CHARS`), embeddings (summary only, no raw vectors), and errors that deterministic fallback paths would otherwise make easy to miss.

For schema negotiation, a transport `StructuredModelResponseError` can be recovered
by the shared business JSON boundary. Correlate its safe `support_id` with
`model_json_repair` (`status: "fallback"`, `reason: "schema_mismatch"`) and the
scheduled call outcome before treating it as a lost response. Repeated violations
emit `model_json_schema_capability` (`status: "unsupported"`,
`reason: "schema_not_enforced"`, generated `schema_name`); only that format stays
in ordinary JSON for the current model identity, without another probe. See
[Model JSON recovery](./product-and-api.md#model-json-recovery-and-stream-liveness)
for threshold and lifetime details. These events contain no reply or prompt text.

In the browser, the DevTools console mirrors requests as `[api] METHOD /path -> status Nms (request_id)` — query values are logged as `*` (keys only), and the same content-bearing path segments as above are logged as placeholders (the request's `logPath` in `frontend/app/api-client.ts`); while polling, the UI shows the pending stage / elapsed time and names the source that failed. A source's `error_message` is written by the backend as a Python exception string, so it goes to the console rather than onto the screen.

Error messages are split by audience. What a user sees is always Chinese: the frontend maps the HTTP status code to a readable sentence ("没有权限进行这个操作", "没找到，可能已被删除"), so a raw status line or a backend exception string never reaches the interface. Nothing is shown verbatim unless the backend explicitly said it was written for a user — the API marks those responses with an `X-User-Message` header, and only they are passed through (for example "用户名已被占用", which is more specific than the generic message). Everything else is generalized, including backend text that happens to be in Chinese: a message like "解析失败：不支持的文件类型" may just as easily be a raw exception, and there is no way to tell the two apart by looking at them. 5xx is always generalized regardless, so internal failures cannot leak. Failures that never produce an HTTP response at all — a dropped connection, a stalled backend, an error string carried inside a streaming event, a background job record, a failed report, or a source's parse failure — follow the same rule instead of printing their raw text.

What a developer or an MCP agent sees is unchanged: backend `detail` stays as-is in the API response and in the logs, and the full diagnostic — status, status text, the raw response body, and the `X-Request-Id` that correlates with `requests.jsonl` — is written to the DevTools console on every failed request, alongside the original text of any error the UI replaced with a generic message. So "it says I have no permission" is answered by reading the console's request id, not by guessing which check rejected it.

### Live production incident capture

On an Ubuntu 24.04 deployment started with `npm run start`, SSH to the host and run the
primary command from the repository root **during the hang**:

```bash
ssh <production-host>
cd <silicon-notebook-repository>
python3 scripts/diag.py incident
```

The normal single Uvicorn worker is discovered automatically. If the report says process
discovery was missing, ambiguous, or incomplete, obtain the already-running backend PID
from the service supervisor or host listener metadata and retry without restarting it:

```bash
python3 scripts/diag.py incident --pid <backend-pid>
```

The default result is one copyable UTF-8 text block of at most **32 KiB**. Collection has
one shared deadline of at most 10 seconds; process sampling, two stack captures, loopback
health probes, bounded historical-log reads, and a DB probe whose own budget is at most
one second all consume that same deadline. `SIGUSR1` is registered by the backend as a
non-terminating, all-Python-thread faulthandler dump. It captures stack frames only—never
local-variable values—and a successful capture leaves the backend alive.

The live heartbeat is written atomically every two seconds to
`.local/diagnostics/runtime.json`; a snapshot older than six seconds is treated as stale
and its active-work fields are excluded from high-confidence findings. Stack capture uses
`.local/diagnostics/incident.lock` and appends to
`.local/diagnostics/thread-dumps.log`; the dump file is bounded to 8 MiB after a successful
capture. Read-only DB analysis uses bounded temporary snapshots below
`.local/diagnostics/db-snapshots/`. These diagnostic artifacts are the only files the
collector may create, replace, or truncate. The runtime accepts only an owner-controlled
`0700` diagnostics directory and owner-owned, single-link regular `0600` heartbeat/dump
files; unsafe pre-existing paths or path replacement degrade diagnostics without following
links or truncating the hostile target.

`.local/diagnostics/` is the default of `DIAGNOSTICS_DIR` (a relative value anchors to the
repository root). When a deployment sets it, the backend keeps `runtime.json`,
`incident.lock`, and `thread-dumps.log` there. A configured directory must either not exist
yet (the backend then creates it as `0700`) or already be a real `0700` directory (not a
symlink) owned by the service user; anything else, such as a directory pre-created with
`mkdir -p` at `0755`, makes
the runtime silently skip `runtime.json`, and `incident` then reports the runtime as
unavailable. `incident` picks the directory in this order: an explicit
`--diagnostics-dir <path>`, then the configured `DIAGNOSTICS_DIR` resolved the way the service
does (process environment first, then the env file: `SILICON_NOTEBOOK_ENV_FILE` or `.env`),
then `<--local>/diagnostics`. `--local` never redirects where the backend writes, so while
`DIAGNOSTICS_DIR` is configured it does not move the directory `incident` reads either. DB
snapshot workspaces stay in `diagnostics/db-snapshots/` beside the SQLite file being analyzed
(`<local>/silicon_notebook.db`). The backend test process points `DIAGNOSTICS_DIR` at a
per-process temporary directory, so test runs never write the checkout's copy.

Read the output in this order:

- `Confidence-ranked diagnoses` lists at most three deterministic hypotheses. `high`,
  `medium`, and `low` describe evidence strength, not certainty; a lone weak signal is not
  presented as a root cause.
- `Observations`, `Relevant stacks`, `Database and host signals`, and `Log metadata` show
  the metadata chain behind the ranking. `Safe next commands/actions` recommends what to
  inspect next but never performs remediation.
- `Missing/degraded evidence` is part of the result, not a failure to hide. A stale
  snapshot usually means the command was run after the incident; a missing/ambiguous PID
  calls for the explicit `--pid` retry. DB busy/locked, permission denial, deadline,
  malformed/corrupt logs, an unavailable signal path, or a raced process/file causes that
  evidence source to be excluded while the remaining collectors continue.
- An idle deployment may correctly say that no multi-signal diagnosis reached a useful
  confidence level. Re-run it while the operation is visibly stuck; do not infer a cause
  from an idle capture.

Copyable output never prints raw opaque identifiers: allow-listed notebook/request/job
references are pseudonymized consistently, and other raw IDs are omitted. It also never
prints user-controlled filenames, request bodies, source text, Ask
questions/answers, prompts or model messages, Memory/Knowhow content, SQL text or
parameters, authorization headers, cookies, tokens, secrets, raw command lines, or local
variables. Even sanitized output should be reviewed before it is shared outside the
trusted team.

New notebook API paths must register their exact safe shape in
`backend/app/core/diagnostics_runtime.py`. Unknown deep paths remain
`/api/notebooks/{id}/{redacted}`; do not widen the templates to echo raw identifiers.

The incident path needs no root privileges or third-party Python packages, does not import
`app`, and never restarts or terminates a process. All diagnostic commands are read-only
with respect to application data: they do not execute deletes or other product writes,
checkpoint/vacuum/analyze/reindex SQLite, run migrations, or auto-remediate. `incident`
may only maintain its bounded diagnostics-directory artifacts (default `.local/diagnostics/`)
as described above.

### Seven-command diagnostics reference

`scripts/diag.py` exposes exactly these seven commands:

| Command | Intended use | Runtime boundary |
| --- | --- | --- |
| `python3 scripts/diag.py incident` | Primary live, bounded incident capture; add `--pid <backend-pid>` when automatic discovery cannot select exactly one worker. | Ubuntu/Linux live process evidence; stdlib-only, app-free. |
| `python3 scripts/diag.py slow --since 24 --deep` | Historical slow-path report from logs, DB aggregates, and scale-index manifests; `--deep` adds potentially minutes-long read-only DB checks. Bare `python3 scripts/diag.py` still means `slow`. | Offline, stdlib-only, app-free. |
| `python3 scripts/diag.py latency --last 500` | P50/P95/max by Ask stage from `ask_stage` events. | Offline, stdlib-only, app-free. |
| `python3 scripts/diag.py locks --top 20` | SQLite write-lock contention aggregated by call site from `db_write_lock_slow` / `db_write_lock_stats` events. | Offline, stdlib-only, app-free. |
| `python3 scripts/diag.py open --local .local` | Diagnose notebook-open query and endpoint latency, cache cold cost, and mutation-sequence churn. | Offline, stdlib-only, app-free. |
| `python3 scripts/diag.py db --db .local/silicon_notebook.db` | Bounded source-side-effect-free SQLite/WAL/table/FK-index/query-plan evidence. | Offline, stdlib-only, app-free. |
| `python3 scripts/diag.py base-recall [active_notebook_id] --db .local/silicon_notebook.db` | Diagnose mounted-base availability and the latest report's tier-reference counts using metadata only. | Bounded source-side-effect-free SQLite snapshot; stdlib-only, app-free; no retrieval, query/content echo, repository construction, migration, or source SQLite open. |

`base-recall` uses the same `O_NOATIME`-pinned, non-blocking, identity-validated DB/WAL copy as
`db`, then runs a fixed aggregate projection against the owned snapshot. If that safety boundary
is unavailable, it emits category-only degraded evidence instead of falling back to a live SQLite
connection. Its one UTF-8 report is capped at 32 KiB and contains only counts, fixed status labels,
and per-run pseudonyms—never raw notebook/user/report/object/chunk IDs, titles, questions, content,
filenames, paths, exceptions, credentials, or secrets.

Historical readers cover, deduplicate, and bound all supported layouts for the
`requests`, `events`, and `llm` channels: legacy `<channel>.jsonl`, daily
`<channel>-YYYY-MM-DD.jsonl`, daily gzip `<channel>-YYYY-MM-DD.jsonl.gz`, and one-level
per-user log directories. Malformed rows and byte/window truncation are reported as
degraded metadata. Existing standalone engine scripts remain runnable for established
operator notes and cron jobs; the seven-command dispatcher is the preferred entry point.

`python3 scripts/diag.py locks [--log PATH] [--top N]` aggregates SQLite write-lock
contention by call site. `wait` is how long a writer queued for the lock (what users feel
as a stalled page); `hold` is how long a writer held it (who caused it). Sorted by
`hold_max`, worst first. It prints two tables: threshold-crossing violations
(`db_write_lock_slow`, rate-limited, so only the tail above the threshold) and the periodic
full-distribution snapshot (`db_write_lock_stats`, unfiltered but a point-in-time cumulative
view) — a call site can be busy without ever crossing the threshold, and that only shows up
in the second table. Tune the capture threshold with `DB_WRITE_LOCK_WARN_MS` (default 200).

**Log viewer — `/dev/logs`.** A read-only debug page that visualizes these JSONL channels (LLM channel in v1). The left list is filterable by kind / status / model with full-text search; the detail pane shows exactly what was sent to the LLM (the `system` / `user` messages and the `schema_hint`) alongside the model's response, token usage, and latency. It is served by gated backend endpoints under `/api/debug/logs/...`, which stay disabled until `DEBUG_LOGS_ENABLED=true` is set explicitly (default off, because full LLM records can contain private source material).

## SQLite → PostgreSQL forward shadow

The delivered shadow path continuously copies SQLite into PostgreSQL without changing the
active application backend. It is one-way replication, not application dual-write and not
cutover: keep `DATABASE_URL` on SQLite for the entire procedure. `SHADOW_DATABASE_URL` only
names the PostgreSQL target; setting it alone starts nothing. Changing `DATABASE_URL` does
not copy, migrate, or synchronize existing data.

### Prepare and start

Before starting, restore-test current backups of the SQLite database **and storage tree** and
of the PostgreSQL target, record their evidence IDs, and confirm target free space. Use a
dedicated PostgreSQL 16 database with UTF-8 and `public.pg_trgm`; do not let applications or
other migration runs write to it. Run commands from the repository root with an owner-only
shell and keep their JSON/token output private.

```bash
export DATABASE_URL=sqlite:////srv/silicon-notebook/silicon_notebook.db
export SHADOW_DATABASE_URL=postgresql://shadow_user:secret@pg:5432/silicon_notebook_shadow
export SILICON_NOTEBOOK_STORAGE_DIR=/srv/silicon-notebook/storage
export RUN_ID=shadow-20260725
export WORK_DIR=/srv/silicon-notebook/shadow/$RUN_ID

umask 077
mkdir -p "$WORK_DIR"
chmod 700 "$WORK_DIR"

PYTHONPATH=backend python scripts/shadow_sqlite_to_postgres.py preflight \
  --run-id "$RUN_ID" --work-dir "$WORK_DIR" --json \
  --disk-evidence-id capacity-20260725 --available-target-bytes 500000000000 \
  --backup-evidence-id restore-test-20260725 \
  --confirm-source-backup --confirm-target-restore >"$WORK_DIR/preflight-output.json"

CONFIRMATION_TOKEN="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["confirmation_token"])' \
  "$WORK_DIR/preflight-output.json")"
PYTHONPATH=backend python scripts/shadow_sqlite_to_postgres.py start-forward \
  --run-id "$RUN_ID" --work-dir "$WORK_DIR" \
  --confirmation-token "$CONFIRMATION_TOKEN"

scripts/shadow.sh start "$RUN_ID" "$WORK_DIR"
```

`preflight` is read-only and binds the run to the exact live source and target identities,
schema pair, capacity evidence, and backup/restore confirmations. Re-running it for the same
private work directory revalidates those bindings and issues a fresh confirmation token.
`start-forward` is resumable: it installs run-scoped SQLite capture and logical-key guards,
runs formal PostgreSQL migrations/control setup, creates an atomic SQLite snapshot, copies
the 60-table baseline, publishes H0, and writes a one-hour worker-start token. If a worker
restart happens after that token expires, rerun `preflight` and the idempotent `start-forward`
before starting the supervisor again.

### Monitor and verify

```bash
PYTHONPATH=backend python scripts/shadow_sqlite_to_postgres.py status \
  --run-id "$RUN_ID" --work-dir "$WORK_DIR" --json

# Reissue a fresh confirmation token with preflight before a later verification.
PYTHONPATH=backend python scripts/shadow_sqlite_to_postgres.py verify \
  --run-id "$RUN_ID" --work-dir "$WORK_DIR" --level structural \
  --confirmation-token "$CONFIRMATION_TOKEN" --json
PYTHONPATH=backend python scripts/shadow_sqlite_to_postgres.py verify \
  --run-id "$RUN_ID" --work-dir "$WORK_DIR" --level full \
  --confirmation-token "$CONFIRMATION_TOKEN" --json
```

Healthy operation requires `worker_live=true`, `poison_count=0`, and a checkpoint that
continues to catch `source_high_water`. Before accepting the shadow as ready for a later,
separately reviewed cutover phase, observe zero lag for at least 60 seconds and retain two
consecutive `full/complete` verifier reports at 100% coverage. These results are evidence
only; this release provides no cutover command and does not authorize changing
`DATABASE_URL`.

The worker is single-consumer and foreground-only. `scripts/shadow.sh` provides a local
PID-identity-checked supervisor; production may use systemd or container lifecycle supervision,
but must still run exactly one worker for the run/direction and send SIGTERM for shutdown.
SIGTERM/SIGINT finish the current atomic batch, release the exact database-clock lease when
possible, and otherwise leave only a short expiring lease. Use:

```bash
scripts/shadow.sh status "$RUN_ID" "$WORK_DIR"
scripts/shadow.sh stop "$RUN_ID" "$WORK_DIR"
scripts/shadow.sh restart "$RUN_ID" "$WORK_DIR"
```

A minimal systemd unit runs that same foreground command. Keep the environment file and
work directory owned by `silicon-notebook` at `0600`/`0700`, respectively. Because the
worker-start token expires, use `Restart=no`: after any exit, inspect `status`, rerun
`preflight` plus idempotent `start-forward` to reissue the token, then start the unit again.

```ini
[Unit]
Description=silicon-notebook SQLite to PostgreSQL shadow worker
After=network-online.target

[Service]
Type=simple
User=silicon-notebook
WorkingDirectory=/opt/silicon-notebook
EnvironmentFile=/etc/silicon-notebook/shadow.env
UMask=0077
ExecStart=/opt/silicon-notebook/.venv/bin/python scripts/shadow_sqlite_to_postgres.py worker --run-id shadow-20260725 --direction forward --work-dir /srv/silicon-notebook/shadow/shadow-20260725 --confirmation-token-file /srv/silicon-notebook/shadow/shadow-20260725/worker.confirmation
KillSignal=SIGTERM
TimeoutStopSec=120
Restart=no
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
```

### Failures, retention, and rollback boundary

- Transient connection, serialization, deadlock, lock, and statement-timeout failures retry
  the whole target transaction with bounded backoff; the checkpoint advances only with the
  corresponding business rows.
- A deterministic identity/schema/continuity/conversion/constraint failure creates one
  redacted poison record and stops progress. Do not delete or skip the event. Stop the
  worker, preserve both databases and `$WORK_DIR`, diagnose the source/target drift, and use
  a new reviewed recovery procedure/run rather than mutating control tables by hand.
- A conflict on the `users` table's `lower(username)` expression unique index cannot be
  parked and stops the shadow the same way; it comes from a case-only rename cycle in the
  source (usernames that differ only by letter case trading places). Remove the cycle in the
  source, then restart replication as a new reviewed run.
- Retention runs best-effort in the worker. It deletes only old, FULL-verified prefixes while
  respecting active verifier barriers, replay checkpoints, poison positions, and a minimum
  seven-day/100,000-event tail. Before a first successful FULL verification it retains the
  log. Retention failure is safe (extra rows remain) and does not stop replication.
- Keep SQLite and its storage tree backed up throughout shadowing. PostgreSQL contains
  database rows, not a second copy of uploaded/index files; a future cutover host must have
  the verified storage tree at the configured path.
- Stopping the shadow worker does not affect the active SQLite application. There is no
  PostgreSQL→SQLite replication. Never point application traffic at the shadow or switch
  `DATABASE_URL` as a recovery shortcut; discard/restore the PostgreSQL shadow or start a new
  run only after preserving evidence and reviewing the failure.

During SQLite-active shadowing, keep `scripts/batch_ingest.py` pointed at the active SQLite
source; never run it against the shadow target. After a completed cutover it supports the active
PostgreSQL backend under the stopped-service confirmation and advisory-lock boundary documented
in “Offline batch ingestion” below.

The authority swap and PostgreSQL→SQLite rollback mechanics belong to the separate
[formal cutover and rollback plan](./superpowers/plans/2026-07-22-postgresql-cutover-and-rollback.md);
do not execute that future plan as part of forward shadowing.

## SQLite → PostgreSQL stopped snapshot migration and cutover

This stopped-writer importer is separate from forward shadowing. It uses
`scripts/migrate_sqlite_to_postgres.py`, must target a different PostgreSQL database, and must
never run against a database owned by a shadow run.

There is exactly one active database and no application dual-write. The included importer is
one-way SQLite→PostgreSQL snapshot migration; changing `DATABASE_URL` alone only opens a
different datastore. It does not import MySQL, continuously capture later writes, replay
PostgreSQL→SQLite, or copy source/upload/asset files.

This section is the authority on *why* the migration behaves as it does and what it refuses to
do. For a step-by-step execution checklist — phases, per-step success criteria, the points that
require a human decision, and the failures that are meant to stay failures — follow
[docs/postgres-migration-runbook.md](postgres-migration-runbook.md), which defers to this
section wherever the two disagree. That runbook is written in Chinese, matching the other
runbooks under `docs/`; this section stays the complete English reference, so nothing here is
only available there.

### 1. Prepare an empty target and preview

Create a dedicated UTF-8 PostgreSQL database. Do not point the importer at an existing app
database: any business row fails preflight. Keep the URL out of command arguments:

```bash
export POSTGRES_MIGRATION_URL='postgresql://USER:PASSWORD@HOST:5432/EMPTY_DB'

python scripts/migrate_sqlite_to_postgres.py \
  --source /absolute/path/to/.local/silicon_notebook.db
```

The default is a read-only preflight. It validates the SQLite identity/schema and PostgreSQL
UTF-8/current-schema/emptiness/migration-ledger state, then exits without creating a snapshot
or writing the target. `pg_trgm` must be creatable in `public`.

Size the work directory for **at least twice the source file**, not once — three times if the
rehearsal and the cutover share one directory. The sealed snapshot stays for the whole import;
a source whose schema lags the code is additionally copied into a full upgrade working copy;
and activation unconditionally takes another complete snapshot as the write-freeze anchor,
written in full as a temporary file and only deduplicated against the sealed one afterwards, so
the peak is two copies even when their contents are identical. A rehearsal runs while SQLite is
still online, so by the cutover the source has usually changed and the two sealed snapshots hash
differently, get different filenames, and both remain. A 500 GB source therefore needs 1 TB with
a dedicated cutover directory and 1.5 TB with a shared one; prefer a separate rehearsal
directory and confirm it is archived or removed before the window opens. A 1× allocation fails
at activation after hours of successful copying. Size the
target separately: PostgreSQL data plus indexes normally exceed the SQLite file and the index
rebuild needs additional scratch, so take the measured figure from a rehearsal
(`SELECT pg_size_pretty(pg_database_size(current_database()));`) rather than the SQLite size.

### 2. Rehearse while SQLite remains online

```bash
python scripts/migrate_sqlite_to_postgres.py \
  --source /absolute/path/to/.local/silicon_notebook.db \
  --work-dir /protected/path/postgres-migration \
  --apply
```

The tool uses SQLite's backup API, so committed WAL state is included without copying a live
`.db` file incorrectly. It upgrades only a private snapshot copy, streams bounded COPY in FK
order, preserves historical ordinals, converts legacy JSON vectors to float32 `bytea`, escapes
PostgreSQL-unrepresentable NUL codepoints to the literal text `\\u0000` (a one-way
normalization — PostgreSQL text/JSON cannot store a NUL), verifies every
table with a content checksum, and commits each verified table together with a per-table
checkpoint. A run header keyed to the sealed snapshot hash lets a stopped import resume from the
last completed table instead of restarting the whole copy; finalize (ordinal reseed, index
rebuild, `ANALYZE`) is idempotent. Full single-transaction atomicity is deliberately traded for
restartability — the final activation pass re-verifies every table's checksum before any cutover.
Its credential-free receipt records table counts/checksums, every NUL normalization, and the
tuning used. Empty retired SQLite tables are recorded but not copied; a non-empty retired table
fails closed.

The SQLite-only `shadow_capture_control` and `shadow_change_log` tables are operational state,
not business data: the stopped importer excludes them even when a prior shadow run left rows,
and records that reviewed exclusion in the receipt. This does not relax the empty-only rule for
retired user-data tables.

If an import stops partway (crash, dropped remote connection, machine reboot), re-run the same
command: the copier reuses the checkpoint keyed to the identical stopped source, skips the
already-committed tables, and continues. Avoid re-snapshotting the multi-gigabyte source on each
retry by naming the importer-owned sealed snapshot:

```bash
python scripts/migrate_sqlite_to_postgres.py \
  --source /absolute/path/to/.local/silicon_notebook.db \
  --work-dir /protected/path/postgres-migration \
  --snapshot /protected/path/postgres-migration/sqlite-vNN-HASH.snapshot.db \
  --apply
```

Name, directory, SHA-256 prefix, `quick_check`, schema version, and WAL/SHM absence are all
revalidated; the snapshot hash must match the recorded run; and the snapshot's recorded source
origin must match the selected `--source` — reusing a snapshot sealed from a different database (or
one missing its origin record) fails closed rather than importing the wrong data. Never use
`--snapshot` for the final cutover merely because an older rehearsal succeeded: SQLite commits
after that snapshot are absent.

### 2a. Tuning and prerequisites for a large database

For a large source, throughput and reliability are dominated by a few levers:

- **Run the CLI on (or on the same fast network as) the PostgreSQL host.** Every COPY and the
  read-back verification cross the connection; a remote link moves the whole dataset out and
  back twice.
- **Raise the index-rebuild budget.** Rebuilding indexes on fully loaded large tables is the
  slowest finalize step. Pass `--maintenance-work-mem 2GB` (or larger, within host memory) and
  `--max-parallel-index-workers N`; both are session-scoped and only affect this import.
- **Session bulk-load settings.** The import holds one connection with `synchronous_commit=off`,
  `statement_timeout=0`, and `idle_in_transaction_session_timeout=0` (pass
  `--keep-synchronous-commit` to opt out of the first). Confirm the server imposes no global
  `statement_timeout`/`idle_in_transaction_session_timeout` that would abort a multi-hour copy,
  that TCP keepalives keep a long remote connection alive, and that `pg_wal` has room — a large
  load produces a large volume of WAL before checkpoints recycle it.
- **Measure first.** Rehearse `--apply` against a copy of production data on the target host to
  measure real throughput before committing to a maintenance window. Per-table progress lines
  (`COPY i/N`, `VERIFY i/N`, `INDEX i/N`) show where time is spent, and a resumed run reports
  `SKIP i/N ... (checkpointed)` for tables it reuses.
- **`--batch-rows`** bounds the SQLite fetch / COPY batch (default 1000); raise it for narrow
  tables, lower it if very wide rows pressure memory.
- **`--source-timezone`** sets the timezone in which legacy *naive* SQLite timestamps are
  interpreted before conversion to UTC. It defaults to the importer host's local zone, which is
  correct only when the importer runs on a host in the same timezone as the SQLite deployment.
  If you run the importer on a PostgreSQL host in a different timezone, set the SQLite host's
  IANA zone explicitly (e.g. `--source-timezone Asia/Shanghai`) or every naive instant shifts by
  the offset. The zone used is recorded in the receipt.
- **Run the final activation as the deployment env file's owner** (or as root). Activation writes
  the credential `.env` `0600`; when it runs as a *different* user than the backend service
  account, it restores the original owner so the service can still read the file, and fails
  closed if it lacks the privilege to do so rather than locking the service out after cutover.

### 3. Perform the final SQLite→PostgreSQL cutover

1. Announce the maintenance window. Stop every API, background worker, MCP client writer,
   batch/maintenance process, and scheduler; then stop the backend after in-flight writes end.
2. Create a **new empty final PostgreSQL database**. A rehearsal target contains an older
   snapshot and is intentionally rejected. Take/restore-test the normal SQLite and PostgreSQL
   backups required by your deployment policy.
3. Run preview again against the stopped SQLite source. Then perform the final import and
   atomic local activation in one command (all paths must be absolute):

   ```bash
   python scripts/migrate_sqlite_to_postgres.py \
     --source /absolute/path/to/.local/silicon_notebook.db \
     --work-dir /protected/path/postgres-migration \
     --apply \
     --activate-env /absolute/path/to/.env \
     --source-timezone <IANA zone of the SQLite host> \
     --confirm-service-stopped
   ```

   The activation pass repeats the SQLite snapshot and every PostgreSQL table checksum before
   it atomically replaces `.env`; a mismatch leaves `.env` unchanged. On a large target you may
   add `--fast-activation` to skip only that second full-table PostgreSQL checksum read — the
   import already checksum-verified and checkpointed every table — while the SQLite source
   re-snapshot (the cutover anchor proving no write slipped in) and the schema/manifest checks
   still run. Retain the final sealed
   snapshot, receipt, and restricted `.env.pre-postgres-*.bak` file. Verify that
   `SILICON_NOTEBOOK_STORAGE_DIR` points to the same files on the new deployment host, or copy
   that directory separately and verify it; database migration never copies those files.
   To activate a migration that already completed while the source has remained stopped, use
   `--activation-receipt /absolute/path/migration-*.receipt.json` instead of `--apply`; the same
   full verification still runs. The CLI sets PostgreSQL as the only `DATABASE_URL` and stores
   the prior SQLite URL as inert `SHADOW_DATABASE_URL`; it does not stop or start processes.
4. Restart the backend; deployment remains `--workers 1`. Do not manually edit the selector
   between receipt verification and startup.
5. Before traffic, require `curl -fsS http://127.0.0.1:8000/api/ready` to report
   `"ready": true`; log in as admin and a normal user; compare notebook/source counts with
   the receipt; exercise search and representative Ask/Knowledge/Memory/Knowhow/report reads;
   verify referenced files; then perform one explicitly approved canary write and its
   background-job completion. Only then reopen traffic.

### 4. Switch back safely

- Before PostgreSQL accepts any business write, rollback is safe: stop the backend, restore
  the SQLite `DATABASE_URL`, start one worker, and repeat the readiness/auth/count/read smoke.
- Note where that boundary actually falls. **Starting the backend always writes**, regardless of
  what the data contains: `_initialize()` (`postgres/bundle.py`) re-hashes the configured admin
  password with a fresh salt and unconditionally updates the built-in `user-local` row on every
  start. Two further writes are data-dependent: `recover_interrupted_jobs()` settles leftover
  running `ask_jobs`/`merge_review_jobs`/`extraction_runs`/`kg_build_jobs`, `knowhow_rows` in
  `syncing`/`pending`, and `sources` in `extracting`/`queued`/`parsing` before readiness,
  removes expired `retained_user_activity` rows and expired retained global Ask turns
  (`global_ask_jobs.retained_until`, with any conversation they leave empty), and clears both
  KG scratch tables; and
  `_reproject_legacy_knowhow_tables()` runs *after*
  `mark_ready()`, scheduling background cell-level reprojection that replaces KG objects for any
  knowhow table still carrying the older fixed KOs. A provably write-free rollback therefore has
  to be decided *before* the first PostgreSQL start — there is no "started but untouched" state.
  The bootstrap and recovery writes cost nothing to roll back (a SQLite start does the same),
  but the legacy reprojection is a business-data change. After that, `/auth/login` writes
  `auth_sessions` via `create_session()`, so rolling back past login costs the sessions.
- After the first PostgreSQL business write, editing the URL back loses that write. This
  repository has no reverse importer or dual-write log. Freeze again, externally reconcile
  PostgreSQL→SQLite (including storage effects), verify both sides, and only then reopen
  SQLite. If that process has not been designed and rehearsed, PostgreSQL is the rollback
  boundary.
- Merely toggling the URL during development selects two independent histories. Neither side
  is kept synchronized. Never run SQLite-only maintenance against PostgreSQL, and never run a
  direct batch mutation while live application/background writers still use that database.

The retained user-activity projection is also pruned in the same transaction that creates a
new projection during notebook deletion. Its `expires_at` read gate is authoritative, so a
row stops contributing to admin totals/feed/detail at expiry even on a long-running process
that has not yet reached either physical-prune opportunity. No manual maintenance command is
required.

## Cross-environment notebook sync

`scripts/cli.sh sync export/import/status/capture/prune-log` moves notebook content (materials,
vectors, KG, Knowhow, memory) from one deployment to another, one-way: the source writes, the
target only interacts with what it received. It does not touch user-interaction data
(conversations, answers, feedback, reports, global ask, activity, wishes). See
[the design doc](./incremental-sync-design.md) for scope, identity mapping, the target-side
write fence, and the package format (§7 for the change-log window, §8 for the package layout).

`sync export` produces one of two package modes without the operator choosing explicitly:
**full** (a live table scan, `from_seq=0`) or **incremental** (a `sync_change_log` window since
the last successful export to that `--target`, §7 of the design doc). It runs incremental only
when change capture is on, the last export to that target left a `captured` watermark, and
neither `--full` nor `--notebook` was given; missing any of those three falls back to full.
`--full` forces a full export even when an incremental one would otherwise run; it still
advances the watermark normally. `--notebook` (repeatable) narrows an export to specific
notebooks, always runs it as a full export, and **never advances the watermark** for that
`--target` — even combined with `--full` — its manifest carries `base_package_id=''` and
`from_seq=to_seq=0`, and `sync_export_state` for that target is left untouched. This is not an
oversight: the watermark is a promise that this target has seen *every* non-mirror
notebook up to a point (source-side `status` such as `copying`/`deleting`/`importing` does not
gate this any more than it gates a normal export -- see the design doc's §7 "笔记本范围与镜像");
if a notebook-scoped export advanced it, a change to some *other*
notebook that happened before this export — one that never made it into this package — would
fall permanently outside every later incremental window (`seq > W`), with no package that ever
picks it back up. Only an export that covers the full current notebook set is entitled to
advance the watermark. The importer accepts both full and incremental packages (§8 of the design
doc); an incremental package must be imported **in chain order** — its `base_package_id` must
equal the `package_id` of the `done` package this target has applied that no later `done` package
has moved past (§8's "chain head" — see "Operating a daily export cadence" below for what that
means in practice).

```bash
# Source environment: name it once, enable capture, then run the first (full) export --
# this is the baseline every later incremental export builds on.
export SILICON_NOTEBOOK_SYNC_ENV=prod-shanghai
PYTHONPATH=backend python scripts/sync_notebooks.py capture enable --json
PYTHONPATH=backend python scripts/sync_notebooks.py export \
  --target prod-tokyo --out /srv/silicon-notebook/sync/outgoing --json   # mode=full, captured=true

# Every export after that, same command, is incremental automatically:
PYTHONPATH=backend python scripts/sync_notebooks.py export \
  --target prod-tokyo --out /srv/silicon-notebook/sync/outgoing --json   # mode=incremental

# Force a full export regardless of watermark state (e.g. to reset the baseline):
PYTHONPATH=backend python scripts/sync_notebooks.py export \
  --target prod-tokyo --out /srv/silicon-notebook/sync/outgoing --full --json

# Or scope one export to specific notebooks (always full, never advances the watermark;
# repeatable):
PYTHONPATH=backend python scripts/sync_notebooks.py export \
  --target prod-tokyo --out /srv/silicon-notebook/sync/outgoing \
  --notebook nb-aaa --notebook nb-bbb --json

# Target environment: copy the package directory over, then dry-run before applying.
# (import packages in chain order -- see the cadence note below)
# A real import also rebuilds the scale indexes it invalidated; add
# --rebuild-scale skip to leave that to a hand-run build_scale_index.py.
PYTHONPATH=backend python scripts/sync_notebooks.py import \
  /srv/silicon-notebook/sync/incoming/sync-prod-shanghai-0-42-<id> --dry-run --json
PYTHONPATH=backend python scripts/sync_notebooks.py import \
  /srv/silicon-notebook/sync/incoming/sync-prod-shanghai-0-42-<id> \
  --create-missing-users --verify-files --json

# Either side: check watermarks and applied packages.
PYTHONPATH=backend python scripts/sync_notebooks.py status --json

# Periodically: drop change-log rows no target's captured watermark still needs.
PYTHONPATH=backend python scripts/sync_notebooks.py prune-log --keep-days 30 --json
```

### Operating a daily export cadence

1. `sync capture enable` on the source, once, before the export you want to treat as the new
   baseline. This clears every target's watermark, so the very next export to each target is
   forced full regardless of what ran before.
2. That next export to each target is full, and its report shows `captured=true` — its
   watermark now has a change-log window behind it.
3. Every export after that is incremental automatically, no flag needed, for as long as capture
   stays on and nothing forces a full export (`--full`, `--notebook`, or a watermark that lost
   its `captured` status).
4. Move the package directory to the target environment the same way you already move full
   packages (`scp`/rsync/object storage — whatever transport is in place).
5. **Import packages in chain order, one at a time.** `sync import` accepts an incremental
   package only when its `base_package_id` names a `done` package on the target for that
   `source_env` that no later `done` package has moved past (§8's "chain head" — a
   `--notebook`-scoped export or a `captured=false` full export never advances the source's own
   watermark, so it is never actually named as a base by a real incremental package even though
   nothing about the target-side check requires that on its own). Also, an incremental package is
   refused outright, before the base is even checked, whenever this target has any OTHER package
   from the same `source_env` still `failed` or `running` — an incremental package carries only
   its own window and can never stand in for what an unfinished package was going to apply, so it
   is never allowed to layer on top of one; resolve or `--resume` that package first, or take over
   a dead one (`--take-over`). Importing packages out of order, or skipping one, is rejected at
   preflight before writing anything; the error names both the chain head it found and the
   rejected package's `base_package_id`, and offers one of two ways out: if the named base itself
   is `failed` or still `running` on the target, resolve or `--resume` that package first; if it
   simply hasn't arrived, was discarded, or has already been passed by a later package, re-export a
   full baseline from the source (`sync export --full`) and start the chain over. Nothing about
   running `sync export` daily requires importing every package the moment it lands — packages can
   queue up on the target side — but they must be applied in the order they were produced, and
   every package in between must be imported (or superseded by a fresh full baseline) before a
   later one will be accepted. `sync status` on the target prints the current chain head(s) per
   `source_env` — normally one, occasionally more than one (see the `status` section below) — so
   you can tell which package to import next.
6. An incremental export with nothing to ship still produces a package (every `rows/*.jsonl`,
   `deletes.jsonl`, and `kg_epochs.jsonl` is present but empty) and still advances the
   watermark — the report's `empty` field says so. This keeps the export chain unbroken: every
   package's `base_package_id` names the package it continues from, so skipping a day with no
   changes never breaks the chain for the next one.
7. Importing an incremental package does not swap directories the way a full import does — it
   merges files in place, one changed file at a time, and stages each file's bytes under
   `storage/.sync-staging/<package_id>/<root>/<notebook id>/...` before an atomic `os.replace`
   onto the destination — **not** as a `.sync-tmp` suffix on the destination's own name.
   `.sync-tmp` only ever appears today as a directory-name suffix during a FULL import's swap
   (`<notebook id>.sync-tmp`, in the notebook-id namespace — never on a file inside
   `storage/notebooks/`/`storage/assets/`). You may see `storage/.sync-staging/<package_id>/`
   appear during an incremental import and disappear again once it finishes — that is normal,
   not something to clean up by hand. If it is still there afterward (a killed import), the
   cleanup rule depends on whose it is and whether that import ever finished: your own retry of
   the SAME package clears its own leftover unconditionally; a package this target's `sync_imports`
   already marked `done` gets its leftover removed too (and reported — that import failed to
   clean up after itself, which should not happen but is not itself a problem now); anything
   else — a DIFFERENT, still-unfinished package's staging (a concurrent import of another
   `source_env` is a normal thing to have running) — is left alone unless it has gone untouched
   for over an hour, judged by the mtime of a `.heartbeat` file inside that staging directory
   (created before the first copy and touched at least once a minute while the merge runs) rather than the staging directory's own
   mtime — the directory's mtime only moves when an entry is created or removed directly inside
   it, and the merge's actual writes land one level deeper (under `<root>/<notebook id>/...`), so
   it would otherwise stay stale for the whole run and make an import that is still actively
   writing look abandoned. A staging directory with no `.heartbeat` file (e.g. one left over from
   before this mechanism existed) falls back to the directory's own creation time. The one-hour
   threshold is the same one the EXPORT side uses for its own stale-staging judgment. Reported
   either way. Nothing
   under `storage/notebooks/`/`storage/assets/` is ever treated as staging regardless of what it
   is named — those two trees are 100% user content, and `sync export` never skips a file there
   for looking like a staging artifact (a real upload whose name happens to end in `.sync-tmp` is
   exported like any other file). An interrupted incremental file merge is safe to retry with
   `--resume`: each file's replace is atomic, and the ones already replaced are simply
   overwritten again with the same bytes.
8. If the incremental package's `deleted_notebooks` names a mirrored notebook, what happens to a
   given row-level delete entry for it is decided on **the target's own resolved attribution**,
   never on the entry's own claimed `notebook_id` alone — a primary key is exported verbatim and
   never reissued, so the row this target currently holds under that key can by now belong to a
   completely different, still-in-scope notebook M (re-attributed by something else since the
   source recorded that entry); folding or skipping it purely on the entry's word would leave M's
   row neither replayed nor covered by any delete job. So the entry's own `notebook_id` is only a
   cheap first guess (skipped as "copying" immediately when it names a notebook already known to
   be copying); anything it flags as belonging to a to-be-tombstoned notebook is held back and
   re-decided once the row's real target-side owner is read — only THAT resolved owner decides
   fold vs. replay. With the owner resolved: a notebook this target is actively deep-copying
   (`status='copying'`) is left completely alone — neither its rows nor its `status` are touched,
   counted in both `notebooks_delete_skipped` and `deletes_skipped_for_copying` — because the copy
   is reading those rows right now and deleting out from under it would corrupt it; finish or
   abandon the copy, then delete the notebook (by hand, or let a later incremental package's
   replay catch it once the copy has settled). A notebook this target actually holds (not copying)
   is instead tombstoned — flipped to `status='deleting'` and handed to the same delete-job queue
   `DELETE /api/notebooks/{id}` uses (see "Notebook delete jobs" below) — and its individual
   row-level delete entries are **not** replayed one by one; they are counted in
   `deletes_folded_into_notebook_deletion` instead, because the delete job is about to clear every
   table for that notebook anyway, so replaying thousands of keys first would be work the job
   immediately undoes. **A non-zero `deletes_folded_into_notebook_deletion` with the notebook's rows
   still present right after the import returns is the expected shape, not a bug** — those rows are
   the delete job's to clear, not this import's; the import itself only queues the job, and the
   human-readable summary says so in a reassuring warning naming the notebook(s). **Watch for a
   DIFFERENT warning that starts with `INCONSISTENT:` instead** — folding is decided in one phase
   but the notebook is only actually tombstoned (or not) in a LATER one, so a notebook can be
   folded on the assumption it would be tombstoned and then turn out NOT to have been (e.g. it
   started `copying` in between). When that happens the rows folded for that notebook are queued
   for nothing — not replayed, and not covered by any delete job — and the `INCONSISTENT:` warning
   names exactly which notebook(s) this happened for and says to re-import the package once the
   target has settled, or delete those notebooks by hand. See `sync status`'s "waiting on a delete
   job" count above and the "Notebook delete jobs" section below for what finishes the ordinary
   (non-`INCONSISTENT`) cleanup, and why the application's own delete-job worker needs to be
   running for it to happen.

9. After every import run `sync status` on the target and read three things: whether the chain
   head is unique (which package comes next), the "mirrors waiting for a delete job" count (non-zero
   means the target's application is not running its delete-job consumer), and the `lagging` /
   `no_chain` / `unknown` buckets of the mirror inspection (remedies are in the `status` section
   below; a non-zero `lagging` is a usable alarm condition). `kg_index`/`kg_viz` do not travel with
   the package: `sync import` rebuilds them itself after the import is `done` (`--rebuild-scale auto`,
   the default) using the service's own verdict per notebook. A first full baseline on a large library
   can run for hours; pass `--rebuild-scale skip` to move that to another slot and run the offline
   builder by hand. A rebuild failure only produces a warning and never changes the import's result.

Upgrading to schema v85/0065 resets every target's watermark to `captured=false` (the column is
new; rows written before the upgrade predate it and have no change-log window behind them). The
first export to each target after that upgrade is therefore full no matter what change capture
was doing before the upgrade — this is expected, not a gap to work around; the next export after
that goes back to incremental on its own. **If capture has ever been enabled on this deployment,
read "Change capture" below before running this migration** — the new index it adds can lock out
writes on a large log for longer than the connection pool's own timeouts allow, and the safe
sequence is to disable capture first.

This checkout also moves the package format from v1 to v2 (`manifest.json`'s `format_version`).
`sync import` refuses any package whose `format_version` it does not recognize, so a v1 package
produced by an older (PR-2/PR-3a-era) checkout can no longer be imported once this checkout is
running the target side — re-export it from the source environment instead (a source running this
checkout produces v2 automatically; there is no converter for an existing v1 file). If a v1
package is still in flight — exported but not yet imported — when you upgrade the target, discard
it and re-export from source once the source side is upgraded too.

The import refuses, for the whole run and before any table is applied, a package that would put
passages of a private Memory projection into the target's shared passage index, or in which a
source id has a different type than at the target with one of the two types Memory. Nothing is
written (a `--dry-run` refuses the same way). The error names the number of affected sources and
up to 20 of their ids (sorted; the rest counted as "(and N more)") and says what to do: for
passages, upgrade the source environment to this version (its schema migration removes those
passages), export a FULL package again and import that one — the refused package cannot be
resumed; for a type conflict, the same source id has different types in the two environments,
which no supported path produces; the error says so and asks, in Chinese, to reconcile the two
sides before syncing again.

Use `--full` to deliberately reset a target's baseline without touching the capture gate or the
watermark table directly — for example after a long gap, or simply to hand over a package that
is self-contained and importable without any earlier package in its `base_package_id` chain. A
`--full` export still advances the watermark normally, so the export right after it goes back to
incremental if capture is on.

`scripts/cli.sh sync export|import|status ...` is equivalent and goes through the shared
Python launch environment (root `.env` preloaded); the standalone `scripts/sync_notebooks.py`
form above does not preload it, so export `DATABASE_URL`/`SILICON_NOTEBOOK_STORAGE_DIR`/
`SILICON_NOTEBOOK_SYNC_ENV` explicitly or pass an `--env-file`-aware wrapper of your own.

`export` needs a `source_env`: pass `--source-env` explicitly, or set
`SILICON_NOTEBOOK_SYNC_ENV` once per deployment so routine exports do not repeat it. Missing
both exits 2 with a message naming the variable. `--notebook <id>` (repeatable) narrows an
export to specific notebooks, always runs it as `mode=full`, and never advances this
environment's watermark for that `--target` (see mode selection above); omit it to export
every non-mirror notebook (source-side `status` is not a filter -- only `sync_origin` is), in
whichever mode gets selected, advancing the watermark normally. `--full` without `--notebook`
forces a full export and still advances the watermark.
Both the human-readable summary and `--json` report print `mode`, `from_seq`, `to_seq`,
`base_package_id` (empty for a full export or any `--notebook`-scoped export), `deletes` (row
count), `deleted_notebooks`, `empty`, `captured`, and `run_id` (the export lease id this run
held while it ran -- equal to `package_id`, empty for a `--notebook`-scoped export, which takes
no lease; see the design doc's §7 "在途导出租约").

`import` is idempotent: re-running the same package directory short-circuits with
`already_applied` (exit 0) instead of re-applying rows — and this check runs early, before
anything that needs to look at the target's CURRENT state (the chain check, or an incremental
package's target-side parent-key resolution). The package's own internal integrity is still
verified (classification, checksums, the file fence) on a repeat run, but nothing that depends on
target state gets a second chance to fail: a package that was correctly applied once is not
re-rejected just because the target has legitimately moved on since (e.g. a row it once depended
on has since been cleaned up by a later, newer package, or the notebook itself was deleted) —
`already_applied` on an already-`done` package is unconditional once its own integrity checks out.
`--dry-run` stops after identity mapping and preflight, writes nothing, and reports what would
happen — always run it once before the real import. A package whose `mode`/`from_seq`/`base_package_id` do not form a
recognized shape (unknown `mode`, `mode=full` with `from_seq != 0`, `mode=incremental` with
`from_seq=0` or an empty `base_package_id`, or a non-empty `kg_epochs` in either mode) is rejected
at preflight, before anything is written, naming the offending field. An otherwise well-formed
`mode=incremental` package whose `base_package_id` does not match the target's current chain
head for that `source_env` is likewise rejected at preflight (see "Operating a daily export
cadence" above for the chain-head rule and the two ways out this error offers).
Users are matched by `username`: exactly first, then, for whatever that left, ignoring ASCII
letter case (`A1` in the package lands on the target's `a1`; `Ä`/`ä` stay different, and
whitespace is never trimmed). Every case-folded pair is listed in the report's
`user_mapping.case_folded` and in a warning (`源 X → 目标 Y`). A fold that names more than one
target user, or a target user another package user already matched, refuses the import before
it is claimed (a dry run too), naming the pairs: rename one side first.
`--create-missing-users` creates a credential-less local user for
every source `username` the target has no match for even ignoring case (§4 of the design doc);
without it, references to an unmatched user fall back to each table's own rule (skip the row,
null the column, or fail the whole notebook, depending on the column).
Groups are matched by name only, and **the import never creates a group** (nor touches a target
group's members): every group a newly mirrored notebook's group grant needs must already exist
at the target under exactly one name, and the package must carry only one group by that name.
Otherwise the import is refused before it is claimed (a dry run too), naming the group
(`目标端没有名为「X」的群组` / `目标端有多个名为「X」的群组` / `包内有多个名为「X」的群组`):
create or rename the group at the target and re-run. A grant naming a group the package does
not carry at all is refused the same way. A group named only by grants of notebooks the target
already mirrors is not needed (those grants are never written again) and never blocks an import.
Group rosters never travel (packages carry no `group_members` rows, and `groups` rows carry
only id and name, so a group's owner or creator is not in `users.jsonl`); identity mapping and
`--create-missing-users` only consider users that a row the import will actually write refers to.
**Upgrade both environments together**: this build writes package `format_version` 3, which an
older importer refuses; it still reads format 2 packages. Before upgrading, let any
in-flight import finish: one interrupted by an older build between creating a group and seeding
its members leaves that group without members, for an administrator to fill in or delete — a
resumed import names such groups in a warning.
The Knowhow edit history (`knowhow_milestones`/`knowhow_changes`) travels only when the
**exporting** environment sets `SILICON_NOTEBOOK_SYNC_KNOWHOW_HISTORY=true` (default off; the
package records the choice as `manifest.knowhow_history` and the importer follows it). A package
without it leaves whatever history the target already holds exactly as it is, full snapshots
included. If you turn it on for a target that has been receiving packages without it, run one
`sync export --full` to that target afterwards: until then each incremental import warns that
the history is incomplete (`knowhow_history_complete=false` in the report), because what changed
while it was off never travels in a window.
Memories imported from another environment carry `sync_origin=<source env>` in their provenance,
so the memory panel says the source answer is in that environment instead of looking for it here.
`--verify-files` re-checks every
copied file's sha256 during the import instead of trusting the package's `checksums.json` alone
— slower, use it when the package traveled over an untrusted or lossy transport.
`--resume` must be passed explicitly to continue an import that was interrupted partway (its
`sync_imports` row is still `running`): without it, a second `import` of a package from the
same `source_env` is refused outright, so an operator cannot accidentally interleave two
unrelated packages from the same source. `--resume` only works against a `failed` package that
is still the latest one for its `source_env`; a `failed` package that has since been
`superseded` by a newer export cannot be resumed (see the `status` value domain below) — export
and import a fresh package instead.

**A `failed` incremental package cannot always BE superseded, though, and this is not optional.**
A full package's row-level reconciliation deliberately exempts `memory_items`/its three child
tables and `notebooks` (§5 "coexistence") — those four are only ever cleaned up by an
incremental package's own delete replay and notebook-delete queueing, never by a later full
baseline's sweep. If an incremental package fails BEFORE finishing those two phases and a newer
full baseline is then allowed to mark it `superseded` (clearing its progress), whatever memory
deletes it had not yet replayed and whatever notebook deletions it had not yet queued are gone
for good — no later action ever revisits them, and the target silently keeps content the source
deleted. So a `failed` incremental package can only be superseded once BOTH of its
delete-related phases finished (it failed later — during file merge or finalization, say); if
either is missing, a newer package is refused with an error naming which phase is missing, and
the fix is to `--resume` that specific failed package to completion — `--take-over` does not
bypass this either, since taking over a dead run's row still leaves the same unfinished work to
`--resume`, not a shortcut around it.

`--take-over` explicitly claims a `sync_imports` row that is still `running`, for when the
process that opened it is actually dead (crashed host, killed process) rather than merely slow.
There is no automatic time-based takeover — use it only after confirming the row is dead: run
`sync status` and check that row's heartbeat (`心跳:` in the human summary, `report_json.
heartbeat_at` in `--json`), which import_package refreshes on every table it commits. A `-`
heartbeat means the row was claimed but never got past its first commit. Taking over a row that
is not actually dead risks two processes writing the same package concurrently.

A failed precondition prints the reason and exits 2 without writing anything: schema pair
mismatch, `EMBED_RUNTIME_DIM` mismatch, a checksum failure, or — the actual target-collision
check — **the package carries a notebook id that already exists on the target and that
notebook's `sync_origin` is not this package's `source_env`** (a purely local notebook, or a
mirror of a *different* source environment, is never overwritten by an import; this is an id
match, not a name lookup, so a same-named-but-different-id notebook on the target is not a
conflict). A package is also rejected when its `created_at` is **older** than the most recent
`done` package from the same `source_env`: applying it would move the target backwards behind
content it already has. A package whose `files/notebooks/**`/`files/assets/**` names a notebook
id `manifest.notebooks` does not declare is refused the same way, before a single byte is hashed,
staged, or copied — a well-formed package never produces one, so seeing this error means the
package itself is malformed or was tampered with in transit.

When the target backend is SQLite, `import` requires the application to be stopped first (the
importer writes outside the backend's own request-serialized write path); `status`/`--dry-run`
do not. If the report carries that warning, the human-readable summary prints it verbatim under
its "警告:" (warnings) section — the CLI's own output is Chinese-only regardless of which
language doc you're reading; this is not a separate flag or code path, just whatever
`import_package` put in the report.

`status` lists, read-only: this environment's export watermark per target (`sync_export_state`)
and every package this environment has imported with its outcome (`sync_imports`). It works
against whichever backend `DATABASE_URL` currently selects. `sync_imports.status` is one of
`running`, `done`, `failed`, or `superseded` — `superseded` means this package's import had
failed and was then replaced by a newer, already-applied package from the same `source_env`
(its `sync_import_progress` rows are cleared and it can no longer be `--resume`d); the
human-readable summary appends "（被 `<package_id>` 取代）" ("superseded by `<package_id>`") for
those rows, reading it from `report_json.superseded_by`. For a `running` row the summary instead
appends "，心跳: `<heartbeat_at>`" (or `-` before the first commit) from `report_json.
heartbeat_at` — this is the evidence to check before deciding whether `--take-over` is safe.
`--json` carries `status` and the full `report_json` (including `superseded_by`/`heartbeat_at`
when present) unchanged from the row.

`status` also prints, per `source_env` this environment has ever imported from, the current
**chain head(s)** — the `package_id`, `to_seq`, and `created_at` of every `done` package that no
later `done` package has moved past. "Moved past" is judged **by record order, not by `to_seq`
size** (§8 of the design doc): package B counts as having moved past package A when B is `done`,
from the same `source_env`, was exported (`created_at`) later than A, and B itself is not a
`--notebook`-scoped export. `to_seq` is deliberately NOT compared for this — after a `sync capture
disable` + `enable` reset (which clears the change log and every watermark), the very first full
baseline exported afterward can legitimately read `to_seq=0`, lower than an older package's
`to_seq` from before the reset; judging "moved past" by `to_seq` size would make that older,
higher-`to_seq` package look like it moved past the new baseline even though it is chronologically
older, permanently blocking every window meant to continue from the new baseline. `--json`'s
`chain_heads[source_env]` is always a list, even when there is exactly one entry (the ordinary
case). **It can legitimately hold more than one**: a full baseline and a `--notebook`-scoped
import recorded around it can coexist without either having moved past the other — a scoped
export never counts as having moved past anything, and nothing has moved past IT either as long
as nothing later and unscoped exists. When that happens the human-readable summary prints every
candidate and appends "链头不唯一；源端下一个窗口的 base 会是其中记录更晚且非限定导出的那个"
— among the tied candidates, the one the source will actually continue from next is whichever one
was recorded later and is not itself a scoped export, not a scoped export that happens to be
sitting alongside it. Use whichever entry matches that description as "the" chain head for
deciding what to import next; the ordinary single-entry case needs no such reading. It also
prints how many mirrored
notebooks are **waiting on a delete job** — `status='deleting'` with a non-empty `sync_origin`
but no `notebook_delete_jobs` row has finished yet. An incremental import that propagates a
source-side notebook deletion only flips the notebook to `status='deleting'` and queues a
`notebook_delete_jobs` row (§8's "notebook delete propagation"); the actual cleanup — the same
six-phase job the `DELETE /api/notebooks/{id}` endpoint queues — only runs once the target
application's own delete-job worker picks it up, so a notebook can sit in `deleting` for a while
if the target is not running, or was not running when the import completed. This count is how you
notice that and know to start (or restart) the application rather than assume the import failed.

`status` finally prints a **mirrored-notebook survey** ("镜像笔记本"), grouped by `sync_origin`:
how many mirrors this environment holds from that source, the count in each bucket below, and one
line per notebook in every bucket except "in sync" (capped at 20 lines per bucket, then "另有 N
本"). There is no per-notebook watermark column behind this (§9 of the design doc) — the verdict is
derived from `sync_imports.report_json`, because a window package covers the source's whole sync
scope and a per-notebook stamp would only ever restate the chain head. The one shape that can
leave a single notebook behind is a `--notebook`-scoped package, which already records exactly
which notebooks it carried. For each mirror, `status` finds the `done` package of that
`source_env` that wrote it LAST — ordered by this target's own `started_at`, because a mirrored row
holds whatever was applied to it last, and a package exported in January but imported in June lands
on top of everything imported before June (a row with no `started_at` falls back to `created_at`,
which only picks the candidate and never decides anything) — and reads the verdict off it:

- **in sync** (`in_sync`) — either that package participates in the chain (so the notebook is as
  current as the chain is, including when no later window names it: a window only carries what
  changed inside its range, so silence means it did not change), or it is an older scoped snapshot
  that overwrote nothing.
- **lagging** (`lagging`) — a scoped snapshot was applied on top of a window that had already
  carried changes to this notebook, rolling those rows back. All three of these hold for some
  chain-participating `done` package Q: Q names this notebook, Q was exported AFTER the scoped
  snapshot, and Q was imported BEFORE it. No future window will repair this, because a window only
  carries notebooks that changed inside its own range. Re-export this notebook NOW (`sync export
  --notebook <id>`) — a snapshot taken today cannot be older than the head — or wait for the next
  full package. For a lagging entry, `head_package_id`/`head_created_at` name Q (the window that
  got overwritten) rather than the chain head, so you can see what was lost.
- **ahead** (`ahead`) — a scoped package exported no earlier than the chain head carried it, so it
  cannot be missing anything the chain has applied. The next window replays over it by idempotent
  upsert. Normal, no action.
- **no chain** (`no_chain`) — only scoped imports exist for that `source_env`; no package has ever
  covered its whole scope here. Import a full baseline once (an incremental package would be
  refused anyway — there is no chain for it to continue).
- **ambiguous** (`ambiguous`) — more than one CHAIN-PARTICIPATING head (see the chain-head
  paragraph above); settle which package is the head first, then re-read this section.
- **unknown** (`unknown`) — no `done` package on record can place this notebook: that `source_env`
  has never been imported from here, or only has `failed`/`running` rows, or the row that carried
  it predates this bookkeeping (no `notebooks`/`package_created_at`) or its `report_json` is
  unreadable. Check the "已引入的包" section above for that environment's import state; import a
  full baseline if there is nothing to go on.
- **deleting** (`deleting`) — the mirror is queued for deletion (`status='deleting'`, the count in
  the paragraph above). It gets its OWN bucket and is never classified as lagging, so
  `len(lagging) > 0` works as an alarm condition on its own.

Two points about how this is judged. First, **by record order, never by watermark height**: a
scoped package's `from_seq`/`to_seq` are hard-coded to 0 on export ("a subset package makes no
claim about a sequence range") and copied into `sync_imports` verbatim, so comparing sequence
numbers would report every scoped-covered mirror as lagging by exactly the chain head's own
watermark and could never report anything else. Neither the lines nor the JSON carry a sequence
number for this reason. What is compared instead is the two packages' export times (`created_at`)
AND their import times (`started_at`) — being older is not itself a problem, being older *and*
applied on top of something newer is. Importing a `--notebook` snapshot and then the next window is
the ordinary daily rhythm and is never reported.

Second, the baseline is deliberately narrower than the chain-head list printed above it: only a
head that PARTICIPATES in the chain (not a `--notebook`-scoped package, and not a `done` row from
an environment that has no chain at all) represents "the source's whole scope was covered through
here". So one `sync export --notebook` imported after the latest window shows up as a second chain
head without making every mirror of that `source_env` ambiguous — only the notebook it actually
carried is judged against it.

`--json` carries the same thing under `mirrors[source_env]`: `total` plus one list per bucket,
whose entries are `{notebook_id, name, applied_package_id, applied_created_at, head_package_id,
head_created_at, deleting}` with `null` wherever a field does not apply. The JSON is not capped —
the 20-line limit is a display rule only. An environment with no mirrored notebooks at all prints
one line saying so and serializes `mirrors` as `{}`.

Every subcommand exits 2 on any failure (one line on stderr, no traceback) and 0 on success,
including `already_applied`. `--json` prints the underlying export/import report or status
snapshot as one JSON object instead of the human-readable summary; script it for anything that
inspects `skipped_rows`, `warnings`, or `missing_files` beyond the printed summary's totals.

`kg_index`/`kg_viz`/`kg_index_partitions` are derived artifacts and do not travel with a
package (§6 of the design doc), so a real (non-`--dry-run`) import leaves the target's published
scale artifacts describing the rows it had *before*. `sync import` therefore rebuilds them itself,
synchronously, once the import is `done` — `--rebuild-scale auto` is the default; pass
`--rebuild-scale skip` to suppress it and run
[Offline / off-host scale builds](./operations.md#offline--off-host-scale-builds-scriptsbuild_scale_indexpy)
by hand afterwards instead.

The candidates are the notebooks the package applied, minus the ones the same run already excused:
`notebooks_deleted` (building an index for one would race its delete job) and
`notebooks_delete_skipped` (a deep copy was in flight at the target, so the notebook is not live
and the builder would refuse it anyway). Before anything is composed, the same migration-ledger
check `build_scale_index.py` runs is applied: if the checkout doing the import is a migration away
from the live database, nothing is built, because an index built by the wrong revision is quietly
wrong and would be published over a healthy one.

Each candidate is then judged by exactly one question, and it is **the service's own**, not a
second set of thresholds defined in the sync tooling: `scale-index/status`'s `eligible` — does
this notebook want a scale index at all? (Base tier, an artifact already on disk, mounted by
another notebook, over the chunk-suggest threshold, or simply too big to be copied whole. That
last clause is why a small library needs no separate rule; it is reported as
`skipped:not_eligible`.)

Every eligible notebook is then rebuilt **in full**. The `state` gate and the fold/full `auto`
resolution the online path uses are deliberately not applied here, because both assume the only
thing that happened since the last build is content being *appended*: the delta is computed as
"source ids not in the published manifest", so a fold is correct exactly while the existing
artifact is still a subset of the notebook's content. A sync package breaks that assumption — it
replaces rows that are already indexed (a source's chunks and knowledge upserted in place, or a
source deleted outright). After such an import the delta can be empty while the artifact is wrong:
`state` reads `indexed` and a fold returns the old manifest untouched, so either gate would leave
a stale index published. A full rebuild is the only mode whose correctness does not depend on that
assumption. The cost is real — a large mirror rebuilt on every import — and it is the operator's
to schedule: `--rebuild-scale skip` hands it back, to be run off-peak with `build_scale_index.py`.
Builds run one notebook at a time under the ordinary cross-process per-notebook claim.

Two outcomes are refusals rather than problems. A notebook whose build claim is held elsewhere is
reported as `skipped:busy` (the in-process `building`/`queued` states cannot detect this: they are
empty in a fresh CLI process, and the cross-process claim is the real answer). **That one always
carries a warning naming the notebook and the `build_scale_index.py build --notebook <id> --full`
command to run once the holder finishes** — do not assume the holder does the work this pass owed
the notebook. The same claim is taken by `build_scale_index.py export` (which only copies the
artifacts out) and by an online delta fold (which appends and does not replace already-indexed
content); either of those overlapping an import would silently drop the full rebuild, and
re-importing the package does not bring it back, because the second import is `already_applied`
and rebuilds nothing. A notebook the builder refuses outright — not live for the write-admission
check, or an unavailable indexing pipeline — is reported as `skipped:refused_by_builder` and
carries no warning: nobody can build it in that state, and running the same command by hand would
be refused too.

Every outcome is a receipt, never an exit code: the import is already committed and closed when
this starts, so **a rebuild failure cannot change the import's result** — `sync import` still exits
0, `sync_imports` still says `done`, and the failed notebook gets a warning naming the
`build_scale_index.py` command to retry by hand. Ctrl-C is absorbed the same way: the remaining
notebooks are reported as `skipped:interrupted` and the import is still reported as done, so do
not re-run the package. The human summary is printed **before** the rebuild starts (it can run for
hours), and the scale section follows it: `scale 索引: 重建 N、跳过 N、失败 N`, then one
line per skipped or failed notebook (capped at 20, as in the mirror survey, with "另有 N 本未列出"),
then the rebuild's own warnings under `scale 重建警告:`. `--json` carries `scale_rebuild` (notebook
id → `built`/`skipped:<why>`/`failed:<ExceptionClass>`; the failure form deliberately
carries only the exception class, because a build failure's text can quote a storage path),
`scale_rebuild_mode` (the `--rebuild-scale` value used, so an empty map is never ambiguous) and
`scale_rebuild_note`. Those three are added by the CLI and are **not** part of
`sync_imports.report_json`: the row was closed before the rebuild began, and "done means done".

Nothing is rebuilt after a `--dry-run` (nothing was written), after an `already_applied` re-import
(the first pass did it), or on SQLite — a single-process deployment has no cross-process build
claim, so the offline builder is not available there at all; it is reported as
`skipped:sqlite_backend` with a note, and the index is built in-process the next time the service
handles that notebook.

### `sync prune-log`

```bash
PYTHONPATH=backend python scripts/sync_notebooks.py prune-log --keep-days 30 --dry-run --json
PYTHONPATH=backend python scripts/sync_notebooks.py prune-log --keep-days 30 --json
```

`sync_change_log` only grows from writes; nothing deletes from it automatically, including the
compaction an incremental export does — that folding happens per export, in memory, to shrink
the *package*, and does not remove the underlying log rows (another target with an older
watermark may still need them). `prune-log` deletes log rows that no future export — including
one already running — could possibly still need. A row qualifies for deletion only when **all**
of the following hold: its `seq` is at or below the minimum of (a) `exported_through_seq` across
every `sync_export_state` row with `captured` true and (b) `floor_seq` across every LIVE
`sync_export_runs` lease (an in-flight export that has not published its watermark yet -- see the
design doc's §7 "在途导出租约"); on PostgreSQL, its `txid` is below the minimum of (a)
`pg_snapshot_xmin` of every `captured` row's `exported_snapshot` and (b) `floor_xmin` across every
live lease (taken in the SAME transaction that claimed the lease, which runs strictly before the
export's own read snapshot -- see the design doc for why that ordering makes `floor_xmin` a valid
lower bound on the compensation window the NEXT export will read, something `floor_seq` alone
cannot protect); and its `changed_at` is older than `--keep-days` (default 30 — a row young enough
by `changed_at` is kept even if the other conditions would otherwise allow deleting it). Both
`sync_export_state` minimums are taken **only over targets with a `captured` watermark**: a target
that has never exported, or whose last export fell back to full with capture off, simply does not
vote on the bound — it does not drag the bound down to zero and block pruning for everyone else. A
DEAD lease (heartbeat older than an hour, or unreadable) does not vote either — it is excluded from
the bound, the same abstention the watermark side already has. A real (non-`--dry-run`) run does
not stop at excluding it: it DELETES the row, inside the same locked transaction that computed the
bounds (SQLite `begin_immediate`; PostgreSQL `SELECT ... FROM sync_export_runs FOR UPDATE` over
every lease row, live and dead, before reading anything), matched by the exact `(target_env,
run_id)` it just classified as dead — never by re-checking `heartbeat_at` a second time, because the
DELETE must act on the SAME judgment the bound computation made under the same lock, not a fresh one
a moving clock could disagree with. This makes expiry irreversible: a stalled export that resumes
after being away for over an hour finds its lease gone and refuses to publish (`export lease ... was
taken over`, the same ownership check described above) — if you see that error, the fix is simply to
re-run `sync export`, not to wait for the stalled one. The human summary prints "已删除死租约"
(deleted) for a real run and a "会被删除" (would be deleted) variant under `--dry-run`, which
classifies and reports dead leases (`dead_leases`, now including `run_id`) exactly the same way but
never deletes — it runs read-only (`source.read()`), takes no lock, and writes nothing. The command
refuses outright, naming the problem, only when **no target at all** has a `captured` watermark — a
live lease alone does not lift that refusal, because it bounds a watermark not yet published rather
than standing in for one already published. A LIVE PostgreSQL lease with `floor_xmin` NULL (should
never happen — the claiming transaction always reads one) is a separate refusal: rather than guess a
number, `prune-log` names that target and refuses outright for as long as the lease stays live.
`--dry-run` reports the row count that would be deleted without deleting anything. A real
(non-`--dry-run`) delete of `sync_change_log` rows runs in batches of 5000, each its own transaction
(separate from, and after, the bounds-and-lease-eviction transaction — change-log rows are never
claimed by a lease, so they need no lock against one), so pruning a log that has gone unpruned for a
long time does not hold one long-running transaction or a single unbounded `DELETE`; the report's
`batches` field says how many ran.

### Change capture (`sync capture`)

Every deployment ships with AFTER INSERT/UPDATE/DELETE triggers on all 48 synced tables
(§7 of the design doc; 144 triggers on SQLite -- one per operation per table, since SQLite has no
combined "AFTER INSERT OR UPDATE OR DELETE" -- and 48 on PostgreSQL, one per table; 46 of the
tables got theirs with v84/0064, `kg_analysis_findings` with v97/0077, and
`kg_concept_ranks` with v109/0090), but they are
gated OFF by default: a fresh migration does not seed the `sync_capture_control` row, so nothing
is logged until an operator runs `sync capture enable`. With the gate on, `sync export` reads
that log to produce incremental packages automatically (see "Cross-environment notebook sync"
above); with it off, every export is a full snapshot and the log does not grow.

```bash
PYTHONPATH=backend python scripts/sync_notebooks.py capture enable --json
PYTHONPATH=backend python scripts/sync_notebooks.py capture status --json
PYTHONPATH=backend python scripts/sync_notebooks.py capture disable --json
```

**When to enable**: before the export you want to treat as the new full baseline every later
incremental package builds on. `enable` clears every row in `sync_export_state` — a package
produced before capture was on is a snapshot the change log has no record of, so it can never be
extended into an incremental package — meaning the *next* export to every target is forced back
to full, re-establishing a log-backed baseline. Enabling when it is already on is a no-op (it
does not move `enabled_at` and does not re-clear watermarks), so re-running it after an
ambiguous exit code is safe.

**Running `sync capture enable`/`disable` while a `sync export` is in flight is self-correcting,
not merely something to avoid.** The transaction that writes the watermark (`_advance_watermark`)
takes a WRITE LOCK before it re-reads the capture gate: `BEGIN IMMEDIATE` on SQLite (serializes
across processes, and `sync capture enable`/`disable` take the same lock -- there is no third
interleaving), `SELECT ... FOR UPDATE` on the `sync_capture_control` row on PostgreSQL. Nothing can
slip a `disable`+`enable` pair into the gap between "re-read the gate" and "write the watermark and
commit" -- that gap does not exist as an unlocked window. The export reads the gate as a generation
pair (`enabled`, `enabled_at`) at the start of its read snapshot, and the watermark transaction
compares that reading against what it re-reads under the lock:
- Gate closed when the export's snapshot began, `enable` runs moments later: `captured_through_seq`
  is read from a snapshot that predates the log being trustworthy, so `captured` is false for that
  one export regardless of what the gate does afterward (correct -- the log genuinely does not
  cover this run) -- and it forces that target's *next* export back to full too, which can look
  like "nothing happened" if you were watching `enable` run moments earlier even though the run
  did what it should.
- Gate open when the export's snapshot began, and a `disable`+`enable` pair completes before the
  watermark is written: the re-read generation no longer matches (the second `enable`'s
  `enabled_at` is new), so this export's `captured` is downgraded to 0 -- even though the boolean
  `enabled` looks unchanged -- and the report carries a warning naming both generations it saw.
  `exported_through_seq`/`exported_snapshot` are still recorded faithfully; only the "the log
  covers this" promise is withdrawn. That target's next export is full.

Neither case leaves a `captured=true` watermark the log can no longer back -- there is no window
where this interleaving silently corrupts the incremental chain. Quiescing exports around a
`capture enable`/`disable` call is still good operational hygiene (it avoids the surprise of an
unexpected `captured=false` watermark and the extra full export it costs), but it is not required
for correctness the way it used to be.

Two more guarantees round out the same publish path (design doc §7 "在途导出租约"/"导出水位"):

- **Mutual exclusion between two exports of the same target.** An unscoped export claims a lease
  (`sync_export_runs`) before it opens its read snapshot. A second unscoped export to the same
  target while the first is still running is refused outright, naming the holder's `run_id`,
  `started_at`, and `heartbeat_at`; a lease whose heartbeat has gone unrefreshed for over an hour
  is treated as dead and replaced (with a warning), not blocked on forever. If the export the lease
  was taken from is not actually dead -- just stalled past the hour and still running -- it does not
  get to publish once it resumes: the transaction that writes the watermark locks and re-checks that
  `sync_export_runs.run_id` is still its own (`FOR UPDATE` on PostgreSQL, under the same
  `BEGIN IMMEDIATE` on SQLite) before writing anything. A lease that has since been taken over, or
  already deleted by the successor after it published, means this run refuses to publish, deletes
  the package it just finished writing, and reports `export lease ... was taken over`. **A stalled
  export that resumes after being taken over will never publish — see it fail this way and just
  re-run `sync export`**, rather than waiting for it to succeed on its own. (Why a `seq` match alone
  is not enough: the resumed run's `seq` can equal the successor's published watermark, but its own
  read snapshot is older, so it is missing transactions that were in flight at its snapshot, that the
  successor's later snapshot saw commit and folded in — and that `prune-log` may have already
  deleted on the strength of the successor's watermark. Letting the stalled run publish over that
  watermark would erase those transactions from the chain with no seq-based check able to notice.)
- **The publish itself is a conditional write, checked against its predecessor**, not a
  last-writer-wins upsert: an incremental export's watermark write requires the row's
  `package_id` to still be the `base_package_id` this package was built against; a full export's
  requires the stored `exported_through_seq` not to already be ahead of this one's. Either check
  failing means another export published first -- this run's watermark write is refused, and the
  package it just finished writing to disk is deleted rather than left dangling with nothing
  pointing at it.

`sync prune-log`'s seq AND txid bounds also respect an in-flight export's lease (`floor_seq` and,
on PostgreSQL, `floor_xmin`) the same way they respect a `captured` watermark -- see
"`sync prune-log`" below.

**What disabling costs**: `disable` clears both `sync_export_state` and `sync_change_log`. The
log stops growing the moment it commits, so the next export after a disable is a full snapshot
again, exactly like the very first export ever taken — there is no way to "pause and resume"
capture without losing the log's continuity. Disabling when it is already off is a no-op.

**Cost while the gate is on**: not free, but small under normal write volume — see §7's
measurement table (roughly 1.2×–3.9× on a 20k-row bulk insert, backend-dependent; SQLite's
relative overhead is larger because its unpatched baseline is already very fast). Expect it to
matter for bulk imports/backfills that write tens of thousands of rows in one transaction, not
for interactive use.

**Log growth**: exporting compacts a *window* down to one entry per changed key inside the
package it produces, but it does not shrink `sync_change_log` itself — another target with an
older watermark may still need the rows a newer target's export just folded away. Run
`sync prune-log` (above) periodically once every target you care about has a `captured`
watermark past the rows you want gone. Leaving capture on indefinitely without ever pruning
still means unbounded growth; there is no automatic retention.

Upgrading a large deployment to v84/0064 also has its own operational note — see [the design
doc's §7 "升级窗口"](./incremental-sync-design.md#7-源端变更捕获) for the lock-window estimate on
`knowledge_object_sources`/`community_members`'s new primary keys before running the migration.

**Upgrading to v85/0065 has its own lock concern if capture has ever been on.** The migration's
`CREATE INDEX idx_sync_change_log_txid ON sync_change_log (txid, seq) WHERE txid IS NOT NULL`
is a plain (non `CONCURRENTLY`) index build, which holds a SHARE lock on `sync_change_log`
until it finishes;
while the gate is open, every business write to any of the synced tables also writes a row to
that same table via its trigger, so those writes queue behind the index build for its entire
duration. Startup migrations run over the application's own connection pool, whose defaults
(`POSTGRES_STATEMENT_TIMEOUT_SECONDS=30`, `POSTGRES_LOCK_TIMEOUT_SECONDS=5`) were sized for
request-path queries, not index builds — on a `sync_change_log` table large enough for the build
to run past either bound, the migration gets cut off, the service fails to start, and it fails
the same way on every subsequent restart until the underlying cause is addressed. **Operational
steps**: before upgrading, run `sync capture disable` (this also clears `sync_change_log`, so
the index build on an empty table completes instantly) → run the v85/0065 migration → run
`sync capture enable` → the next export to every target is full and re-establishes the baseline
(§7 "导出水位"/"模式判定" of the design doc). Only a deployment that has never enabled capture,
or whose log is still small, can upgrade directly without this dance.

## Single-file notebook export

`scripts/cli.sh notebook export` writes one notebook to one `.snbk` file (a zip archive,
format `silicon-notebook.notebook-archive` v1, defined in `app.domain.notebook_archive`);
`scripts/cli.sh notebook inspect` verifies such a file;
[`scripts/cli.sh notebook import`](#single-file-notebook-import) imports it into this or another
deployment. Owners can do the same from the browser within `NOTEBOOK_TRANSFER_WEB_MAX_MB`
([web jobs](#web-notebook-export-and-import-jobs)); the CLI has no such limit and writes the same
format.

How it differs from [cross-environment sync](#cross-environment-notebook-sync): sync moves a
directory package between two environments that stay linked (source ids kept, usernames
mapped, the target becomes a read-only mirror, Memory travels). An archive is one file per
notebook carrying exactly what "copy notebook" copies: materials and their original files,
attachments, elements, chunks, vectors, the knowledge graph and Knowhow tables. It never
carries Memory or anything derived from one (Memory evidence inside kept rows is stripped),
interaction data (conversations, answers, reports, feedback), members, grants, the share
link or mounted reference libraries; an import creates an independent new notebook with new
ids, owned by the importer.

```bash
bash scripts/cli.sh notebook export --notebook nb-xxx --out ./nb-xxx.snbk
bash scripts/cli.sh notebook export --notebook nb-a --notebook nb-b --out-dir ./exports --json
bash scripts/cli.sh notebook export --notebook nb-xxx --out-dir ./exports --no-vectors
bash scripts/cli.sh notebook inspect ./exports/nb-a.snbk [--json]
```

- **Read-only, schema guest.** The export opens the database through the shared guest seam
  (it never migrates or seeds, and refuses a database not at this build's schema with exit
  status 3), so it may run beside the serving process. It is not bounded by the copy limits
  (`NOTEBOOK_COPY_MAX_ROWS`, `NOTEBOOK_COPY_MAX_SNAPSHOT_ROWS`): rows are streamed table by
  table, a page at a time.
- **One read transaction per notebook.** PostgreSQL reads every table inside one REPEATABLE
  READ, READ ONLY transaction through server-side cursors; for a large notebook that
  transaction stays open for the whole export and holds back vacuum's horizon. SQLite holds
  one WAL read snapshot, which keeps the WAL from being checkpointed past it. Prefer a quiet
  period for very large notebooks.
- **Files.** The notebook's `storage/notebooks/<id>/` and `storage/assets/<id>/` trees are read
  after the row transaction, like the deep copy reads them: regular files only. Each file is
  opened without following a symbolic link and checked on that same descriptor, so links,
  FIFOs and devices (including one swapped in after the directory listing) and a tree root
  that is itself a link are skipped and counted; a file deleted while the export runs is
  counted as missing and the export continues. A file or directory that exists but cannot be
  read (permissions, I/O error) fails the export instead of being left out. A file larger than 1 MiB that would compress
  beyond the reader's ratio limit is stored uncompressed.
- **Normalised on the way out.** The notebook row loses its share link; `sources.file_path`
  becomes the path relative to the notebook's file tree; soft pointers that leave the
  exported closure are cleared (`knowledge_objects.source_id`/`source_candidate_id`,
  `knowledge_source_facts.global_object_id`, `knowledge_source_fact_backfills.after_object_id`,
  `knowledge_relations.source_id`, `knowhow_tables.hidden_source_id`); an attachment of a
  source that no longer exists is dropped with its file; a cluster row whose member object is
  not exported is dropped. The report lists each count. Mount edges are not carried; the
  manifest records how many there were.
- **`--no-vectors`** leaves the four vector tables empty (`vectors_included=false`); question
  vectors (`chunk_questions.vector`, NOT NULL) still travel. The manifest records, per
  embedding workload, the bound model's protocol and name, `EMBED_DIM` and `float32-le`, or
  `null` for an unbound workload, so an importer can decide whether the vectors are usable.
- **Atomic output.** The archive is written to a uniquely named `<out>.<random>.part`, fsynced,
  and published with a hard link that fails if `<out>` exists (on a filesystem without hard
  links, `<out>` is claimed with `O_EXCL` first and removed again if the rename fails); the
  directory is fsynced after publication, `manifest.json` is the archive's last entry, and a
  failure removes the part file. An existing output is never overwritten, and two exports to
  the same path cannot corrupt each other: the second to finish fails.
- **Leftover part files.** An export killed outright (SIGKILL, OOM) cannot remove its
  `<out>.<random>.part`. The next export to the same path lists such files older than an hour
  as a warning (and in the `--json` report as `stale_part_files`) but never deletes them,
  since one could belong to an export still running; delete them by hand once no export to
  that path is running.
- **Several notebooks** export in order and stop at the first failure; archives already written
  stay, and `--json` prints `{"exported": [...], "failed": [...]}` either way.
- **`inspect`** opens nothing but the file. It checks the zip directory against the reader
  limits (entry count, total uncompressed size, per-entry compression ratio, JSONL line
  length -- named constants in `app.domain.notebook_archive`), the entry-name whitelist (no
  absolute paths, `..`, backslashes, duplicates, encrypted or non-regular entries), the
  manifest's fields and format version (a newer version is refused), and every table's and
  file's size, sha256 and row count.

Exit status: 0 success; 1 the archive is invalid or the export failed; 2 a usage error, an
unknown notebook or an existing output; 3 the database is not at this build's schema.

## Single-file notebook import

`scripts/cli.sh notebook import` turns a `.snbk` archive into a **new, independent notebook**
of this deployment: fresh ids, owned by `--owner`, editable like any notebook of theirs, with no
link back to the exported one. The same file can be imported any number of times; every import
is another notebook. How it differs from [cross-environment sync](#cross-environment-notebook-sync):
sync keeps source ids, maps usernames and makes the target a read-only mirror
(`notebooks.sync_origin`) that the next package refreshes; an import never sets `sync_origin`,
never reuses an id and is never refreshed. Memory, members, grants, the share link and mount
edges are not in the file and the file can name none of them (the mount edges the export left
out are only counted).

```bash
bash scripts/cli.sh notebook import ./nb-a.snbk --owner alice --dry-run           # preflight + rehearsal, writes nothing
bash scripts/cli.sh notebook import ./nb-a.snbk --owner alice --confirm-service-stopped --json
bash scripts/cli.sh notebook import ./a.snbk ./b.snbk --owner alice --confirm-service-stopped
bash scripts/cli.sh notebook import ./nb-a.snbk --owner alice --name "Imported copy" \
  --reembed skip --rebuild-scale skip --confirm-service-stopped
```

- **Writes through the maintenance repository.** Schema guest (no migration, no seed; exit 3
  when the database is not at this build's schema) under the database-wide operator lock. On
  PostgreSQL it requires `--confirm-service-stopped`, the same rule as the batch import tool:
  stop the API and every background writer first. `--dry-run` only reads (no lock, no
  confirmation).
- **Preflight before any write.** The zip directory and entry names (no absolute path, `..`,
  backslash, duplicate, link, encrypted entry or compression bomb), the manifest and its format
  version (a newer version is refused), every table's and file's size, sha256 and row count,
  exactly one notebook row, every column name a plain identifier this database has (a column
  this database lacks is refused: the exporting deployment runs a newer build, upgrade this one
  first), the carried file paths (two that collide on a case-insensitive or
  Unicode-normalising file system are refused), and the values a serving path trusts because
  this deployment only ever stores them in one shape: an attachment whose MIME type is not one
  of the image types the asset routes serve inline, or a source link that is not an http(s)
  URL, refuses the file.
- **Strict references.** A reference column naming a row the file does not carry refuses the
  whole file ("文件内容不完整") -- the export clears every pointer leaving its closure, so this
  only happens to an incomplete or edited file. An id inside stored JSON (payload, evidence,
  element ids, an element's attachment id) that names nothing is cleared and counted; an
  attachment of a source the file lacks is dropped with its file and counted. The columns that
  name a person who owns or edited something become the importer: the notebook's owner, the
  creators of object schemas, Knowhow tables and attachments, and the last editor of Knowhow code
  (`updated_by`); `sources.uploaded_by` and `sources.agent_profile_id` are cleared (an empty
  uploader reads as the notebook owner, as for a copy). A source still being parsed or extracted
  when it was exported arrives failed, to be parsed again. A JSON column holding anything but
  text (the export writes text or NULL), JSON nested deeper than 64 levels, or text that is not
  JSON at all refuses the file.
- **Vectors.** Per embedding workload the manifest's `(model, dim)` is compared with this
  deployment's binding and `EMBED_DIM`: equal, the vectors land byte for byte (each checked to
  be `4 x dim` bytes); otherwise they are dropped (an archive exported with `--no-vectors`
  counts as "all different"). Document and Knowhow chunk vectors are judged separately
  (`chunk_embedding` / `knowhow_embedding`). Question vectors (`chunk_questions`, NOT NULL)
  that cannot be kept are embedded again with `chunk_embedding` before publishing; when that
  model is unbound or fails, those questions are dropped and their chunks are marked for the
  question index again.
- **Object types: the source's effective definition wins where this deployment has none.** A
  deployment-wide custom type the graph uses and this deployment lacks is created as the
  notebook's own type, replacing a local `proposed` row of that type (reported as
  `proposals_superseded`: the proposal was review-only, the source kept using the
  deployment-wide definition). A type this deployment already defines keeps this deployment's
  definition; an active or disabled local row shadows the deployment-wide one and is kept; a
  deployment-wide type that was itself only `proposed` was never in effect and is not created
  (`skipped_proposed`). A manifest listing one type twice refuses the file.
- **Concept clusters keep their seed space.** The archive records the seed space its clusters
  were built in (`kg.concept_seed_version`) and the import records it on the new notebook, as a
  copy does, so new material clusters with the carried concepts. An archive from before this key
  existed holds clusters of an unknown space: the notebook starts marked for a rebuild and the
  report says `seed_space_unknown`.
- **After publishing, synchronously:** every Knowhow table is projected again, then the
  re-embedding legs the report names run (`notebook-reembed`). The report names every leg whose
  rows the import wrote (chunks, elements, objects, relations; a Knowhow table counts for chunks,
  objects and relations, since the projection rebuilds its objects and edges and creates the
  chunks of cells never projected at the source, all without vectors when they cannot be kept),
  whatever the vector verdicts: an archive can lack vectors its source never computed while the
  models match. Each leg fills only what storage still lacks, so a fully covered notebook makes
  no model call; `not_needed` means the notebook holds no row any leg embeds. `--reembed skip`
  leaves them to be run later (the report lists them). Then, with `--rebuild-scale auto` and
  only when re-embedding succeeded or was not needed, a full scale-index build on PostgreSQL
  (`scale_build_cli.run_build`, after the ledger check, as `sync import` does); an index over
  missing vectors would be incomplete, so a skipped or failed re-embedding reports the build as
  `skipped:reembed_not_done`. SQLite reports it as skipped.
- **Failure leaves nothing.** Until it publishes, the import writes behind a hidden
  `status='importing'` row with an empty `sync_origin`, whose `updated_at` is a heartbeat. That
  row is committed before the first file is written, and the heartbeat moves (at most every
  30 s) on every page read, every file written, between question-embedding batches and around
  validation, so only a single step longer than `NOTEBOOK_IMPORT_STALE_SECONDS` could let the
  sweep below reap a live import -- which then stops with an error and leaves nothing. Any
  failure removes the rows and both directories it created: in one transaction when the
  notebook is within the copy limits (`NOTEBOOK_COPY_MAX_ROWS` / `NOTEBOOK_COPY_MAX_SNAPSHOT_ROWS`),
  through the batched delete job otherwise. A process killed mid-import leaves its hidden row;
  at the next server start every such row whose heartbeat is older than
  `NOTEBOOK_IMPORT_STALE_SECONDS` (default 3600) is handed to the delete job. A sync mirror being
  imported (`status='importing'` with a `sync_origin`) is never touched.

Exit status: 0 every file imported (a re-embedding or scale problem is reported, the import is
done); 1 a file was refused or its import failed for any reason (nothing of it remains; the
error names only the exception class when it is not a refusal); 2 a usage error, an
unknown owner or a missing `--confirm-service-stopped`; 3 the database is not at this build's
schema; 130 interrupted (Ctrl-C). Several files import in order and stop at the first failure;
`--json` prints `{"imported": [...], "failed": [...]}` in every case, without connection details.

**Ctrl-C.** An interruption after a notebook is published -- during its Knowhow projection or
its re-embedding -- keeps the notebook and its receipt (rerunning the file would import it a
second time): the receipt's re-embedding reads `interrupted` and lists the commands that fill
what is still missing (`scripts/cli.sh batch embed --notebook-id <id>` for chunks, elements and
objects, `scripts/cli.sh kg backfill-relations <id>` for relations; both fill only what has no
vector), tables whose projection was cut short are listed as projection failures (rebuild them
in the table), no scale index is built for any notebook of the run (`skipped:interrupted`, with
the build command), no further file is imported, and every receipt is printed, human and
`--json`. An interruption before publish leaves nothing of that file (the import compensates);
the receipts of the files before it are still printed.

## Presentation generation jobs

Run presentation jobs in a single API process. Metadata and working files live
under `<storage>/presentations/<notebook_id>/<presentation_id>/`. Server startup marks
interrupted planning and initial rendering jobs as failed and restores the previous
completed artifacts for interrupted slide and framework adjustments. Offline tools leave
presentation state intact when opening the repository. The author can still confirm a
saved draft after a restart. The presentation delete endpoint removes one job and its files.
Permanent notebook deletion cancels active presentation jobs and sweeps the notebook's
presentation directory as the workers exit. See the [presentation API](./product-and-api.md#editable-presentations-from-an-answer).

## Web notebook export and import jobs

Owners export from the browser and any signed-in user imports there (contract:
[product reference](./product-and-api.md#notebook-export-and-import-snbk)); both run as jobs
in the API process, bounded by `NOTEBOOK_TRANSFER_WEB_MAX_MB` (deployment reference). The
same archive format and the same importer as the CLI above are used; a web import runs beside
the live service (no `--confirm-service-stopped`), so a notebook too large for the web limit
is a CLI job.

**State lives in the one API process.** The job registry, the one-time download tickets and the
per-user slots are in memory; each job also has a JSON sidecar. No table, no
migration. A second API process would see neither the other's jobs nor its tickets: run one.
The work runs in the heavy maintenance pool (`BACKGROUND_MAINTENANCE_CONCURRENCY`) under the
diagnostics names `notebook-export-<job>` and `notebook-import-<job>`; an import's re-embedding
is the `notebook-reembed` job below, waited for by a thread named
`notebook-transfer-watch-<job>` for at most the wait the product reference states
("Reading a succeeded import"); past that the job records the re-embedding as still running
and requests no index. Logs (`silicon_notebook.notebook_transfer`) carry job
and notebook ids and exception class names only; the download's and the upload's query strings
are never logged.

**Files, under the storage root (`SILICON_NOTEBOOK_STORAGE_DIR`, default `.local/storage`):**

```text
transfers/jobs/<job>.json                 one sidecar per job (state, phase, ids, report, error)
transfers/exports/<job>.snbk              a finished export, until the job expires
transfers/exports/<job>.snbk.<random>.part   an export being written (published by rename)
transfers/imports/<job>.upload.part       an upload being received
transfers/imports/<job>.snbk              an admitted upload, deleted when its import ends
```

An upload is never kept after its import ends, whatever the outcome. Size the disk for, per
user, one web-limit-sized file per active job they may hold (the per-user cap is in the
product reference) plus the finished exports kept until expiry (one per
notebook per user: a newer export of the same notebook replaces the older one).

**Expiry sweep.** A finished job -- its record, sidecar and export file -- is kept
`NOTEBOOK_TRANSFER_TTL_SECONDS`. Every read (a job, the list, the bell, a ticket) drops each
expired job whole -- its record, sidecar, tickets and its own files -- without scanning a
directory; the sweep -- at server start, whenever a job is created and on one expiry timer armed for the next job
to expire -- also removes every file under `transfers/` that no job owns and that has not been
written to for that long (the part file of a killed export, the upload of a request that
died). At server start every file no job owns is removed at once, since nothing can still be
writing one. Nothing in these three directories needs removing by hand; do not put other
files there, since the sweep removes them.

**Restart recovery.** At server start the sidecars are loaded and:

- a job that was `queued` or `running` is failed: `export_interrupted`, `import_interrupted`
  (the import had not published; nothing of it stays), or `import_followup_interrupted` when the
  database says its notebook was published (the row exists and is no longer the hidden
  `importing` placeholder) -- that notebook stays and belongs to the importer; its files go;
- a finished export whose file is gone is dropped; other finished jobs stay until they expire;
- the startup log says `startup: marked N interrupted notebook transfer job(s) failed`.

An import killed before it published leaves its hidden placeholder row; it is reaped at a
server start once its heartbeat is older than `NOTEBOOK_IMPORT_STALE_SECONDS` (`startup: handed
N abandoned notebook import(s) to the delete job`), as for the CLI. A restart sooner than that
leaves it hidden until a later start; users never see it.

**Finishing an import whose follow-up did not complete.** Four situations leave a published
notebook with work missing, and none of them is undone by importing the file again (that only
makes a second notebook):

- **`import_followup_interrupted`** (a restart after publish) or **`import_followup_failed`**
  (the job's run stopped on an unexpected error after publish): the job is failed; the
  re-embedding was not (re)submitted, no scale index was requested, and a Knowhow projection
  may have been cut short.
- **A `succeeded` import whose `reembed.state` is `failed`** (the run failed or could not be
  submitted) or **`running`** (still running when the job's wait ended): `index` is `skipped`.
  A `running` run may still finish on its own; check H4/H5 before repairing.
- **A `succeeded` import with `index.state` `failed`**: the vectors are in, the scale-index
  request failed.
- **A `succeeded` import with a non-empty `report.projection_failures`**: those Knowhow tables
  were not projected again (the panel says how many).

How to read these fields: product reference, "Reading a succeeded import". Either the owner
deletes the notebook and imports the file again (what the failed job's message suggests), or
fill only what is missing, in this order:

1. **Knowhow tables** listed in `projection_failures` (or all of them after a failed/interrupted
   follow-up): open each in 「Knowhow 表」 and press 「重新同步」
   (`POST /api/notebooks/{id}/knowhow/{table_id}/reproject`). Do this first: the projection
   rewrites the table's edges and drops their vectors.
2. **Vectors.** The dashboard 「来源状态」 → 「补齐向量」 (`POST /api/notebooks/{id}/backfill-vectors`)
   fills chunk and element vectors while the service runs; knowledge-object and relation
   vectors are filled by `scripts/cli.sh batch embed --notebook-id <id>` and
   `scripts/cli.sh kg backfill-relations <id>` (the commands an interrupted CLI import lists;
   both fill only what has no vector, and on PostgreSQL both are offline maintenance tools that
   need the service stopped and `--confirm-service-stopped`). Checkup H4/H5 shows what is still
   missing.
3. **Scale index**, once the vectors are complete: the notebook's retrieval-index rebuild, or
   `scripts/build_scale_index.py build --notebook <id> --full`.

## Filling a notebook's missing vectors (`notebook-reembed`)

`app.services.notebook_reembed` fills in whatever vectors one notebook is missing, in four
legs run in order: chunks, elements, knowledge objects, relations. Each leg embeds only what
has no vector, so a run over a complete notebook makes no model call. Two entries use it:

- **`POST /api/notebooks/{id}/backfill-vectors`** (the checkup's H4/H5 repair button) runs
  the chunk and element legs as a job on the KG job pool, as before: per source under that
  source's chunk lock, one H4/H5 refresh at the end.
- **The `notebook-reembed` background job** (heavy maintenance pool, so bounded by
  `BACKGROUND_MAINTENANCE_CONCURRENCY`; the diagnostics name is `notebook-reembed`) runs any
  set of legs. It has no button of its own: the notebook import runs its legs after
  publishing a notebook whose archived vectors did not match this deployment's embedding
  models (the CLI synchronously, `.run`; a web import submits it, `.submit`).

What to expect:

- **One run per notebook.** The two entries share one in-process guard. A request while a
  run is in flight joins it instead of starting a second one: a leg the current pass has not
  started yet covers it; any other leg (one already being discovered, or one the run does
  not have) runs in one more pass before the run ends, possibly on the other entry's pool.
  The guard and the run records live in the API process only; a restart loses them
  (rerunning is safe).
- **Knowhow tables keep their own model, and only vectors are written.** A table's chunks
  belong to `knowhow_embedding`, so the chunk leg never embeds them with `chunk_embedding`
  (the repair button used to). It fills the table's chunks that have no vector in
  `embed_batch_size` calls under the table's projection lock, and rewrites nothing else: the
  table is not reprojected, so its graph objects, edges and their vectors, the unified graph's
  state and the rows' projection status are untouched. The offline `embed --missing-only`
  does the same.
- **Object vectors mark the unified graph out of date** when a pass wrote any, so the next
  unified rebuild does not skip on unchanged counts.
- **Only embeddable rows count.** A blank chunk, an object without payload text or a
  relation without text never gets a vector, so it is never reported as missing; checkup
  H4 uses the same blank-chunk rule. H4 also leaves out a Knowhow hidden source that no
  table owns any more (left behind by a crash while a table was being deleted): nothing
  can reach it, so nothing fills it.
- **The repair button accepts only a gap it can fill.** H4 counts document and Knowhow
  chunks together; with only one of `chunk_embedding` / `knowhow_embedding` bound, the
  button is accepted only when the gap is of that kind.
- **A pipeline switch aborts the pass.** The indexing-pipeline gate is checked before each
  leg, at every source lock, before the Knowhow half of the chunk leg and under every
  Knowhow table lock; when it refuses, the run fails, nothing more is written and the guard
  is released.
- **A backfill never overwrites a newer vector.** Object and relation vectors are inserted
  only while the row still holds what was embedded and has no vector yet; a Knowhow chunk
  vector only while the chunk still holds the embedded text (each check and write is one
  statement). An edit's re-embed or a rebuild that lands while the model is busy keeps its
  own vector, and such a row is not counted as left missing: a KG or Knowhow leg reads what
  is still missing from storage after its pass.
- **Failures stay inside the job.** A leg whose workload is unbound is reported as skipped (a
  chunk leg missing only one of its two workloads runs the other half and names the missing
  one); a failed model batch leaves its rows missing and the leg incomplete; a failed read
  fails the leg; errors are logged under `silicon_notebook.backfill_vectors`. In every case
  what was written stays, and the next run picks up the rest.

## PostgreSQL notebook-aware lexical indexes

PostgreSQL lexical retrieval always keeps `notebook_id` in the SQL predicate, but the legacy
single-expression trigram indexes cannot use that boundary during index access. On a large
shared table, a common term can therefore produce a global bitmap and discard almost all rows
only after heap recheck. The two operational indexes prepend `notebook_id` with `btree_gin`:

- `idx_knowledge_objects_nb_name_trgm` on the active knowledge-object name predicate;
- `idx_chunks_nb_text_trgm` on chunk text.

The hot-path fix batch 2 payload index (`idx_knowledge_objects_nb_payload_trgm`,
migration 0042 / `scripts/build_hotpath_indexes.py`) follows this same composite shape
for the same reason, and so do hot-path fix batch 4's three source-search indexes
(`idx_sources_nb_title_file_trgm` — which carries two trigram keys, `lower(title)` and
`lower(file_name)`, so an `OR` of the two `LIKE` arms can BitmapOr two scans of one index —
plus `idx_source_authors_nb_name_trgm` and `idx_source_paper_meta_nb_ptitle_trgm`,
migration 0048), and so does batch 8's `idx_sources_nb_summary_trgm` (`find_sources`' summary
leg; no migration — it exists only once the hot-path builder's `--apply` has built it, and the
leg is correct without it; measurements and its ~1.7x-of-heap size in
`docs/superpowers/plans/2026-10-28-find-sources-measurement.md`). All of them ship through the hot-path channel documented in
`docs/deployment-and-configuration.md`, not through the script below.

Two things are worth knowing before reading a plan against any of these trigram indexes,
both measured and registered in `0048_source_search_trgm_indexes.sql`'s header.

First, `pg_trgm` extracts no trigram keys from a search pattern shorter than three
characters, so a one- or two-character needle degenerates to "every row of this notebook"
(the `btree_gin` `notebook_id` key alone) plus a heap recheck.

Second, and the more common source of confusion: **a GIN index that looks unused right after
a bulk load usually is not being rejected on merit.** With `fastupdate` on (the default) GIN
parks freshly inserted entries in an unindexed pending list, and the planner charges every
GIN plan for scanning it — right after a `CREATE INDEX` followed by heavy ingestion, a
restore, or a benchmark's own seeding, that surcharge inflates the estimate roughly tenfold
and PostgreSQL will pick a sequential scan or a plain `notebook_id` btree instead. Measured
on a 30k-source corpus, before a `VACUUM` versus after: the `lower(title)` arm went from a
sequential scan (cost 1379) to the composite GIN (85.52); the `title OR file_name` form from
`idx_sources_notebook_status` (1501) to a BitmapOr over two scans of the composite (170.80);
the paper-title leg from `idx_source_paper_meta_nb` (740.55) to its own GIN (85.38). One
`VACUUM` of the affected tables merges the pending list and all three flip to the intended
index; autovacuum reaches the same state on its own. So after building these indexes on a
freshly loaded database, `VACUUM` (or wait for autovacuum) before judging any plan — and if
the surcharge is unwanted permanently, the indexes may be built `WITH (fastupdate=off)`,
which the migration's pre-existing-index validation deliberately tolerates.

**Concept-ranking covering index.** Optional batch 11 covering index `idx_knowledge_objects_rank_recount` accelerates member recounts on the concept-ranking Q path. Only `scripts/build_hotpath_indexes.py --apply` builds it; there is no migration, and counts remain correct without it. Design §16 measured the worst recount falling from 0.27–1.23 s to about 0.14 s, at roughly twice the primary-key index size. Index-only gains depend on the visibility map and timely vacuum; otherwise heap visits remain. Every write to the large table maintains another index, adding write amplification and storage. Cold reads without it more readily hit the recount budget and disclose partial results; these measurements are not a latency guarantee for every deployment.

From the repository root, first inspect without changing the database, then apply during a
controlled low-traffic window:

```bash
PYTHONPATH=backend python scripts/build_postgres_retrieval_indexes.py
PYTHONPATH=backend python scripts/build_postgres_retrieval_indexes.py --apply
```

The URL is read from `DATABASE_URL` and is never printed. The apply path takes a dedicated
session advisory lock, installs/verifies `public.btree_gin`, builds one index at a time with
`CREATE INDEX CONCURRENTLY`, uses a short lock timeout, and leaves its build statement timeout
disabled. Reads and writes may continue, but the build can still consume substantial CPU, I/O,
temporary/free disk, WAL, and replica bandwidth; take a current backup, check free space, and
monitor it separately:

```sql
SELECT pid, relid::regclass, index_relid::regclass, phase,
       blocks_done, blocks_total, tuples_done, tuples_total
FROM pg_stat_progress_create_index;
```

An interrupted run is safe to rerun. A valid completed index is skipped; an invalid artifact
owned by this tool is dropped concurrently and rebuilt. Extension/index privileges are still
required, and a different existing index definition fails closed instead of being overwritten.
After the command succeeds, rerun the inspect command and use `EXPLAIN (ANALYZE, BUFFERS)` on
representative short/common and long/rare terms to confirm the new index is selected.

By default, the legacy global trigram indexes remain as a rollback/performance safety net. Only
after both new indexes are verified and the deployed application is confirmed to keep every
corresponding lexical query notebook-scoped may an operator opt into
`--apply --drop-legacy`; the tool verifies both replacements before dropping anything. This
reduces GIN write amplification but is not required for the read-path gain. Recreating or
dropping either index changes planner options only: the SQL predicates, similarity scores,
candidate limits, and ordering are unchanged, so retrieval quality must remain byte-for-byte
equivalent in the PostgreSQL conformance test.

### Bounded chunk FTS in Deep Report

The composite chunk GIN index above remains required for ordinary Ask, exact/fallback
retrieval, notebook search, and rollback-quality operation. Increasing the global
`POSTGRES_STATEMENT_TIMEOUT_SECONDS` is not the remedy for repeated Deep Report timeouts:
it merely makes every failing probe wait longer. Generic PostgreSQL chunk lexical calls use
their own savepoint-scoped `POSTGRES_CHUNK_FTS_TIMEOUT_SECONDS` budget (default 3 seconds; it was 1 second until 2026-09-14, which sat right on the measured 0.96s tail of a gated 7k-chunk probe and timed out 34 of 283 production probes in one week).
The transaction is rolled back to that savepoint on `QueryCanceled`, and the first timeout
opens a per-notebook circuit for the rest of the current retrieval run; later generic calls
skip the database statement. Calls already in flight are not forcibly cancelled. Exact
phrase/identifier lookup is a separate channel and is never covered by this circuit.
A source-scoped probe binds its source list unprepared, so it is planned with the real
list on every execution; earlier releases let the same probe drift into a generic plan
from about its 11th execution on a pooled connection, where it crossed this budget
periodically on large notebooks. Timeouts that still recur therefore come from the query
itself (its terms, the trigram index, or load), not from the plan cache.

When an immutable chunk ANN source sidecar covers the frozen authorized scope, Deep Report
planning/generation skips the generic natural-language FTS union by default; ordinary Ask
keeps ANN∪FTS. A mixed indexed/pending-fold scope retains its ANN core and lexical-searches
only the authorized sources missing from that sidecar. A report call without a producer
scope first freezes visible sources plus that actor's hidden sources, once per
library/retrieval run, and applies that same ceiling to ANN, bounded FTS, brute-force
fallback, hydration, delta FTS, and optional candidate contributors. An index reload during
the report cannot widen the frozen universe. Authority-probe failure fails closed to an empty
arm for that library and emits only a content-free diagnostic; it never widens ANN or falls
through to unscoped FTS. The immutable source-code/filter plan is built once per index and
run scope instead of rescanning the row sidecar per leaf. Sidecar-missing sources with no
chunks do not trigger delta FTS; their indexed existence is rechecked per report leaf, so a
chunk commit becomes visible inside the same run even if the separate KG mutation-version
bump fails. All lexical calls keep the private timeout and circuit above.
This restores lexical visibility for a source missing from the sidecar, not
semantic strong consistency for changes inside an already indexed source or delta with no
term overlap; those still require a fold or `SCALE_SEARCH_INCLUDE_DELTA=true`. Set
`CHUNK_FTS_WITH_ANN_ENABLED=true` to A/B or restore the full report lexical supplement. If
ANN is unavailable, a report run against a **large** library (`copyable=false`) or one whose
whole-notebook chunk count exceeds `CHUNK_BRUTEFORCE_MAX_CHUNKS` still uses bounded FTS as its
fail-open fallback — that guard is a property of the library, not of the run's source scope. A
report run against a small library keeps the bounded brute-force vector lane instead (chunk
rows read for the allowed sources, the cached whole-notebook vector matrix masked down to those
chunks before scoring), so `chunk_bruteforce_skipped(large_library_no_ann)` appearing on a
small library is a signal to investigate, not the expected fallback. Read that event's
`reason` before acting on it: the federated chunk lane borrows a resident index only for a
large **reference** library, so when none is resident it degrades to bounded FTS and emits
`chunk_bruteforce_skipped(peek_no_warm_ann)` instead — once per sub-query, for a library whose
scale index may be perfectly healthy and simply not in the residency budget. Only
`large_library_no_ann` means "build the scale index"; `peek_no_warm_ann` counts are driven by
`SCALE_IDX_CACHE_MAX_LARGE` residency and by how many large reference libraries a notebook mounts,
and are not by themselves a defect. `scripts/diag_slow.py` buckets the two reasons separately.
A frozen
all-selected source list also no longer pays the HNSW Python filter callback when the sidecar
proves every indexed source code is allowed; any unknown or unallowed code keeps the
filtered/scoped path.

Use the content-free latency events to identify the remaining cost instead of interpreting
the legacy aggregate as pure ANN: `site=chunk_scale_index` reports
`scale_index_load_ms`; `site=chunk_ann` splits `ann_prepare_ms`, `ann_open_ms`, `knn_ms`,
`delta_ms`, `lexical_prepare_ms`, `chunk_fts_ms`, `hydrate_ms`, `score_ms`, and the fixed
`lexical_mode` classification (`report_ann_only`, `report_delta_fallback`,
`report_quality_union`, or `non_report_union`); `site=_retrieve_scored` reports the broad
`candidate_ms` plus `scale_index_ms`, `kg_ann_ms`, and `kg_lexical_ms`. The retrieval-run
summary reports `chunk_fts_timeouts` and `chunk_fts_circuit_skips`. These events also carry
the compatible `stage`/`latency_ms` pair (`chunk_scale_index`, `chunk_ann`, `chunk_fts`, or
`kg_candidates`), so both `diag.py slow` and `diag.py latency` aggregate them.

A non-timeout failure of the FTS half of the single-notebook ANN∪FTS union emits one
`ask_stage` event with `stage=chunk_fts`, `site=chunk_ann_union`, `status=failed_open`,
`notebook_id`, `lexical_mode`, `recall_role`, and the exception class name `error_type`,
never the message. The event carries no `latency_ms` and does not enter the latency
aggregation; it also comes on top of the leaf's own `site=chunk_fts` `status=failed_open`
timing sample (present when the leaf query itself raised), and uses its own `site` so
`diag_retrieval_latency.py` does not count the leaf failure twice. `recall_role=supplement`
means the ANN index covers every in-scope source: their semantic candidates are unaffected,
so the failure records no model error and shows no banner. `recall_role=sole` means the
scope also holds sources not yet in the vector index and for which the opt-in delta brute
force returned no semantic candidate (coverage counts only the sources whose delta rows came
back; a new source with no chunk embeddings returns zero rows and stays uncovered), which only
lexical search can recall; the failure leaves them out, so it still records the `chunk_fts`
model error and raises the banner. `recall_role=unknown` means the call carried no source
scope (a direct service caller outside a report run; HTTP requests always freeze an
`include` scope), so the ANN ran over the whole library with no per-source coverage plan and
whether sources were added after the index was built cannot be told; it is treated like
`sole` and still raises the banner.

A `chunk_scale_index` event from the federated borrow-only lane additionally carries
`lane=peek`: it timed one dictionary lookup rather than an index load, so `diag_slow.py`
reports it as its own `chunk_scale_index(peek)` bucket instead of dragging the residency
percentiles toward zero. After deploying, verify
that scope-complete report ANN hits show `report_ann_only` and near-zero `chunk_fts_ms`;
pending-fold sources show `report_delta_fallback`; FTS timeouts cost roughly
the private deadline rather than 30 seconds; and readiness has preloaded every required scale
index.

For the reviewable component distribution, run:

```bash
python3 scripts/diag_retrieval_latency.py --since 24
```

This read-only, stdlib-only command joins no product rows. It buckets the content-free timing
events by the last published scale manifest's `n_chunks`, reports P50/P95/max for the chunk
FTS/ANN/KNN/index-load and KG candidate components, and separately totals retrieval-run FTS
timeouts/circuit skips by Ask versus report run kind. Pass `--index-root` when scale artifacts
do not live under `.local/storage/kg_index`. The manifest size excludes post-watermark delta;
events without a readable manifest remain in an explicit `unknown` bucket. A time-window scan
reads newest files first and, by default, decodes every dated file that can intersect the
requested window; older dated archives are skipped before decoding. Use `--max-input-mb N` to
impose a decoded-byte cap when operator latency matters more than complete window coverage, and
raise `--max-events` if `log_scan` reports more matched than retained records. Any byte or record
cap reached is disclosed as `truncated:true`.

### KG lexical supplement deadline and circuit

`POSTGRES_KG_LEXICAL_TIMEOUT_SECONDS` defaults to 5 seconds and is advanced deployment
tuning (numeric rails: the product/API reference, "KG lexical supplement budget"). Set it
to `0` to restore the unbudgeted baseline. The service opts in only after a whole-notebook
KG ANN call returned nonempty candidates and its effective type scope includes all four
core KG types. A source- or type-restricted read, empty/missing ANN,
large-library lexical-only fallback, relation endpoint probe or exact lookup does not
consult or trip this circuit. SQLite does not enable this PostgreSQL optimization.

One monotonic deadline is shared by all lexical SQL phases; no phase receives a fresh
budget. Each physical statement uses only the remaining allowance and a savepoint, and
never raises an existing stricter caller timeout. Cancellation rolls back just that probe
and restores the connection setting. Completed candidate phases carry names into bounded
in-memory scoring, so a later timeout does not require another hydration query or discard
already acquired hits. An unfinished database statement returns no partial rows.

The first budget expiry opens a separate per-library KG supplement circuit for the current
retrieval run. Later qualifying calls retain ANN and skip lexical SQL; concurrently running
calls may settle. This circuit is independent of chunk FTS and ends with the run. It bounds
supplemental database waiting, not embedding, ANN preparation, pool acquisition or whole Ask
time. Bounded in-memory scoring and transaction cleanup may finish after the SQL deadline;
there is no strict whole-call wall-clock guarantee.

`ask_stage` leaf events with `stage=kg_lexical` report `ok`, `timeout`,
`skipped_circuit_open` or `failed_open`, elapsed time, hit count and configured budget,
without query text or candidate identities. `retrieval_run_stats` adds
`kg_lexical_timeouts` and `kg_lexical_circuit_skips`. The existing
`scripts/diag_retrieval_latency.py --since 24` report separates executed and skipped leaf
distributions by status and totals KG circuit counters independently of chunk FTS.
The run's timeout counter counts first circuit openings per library, not every timed-out
sibling call; count leaf `timeout` events for the number of calls that exhausted a budget.

After rollout, compare like-for-like whole candidate/Ask latency, timeout and skip counts,
and representative identifier, quoted-phrase and Chinese-term answers. A lower lexical
latency or zero-ms skip is not proof of unchanged recall. If lexical-only evidence is being
missed, use the zero-budget rollback or increase the budget within its validated rails;
do not change term/candidate quotas to conceal the effect.

### Adaptive KG lexical routing (`POSTGRES_LEXICAL_KNN_ENABLED`)

Production per-term plans show that one global GiST strategy is not uniformly fast. In the
captured 33-term query, 26 CJK trigrams consumed about 28.5s (73.7%), usually returned zero or
one row, and each walked for 1–2s. A 54-character whole-sentence term took 5.2s and touched
about 331k shared buffers. This was the GiST ordered scan itself, not cross-notebook filtering:
`Rows Removed by Filter` was zero for those terms. The same CJK run through a notebook-scoped
non-KNN plan took about 2.8ms. Conversely, common short Latin terms still benefit from GiST KNN
(the earlier 9.1M-row measurement was 7.4s → 123ms).

The default-on route therefore preserves every recall term but chooses its access path per
term:

- a term containing CJK, or longer than `POSTGRES_LEXICAL_KNN_MAX_TERM_CHARS` (default 32),
  bypasses `<->` ordered KNN and uses notebook-scoped split trigram arms;
- a short non-CJK term may use GiST KNN only when the run is unscoped, the notebook meets
  `POSTGRES_LEXICAL_KNN_MIN_ROWS`, and the exact GiST shape is available;
- a normally completed short KNN page reuses all of its `%` matches and probes only
  the independently bounded literal-ILIKE arm. The union is deduplicated and takes the
  same `similarity DESC, id COLLATE "C"` top-k, keeping ILIKE-only hits without a second
  `%` scan. Full KNN pages and source/viewer-scoped legacy routes are unchanged.

Short-page equivalence is defined on a stable data snapshot: a page below its quota has
exhausted the `%` matches. Concurrent writes can change candidates between statements;
reuse keeps the initial similarity read, as full KNN pages already do, without changing
transaction isolation or downstream authorization/hydration checks. This optimization
itself does not reduce recall terms/candidate quotas; the separately configured supplement
deadline above may return fewer completed candidates on expiry.

The split path turns `% OR ILIKE` into two independently ordered/limited arms, unions and
deduplicates them, then reapplies the same `similarity DESC, id COLLATE "C"` top-k. Taking the
top k from each input contains the top k of their union, so this removes the planner's costly
BitmapOr without reducing recall or changing quotas and final ordering. The registered KNN
equal-similarity tie jitter remains: a repeated recall A/B is still required for short Latin
terms. PostgreSQL remains free to choose the existing notebook-aware composite GIN or another
usable bitmap combination for each split arm; the application guarantees that ordered KNN is
avoided, not a particular physical index. Verify the chosen plan with production `EXPLAIN`.

Enablement needs one additive GiST index; availability is detected by SHAPE, so an index you
already built for benching counts and nothing is renamed or rebuilt:

```sql
CREATE INDEX CONCURRENTLY idx_knowledge_objects_name_knn_gist ON knowledge_objects
  USING gist ((((payload ->> 'name') COLLATE "C")) public.gist_trgm_ops(siglen=128))
  WHERE status != 'deprecated';
```

No new index is required when both the composite GIN installed by
`scripts/build_postgres_retrieval_indexes.py` and the GiST above are already valid. In
particular, do not add a composite GiST for this incident: production evidence ruled out
notebook post-filtering as the dominant cost. Deploy the application, keep
`POSTGRES_LEXICAL_KNN_ENABLED=true`, and normally keep the max-term default at 32. Availability
is cached per physical table for the process lifetime. If the GiST must be removed, set the
flag off and restart first, then drop it; otherwise a cached available verdict can leave an
unindexed distance sort until restart.

After deployment, run `python3 scripts/diag_retrieval_latency.py --since 5`. The
`_retrieve_scored` component now separates `kg_lexical_knn_ms`, `kg_lexical_legacy_ms`, and
`kg_lexical_short_fallback_ms`; the route summary totals all terms, KNN terms, direct legacy
terms, and short-page fallback terms without recording query text or object ids. For the
production shape above, CJK/long terms should move to `direct_legacy_terms`, KNN time should
collapse to short Latin probes, and total `kg_lexical_ms` should no longer track the former
25–30s GiST phase.

For short-page reuse, `kg_lexical_short_fallback_ms` measures the ILIKE-only probe;
`kg_lexical_legacy_ms` still includes that interval, so do not add them together. Compare
whole `kg_lexical_ms` and candidate-stage latency on matched workloads, not only fallback
time: the initial KNN cost remains, and a slow ILIKE arm can still dominate the top-up.

## PDF parsing with MinerU

PDF parsing is decoupled from the GPU. The backend never imports torch; it talks to MinerU only when configured, and otherwise uses the local PyMuPDF4LLM layout/Markdown fallback (pypdf is the final parser-error fallback).

- **Local / no GPU**: keep `MINERU_MODE=off`. PDFs use PyMuPDF4LLM for page-aware Markdown, headings, reading order and reconstructed tables without a remote service.
- **GPU deployment host (recommended: HTTP service)**: run MinerU as its own service and point the backend at it:

  ```bash
  pip install -U "mineru[all]"      # on the GPU box
  mineru-api --host 0.0.0.0 --port 8000
  ```

  Then set on the backend:

  ```text
  MINERU_MODE=http
  MINERU_API_URL=http://<gpu-host>:8000
  MINERU_BACKEND=pipeline           # or a vlm-* backend
  MINERU_FORMULA_ENABLE=true
  MINERU_TABLE_ENABLE=true
  MINERU_TIMEOUT_SECONDS=600
  ```

- **Same-host Python API**: if the `mineru` Python package is installed alongside the backend, set `MINERU_MODE=cli` instead (no `MINERU_API_URL` needed). This mode runs `mineru.cli.common.do_parse/read_fn` in an isolated subprocess; it does not invoke the `mineru` shell command, because that command can start its own local API server on some MinerU versions.

- **Remote VLM inference server**: to offload only the VLM model to a standalone vllm/sglang server (instead of the full `mineru-api`), use a client backend and point it at that server:

  ```text
  MINERU_BACKEND=vlm-http-client        # or vlm-sglang-client
  MINERU_VLM_SERVER_URL=http://<vlm-host>:30000
  ```

  This works in both `http` and `cli` modes; the URL is ignored by non-client backends.

- **Apple Silicon local (MLX, offline)**: a Mac with Apple Silicon has no NVIDIA GPU but accelerates MinerU via MLX, so you can run the same high-fidelity parsing locally:

  ```bash
  python -m pip install -U "mineru[core]"
  mineru-models-download -s huggingface -m vlm     # one-time (~GB); use -s modelscope if HF is slow
  ```

  Then in your local `.env`:

  ```text
  MINERU_MODE=cli
  MINERU_BACKEND=vlm-auto-engine     # uses MLX on Apple Silicon
  MINERU_PARSE_METHOD=auto           # set txt/ocr when you need to match a manual MinerU run
  MINERU_LANG=en                     # optional; set when the PDF language is known
  MINERU_MODEL_SOURCE=huggingface
  MINERU_TIMEOUT_SECONDS=1800        # local VLM can need >10 min for full papers
  ```

  Keep `MINERU_MODE=off` in `.env.example` so other environments stay offline-safe by default.

**URL sources ("Add link") prefer local MinerU.** A pasted public PDF URL is parsed by the local MinerU service whenever one is configured (`MINERU_MODE=http`/`cli`): the backend downloads the PDF and runs it through the same local-MinerU→PyMuPDF4LLM path as file uploads. For SSRF protection, the downloader validates the initial target and every redirect and rejects localhost, private, link-local, and reserved addresses — except URLs whose origin is listed in the deployment's `URL_IMPORT_TRUSTED_PROXY_HOSTS` trusted-proxy whitelist (see the deployment guide; empty by default); import other internal documents through file upload instead. The `MINERU_API_TOKEN` cloud (mineru.net) path is used only when no local MinerU is configured — and once local is in use it is never silently called. Adding a URL requires *either* a local MinerU or the cloud token. Uploaded files follow the same rule: when local MinerU is off and only the cloud token is configured, uploads are parsed via that same cloud v4 path (images, formulas, and tables included) — but only for suffixes MinerU can actually parse (`.pdf`, `.docx`, `.pptx`, `.xlsx`, `.xlsm`). Other formats (`.md`, `.csv`, plain text, and Markdown `.zip` bundles) are parsed locally and never leave the deployment: a ZIP remains one stored source, and the backend resolves each Markdown member's relative image paths and writes matched images into source assets without extracting onto the host filesystem. Uploading these formats to mineru.net would expose user content to a third party that cannot parse it anyway. The self-hosted HTTP and cloud transports retry transient failures according to `MINERU_MAX_RETRIES` (default: two retries after the first attempt). If the final cloud URL/file parse fails or yields no usable elements, the backend downloads/opens the PDF locally and completes through PyMuPDF4LLM; pypdf remains the last fallback if that parser itself fails.

MinerU output maps to structured `SourceElement`s: formulas become `formula` elements (LaTeX preserved), tables become `table` elements (HTML kept in metadata), and headings keep their level. PyMuPDF4LLM produces page-chunked Markdown that is converted into the same heading/paragraph/table element model. The Office fallbacks map onto that same model in stages: DOCX first tries mammoth (Word styles → semantic HTML → heading/paragraph/table elements, `table_html` retained) and only then flat python-docx extraction; PPTX first tries python-pptx (slide text, slide tables, chart titles, grouped shapes, speaker notes) and only then the raw slide-XML extractor, which sees `p:sp` shapes alone and therefore dropped slide tables and charts entirely. Both fallbacks convert Office equations (OMML) to LaTeX: display equations become `formula` elements and inline ones stay in the text as `$…$` (details: [Source uploads and parsing](./product-and-api.md#source-uploads-and-parsing); already-ingested sources need a reparse to gain them). The frontend renders formulas via KaTeX and HTML tables directly. A successful MinerU-to-Python degradation remains `extracted`; raw diagnostics stay in pipeline logs and the private source `error_message`, while list/detail responses expose only `parse_quality_warning`. That warning covers the suffixes whose fallback is genuinely lossy (`.pdf`, `.docx`, `.pptx`), so a DOCX that quietly completed through mammoth (or, further down the chain, python-docx) is as visible as a degraded PDF. Workbooks (`.xlsx`, `.xlsm`) are deliberately excluded: openpyxl reads every cell value faithfully, so the degradation costs table structure, not content — and on a MinerU deployment that cannot parse workbooks the warning would be permanently lit with no reparse able to clear it. Instead, workbooks get a stricter guard on the way in: a non-empty MinerU result is compared against the workbook's own non-empty row count (a local, model-free, network-free streaming count) and discarded in full in favour of openpyxl when it covers too few rows, because MinerU renders workbooks to pages and can drop whole columns or sheets without raising. Formats with no MinerU path at all (Markdown, CSV, text) never raise the warning, because their ordinary parser is not a degradation. The source detail then warns that layout, formulas, tables, or OCR may differ and gives owners explicit **Reparse** and **Delete source** actions. A successful later MinerU reparse clears the warning. A PDF that still parses to zero text is flagged with a scanned/image-PDF hint instead of looking like an empty success. On desktop, the source-detail window uses a conventional close control and can be dragged by its header — as can the app's other centered floating dialogs; narrow screens keep the fixed modal layout, and the detail body remains independently scrollable.

For XLSX/DOCX/PPTX sources (not PDF, whose tables are already bounded by their rendered page), `parsers.py` splits an overlong table into several `table` elements on row boundaries, capped by row count and by character count — the character cap is `CHUNK_TARGET_CHARS` itself, the same target `chunking.py` uses for plain text, so there is no separate knob to tune and changing it only takes effect on the next reparse (exact limits: [Source uploads and parsing](./product-and-api.md#source-uploads-and-parsing)). This is what keeps a wide sheet (hundreds of rows) from folding into one element that `chunking.py` never subdivides, which used to truncate late rows out of both embedding and answer context. Each part after the first carries the detected header row's text ahead of its own for retrieval (dropped when the header itself is too long to fit half the budget), and `metadata.table_group`/`table_part`/`table_parts` let the source detail view merge consecutive parts back into one rendered table with a single header row.

### Verify a PDF parses (`scripts/mineru_probe.py`)

A single-file diagnostic that sends one file (`.pdf`/`.docx`/`.pptx`) through the **exact inline path** the app uses for uploads — the configured MinerU service (`MINERU_MODE=http` → `/file_parse`, or `MINERU_MODE=cli`) followed by the same `content_list` → `SourceElement` mapping — and reports whether it parses. Use it to confirm a MinerU deployment is reachable and actually parses a given file before wiring it into ingestion.

```bash
python scripts/mineru_probe.py /path/to/paper.pdf
python scripts/mineru_probe.py /path/to/paper.pdf --dump /tmp/content_list.json
```

It first prints the effective MinerU config read from the repo-root `.env` — including how `http_proxy`/`no_proxy` resolve for the MinerU URL, a common cause of `504`s when an internal call is silently routed through a forward proxy (note: `no_proxy` does not understand CIDR ranges like `10.0.0.0/8`, only exact hosts) — then the raw block counts/types and the number of mapped structured elements. Exit code `0` means it parsed (≥1 element); `1` means no request was sent (MinerU off/misconfigured, or the file is missing); `2` means it sent but failed (unreachable, timeout, HTTP error, or an empty/zero-element result), each with a one-line hint classifying the failure. It imports the backend and reads the repo-root `.env`, so run it from the main checkout root. This probe covers only the inline `MINERU_MODE` path — not the mineru.net cloud path (URL sources) or the async `/tasks` batch endpoint below.

### Batch PDF→Markdown parsing (`scripts/mineru_batch_parse.py`)

A standalone, backend-independent CLI for bulk/offline pre-parsing of a whole PDF directory (e.g. a book corpus) against your own MinerU deployment, feeding the offline ingestion below: PDF directory → `mineru_batch_parse.py` → Markdown directory → `batch_ingest.py` → KG. It recursively finds PDFs under `--src`, submits each to an internal MinerU server's **async** `/tasks` API (submit → poll → fetch result), distributing files round-robin across the configured servers with a per-server concurrency limit, and writes a mirrored tree of `.md` files under `--out`. This is separate from the app's inline per-upload parsing above (`MINERU_MODE=http`, MinerU's synchronous `/file_parse` endpoint) and from the mineru.net cloud path — point it at your own async-capable MinerU server(s).

Configure via `.env` (`MINERU_BATCH_*`, see the dedicated example in [scripts/README.md](../scripts/README.md)) — `--env-file` picks which `.env` file to load (default `./.env`) — and any key can be overridden per invocation with a matching flag (`--servers`, `--src`, `--out`, `--list <file>` for an explicit path list instead of a recursive scan, `--limit N` to cap the file count). Re-running skips `.md` files already produced, and every file's outcome (`ok`/`skip`/`fail`, or `cancelled` for files a Ctrl-C stopped before they started) is appended to a JSONL manifest (default `{MINERU_BATCH_OUT_DIR}/_manifest.jsonl`) so a run can be resumed or audited; a Ctrl-C lets in-flight files finish but dispatches no new work, and a re-run retries anything left `fail`/`cancelled`. `--only-failed` re-processes just the files the last run recorded as `fail` (also listed in `failed.txt`).

```bash
# config in .env (MINERU_BATCH_SERVERS / _SRC_DIR / _OUT_DIR ...)
python scripts/mineru_batch_parse.py --dry-run      # preview the server assignment
python scripts/mineru_batch_parse.py                # run
python scripts/mineru_batch_parse.py --only-failed  # retry failures from the last run
```

The script imports no backend code — only the standard library plus `requests` (already a backend dependency) — and talks to the MinerU server(s) over plain HTTP, so it needs no GPU/torch on the machine that runs it.

### Offline batch ingestion (directory → KG)

**Relink recovery after upgrading.** Source extraction is followed by deterministic
source-local relinking, then vector completion, unified-graph rebuilding and, when
applicable, index rebuilding. Empty producer/source pool counters do not mean these
stages are idle. The `kg` command prints `[relink]` counts, pending work, new relations,
elapsed time and whether it is resuming; durable job stages distinguish `relinking`
and `finalizing` from `extracting`.
After clustering, separate start/end banners time relation aggregation, mention
scanning, preview refresh, index checks and community/analysis work. The clustering
banner says `聚类完成`; it no longer implies that these derived stages have finished.
Receipt preparation reports `正在准备补连队列`, before source totals are known.

Relink receipts commit with each source's new relations. A new graph publication
requeues that source with a new revision; later automatic passes process pending
sources only. On first use after this upgrade (or an algorithm-version change), one
full historical pass is registered lazily, including empty/missing-source partitions.
An old-version interrupted run has no receipts to reuse, so its first upgraded run
does this pass once; interruptions after receipts exist reuse completed work.
Explicit manual relinking retains full-library scope and resumes an unfinished full
pass. Incremental completion does not claim the whole library was relinked.
Object edits and merges also requeue their owning sources; object deletion requeues
surviving adjacent sources before removing the relations used to identify them.
Promotion requeues the destination partition. Importing changed graph data resets
the imported notebooks' local receipts, so their next pass checks the imported graph.

For a production rerun, stop the old batch process, API and every other writer and
wait for them to exit before updating code. Back up the database, install the new
build, then run the explicit migration and original KG phase with the deployment's
usual environment (the following uses the selected/default deployment environment):

```bash
bash scripts/cli.sh database migrate --confirm-service-stopped
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id <notebook-id> --confirm-service-stopped
```

Successfully extracted sources are reused; remaining failed targets may be retried.
Do not add `--fresh` for this recovery: it clears rebuild model checkpoints.
Do not substitute `--rebuild-only`: it bypasses the post-extraction relink drain.
A running old process does not hot-reload these changes. The local maintenance tables
`kg_relink_state` and `kg_relink_work` are not synchronized or included in notebook
archives. Migration changes the schema only; it does not precompute relinking.

**Recovery from a long-seed rebuild failure.** PostgreSQL migration 0092 replaces
the canonical scratch full-seed index and the cluster-name index with digest
indexes; queries still check the full seed/name for equality. Source text and
clustering identities are preserved. The migration also rebuilds the persistent
cluster-name index, so its duration depends on the existing cluster table size;
keep writers stopped until it finishes. For a large library, run the migration
with a process-local maintenance timeout instead of the default 30-second limit:

```bash
POSTGRES_STATEMENT_TIMEOUT_SECONDS=86400 bash scripts/cli.sh database migrate --confirm-service-stopped
```
For a run confirmed to have completed relinking but failed while writing canonical
scratch, stop all writers, upgrade and migrate as above, then use:

```bash
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id <notebook-id> --rebuild-only --confirm-service-stopped
```

This bypasses extraction and relinking and reuses existing node vectors (only missing
vectors are filled). Keep model checkpoints by omitting `--fresh`. It restarts the
clustering pass: `concept: wrote clusters` is an unpublished generation until all
types succeed and the generation pointer flips; it is not a per-type resume point.
Matching merge-review/description checkpoints may be reused, but concept scanning,
clustering and cluster writes run again. This direct rebuild does not mark the
previous failed durable extraction job completed. Use the ordinary `kg` recovery
above if relinking was not confirmed complete.

The portable phases `ingest`, `kg`, `index`, `all`, `embed`, `metadata`, `question-index`, `reparse`,
`backfill-source-index`, `backfill-chunk-elements`, and `backfill-images` select SQLite or PostgreSQL from `DATABASE_URL`. Direct PostgreSQL
maintenance is strictly offline: stop the API and every background writer, then append
`--confirm-service-stopped`. The flag records an operator assertion; it does not stop services.
Every phase is a [schema guest](#schema-ownership-only-the-service-and-database-migrate-migrate):
it never migrates or seeds, and a database not at this build's schema — including a SQLite
database the service has never created — is refused with exit status 3 before anything is
opened. Start the service once (or run `database migrate` while it is stopped) first.
A fail-fast database-wide advisory lock prevents overlapping maintenance CLIs. Source, durable and
limited KG-target, metadata, re-extraction, vector, relation, and reverse-index drivers use bounded
keyset pages — including the `index` stage's whole-notebook embedding-matrix load, which reads a
bounded page of vectors per statement instead of one unbounded `SELECT`. Large offline maintenance
runs can still hit the online `POSTGRES_STATEMENT_TIMEOUT_SECONDS` default (`30`, sized for
interactive requests — this is the repository default; the production value in effect is whatever
the deployment configuration sets it to) on the *other* long-running statements in these flows; set a larger value
(e.g. `86400`) in the environment of the maintenance CLI process itself for a large database — the
matrix load is no longer the pipeline's largest single statement, but the rest of the offline
pipeline (and a paged matrix read on a slow disk) still runs under the same per-statement timeout. Online maintenance should
continue through the application/API, and `--dry-run` opens no repository — except for `backfill-images`, whose dry-run is a read-only *database* pass (it reads each source's elements and chunks to report what it could restore) and therefore still needs `--confirm-service-stopped` on PostgreSQL. `vectors-to-blob` is
intentionally SQLite-only because PostgreSQL vectors are already `bytea`; PostgreSQL rejects it
before opening a repository.

Ingest a directory of Markdown (and the occasional PDF) through the existing
pipeline, in two phases: `ingest` (no LLM, fast — chunk Q&A works immediately),
then `kg` (LLM extraction, separately resumable). For a very large run, prefer
`ingest` then `kg` over `all`, and set `MALLOC_ARENA_MAX=2` in the CLI environment to
limit glibc arena fragmentation across many worker threads.

```bash
# 1) parse + chunk + embeddings (no LLM); --notebook-name is required when creating a notebook
PYTHONPATH=backend python scripts/batch_ingest.py ingest --input-dir /path/to/md_dir --notebook-name "My KB"

# 2) validate KG quality on a subset first (extract only the first 50 un-extracted sources)
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id nb-xxxx --limit 50

# 3) extract KG for the whole notebook (idempotent; skips already-extracted; resumable)
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id nb-xxxx

# repair graph-bearing sources whose latest KG run left failed windows
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id nb-xxxx --retry-partial

# or run both phases in one command
PYTHONPATH=backend python scripts/batch_ingest.py all --input-dir /path/to/md_dir --notebook-name "My KB"

# build the scalable-retrieval index for a base-tier notebook (offline; re-run after rebuilding a static base)
PYTHONPATH=backend python scripts/batch_ingest.py index --notebook-id nb-xxxx

# backfill any missing chunk + node vectors (idempotent; requires `chunk_embedding` bound)
PYTHONPATH=backend python scripts/batch_ingest.py embed --notebook-id nb-xxxx

# one-time storage migration: convert legacy JSON-text vectors to float32 BLOB (idempotent, no model call)
PYTHONPATH=backend python scripts/batch_ingest.py vectors-to-blob --notebook-id nb-xxxx
PYTHONPATH=backend python scripts/batch_ingest.py vectors-to-blob --all-notebooks --workers 8

# proactively backfill the source-deletion reverse index (idempotent, no model call)
PYTHONPATH=backend python scripts/batch_ingest.py backfill-source-index --notebook-id nb-xxxx
PYTHONPATH=backend python scripts/batch_ingest.py backfill-source-index --all-notebooks
PYTHONPATH=backend python scripts/batch_ingest.py backfill-source-index --notebook-id nb-xxxx --force

# proactively backfill the element -> chunk reverse index (idempotent, no model call)
PYTHONPATH=backend python scripts/batch_ingest.py backfill-chunk-elements --notebook-id nb-xxxx
PYTHONPATH=backend python scripts/batch_ingest.py backfill-chunk-elements --all-notebooks
PYTHONPATH=backend python scripts/batch_ingest.py backfill-chunk-elements --notebook-id nb-xxxx --force

# surgically restore source images a single-file Markdown import dropped
# (idempotent, no model call; read-only with --dry-run)
PYTHONPATH=backend python scripts/batch_ingest.py backfill-images --notebook-id nb-xxxx \
    --mineru-output /path/to/mineru/output --dry-run
PYTHONPATH=backend python scripts/batch_ingest.py backfill-images --notebook-id nb-xxxx \
    --mineru-output /path/to/mineru/output --mineru-output /path/to/other/output
PYTHONPATH=backend python scripts/batch_ingest.py backfill-images --notebook-id nb-xxxx \
    --mineru-output /path/to/mineru/output --source-id src-xxxx --report /tmp/backfill.jsonl
# resume after an interruption without rescanning what was already done
PYTHONPATH=backend python scripts/batch_ingest.py backfill-images --notebook-id nb-xxxx \
    --mineru-output /path/to/mineru/output --after-id src-last-processed

# backfill missing paper metadata (title/authors/affiliations/venue/year) for a notebook's
# already-parsed academic-paper sources (idempotent; requires `paper_metadata` bound, no embedding call)
PYTHONPATH=backend python scripts/batch_ingest.py metadata --notebook-id nb-xxxx
PYTHONPATH=backend python scripts/batch_ingest.py metadata --notebook-id nb-xxxx --force

# build the optional generated-question → original-chunk index
# (requires rollout mode shadow/on and both model workload bindings)
PYTHONPATH=backend python scripts/batch_ingest.py question-index --notebook-id nb-xxxx
PYTHONPATH=backend python scripts/batch_ingest.py question-index --notebook-id nb-xxxx --force

# fix historically empty sources: re-parse sources missing source_elements (a prior parse that
# never landed) to backfill elements, then re-extract KG
PYTHONPATH=backend python scripts/batch_ingest.py reparse --notebook-id nb-xxxx
```

The `embed` subcommand re-fills only the chunk, element, and KG-node vectors that are *missing* (e.g. after a throttled run left gaps). It requires `--notebook-id` and at least a configured service binding for the `chunk_embedding` workload; element and KG-node vectors are skipped when `source_element_embedding` or `knowledge_object_embedding` is unbound. Being a vector-backfill command, it ignores `--allow-no-embed` and errors out if `chunk_embedding` is unbound.

The `vectors-to-blob` subcommand is a one-time storage migration: embedding vectors used to be stored as JSON text in SQLite, which means loading hundreds of thousands of rows into a matrix (index builds, retrieval cold start) spends most of its time in `json.loads`. New writes are now stored as raw float32 BLOBs (`np.frombuffer` reinterprets them with zero parsing), and every reader already accepts either format — so this command is optional but recommended after upgrading: it re-encodes any pre-existing JSON-text rows across all four embeddings tables (`chunk_embeddings`, `knowledge_embeddings`, `element_embeddings`, `relation_embeddings`) in place, in batched transactions (5,000 rows/commit) with progress printed per table. It does **not** compute new vectors (so it needs no model-service binding) and is idempotent/restartable — re-running it converts nothing further, since it only selects rows SQLite still types as `text`. Use `--notebook-id` to scope it to one library or `--all-notebooks` to convert every notebook in the database. The `json.loads`/re-encode step (the single-core bottleneck at millions-of-rows scale) is parallelized across `--workers` processes (default `min(32, cpu_count())`; `--workers 1` uses no process pool at all) — the main process still owns every DB read/write, so SQLite stays single-writer. If the worker pool crashes it falls back to a serial pass automatically rather than losing the run.

The `backfill-source-index` subcommand proactively populates `knowledge_object_sources`, the reverse-lookup table (`object_id, source_id`) used by source-scoped KG retrieval and when a source is deleted or reparsed. `source_index_backfilled=true` is a completeness certificate; `false` means a historical/imported notebook has not been certified, **not** that the table or graph is empty. New notebooks start certified with an empty index, and every online KG write maintains it transactionally. A certified notebook resolves affected KG objects and source-scoped lexical candidates directly through the index. An uncertified notebook deliberately does **not** pay a whole-notebook lazy-backfill cost inside an interactive request: deletion/reparse uses keyset-paged database-native evidence filters, and narrowed KG search applies an authoritative evidence predicate before its lexical `LIMIT`. Neither path deserializes every object in Python nor mutates the marker, so retrieval cannot silently become empty merely because the certificate is false. These compatibility reads can still scan legacy KG rows; large historical/imported libraries should run this command offline to certify and accelerate them. A default all-selected, non-drifted Ask does not require this certificate because it keeps the normal notebook ANN + lexical candidate path and enforces the frozen ceiling after hydration.

The explicit command remains the offline prebuild and repair path. It makes no model call and is idempotent/restartable. SQLite v42 / PostgreSQL v20 persist one `source_index_backfills` row per notebook. The initial transaction either skips an already completed current marker, resumes a running/failed ledger pinned to the same `kg_mutation_seq`, or clears stale index rows and starts a new generation. Every bounded keyset page commits its `knowledge_object_sources` rows and cursor/counters atomically, so a crash replays at most the uncommitted page instead of the whole notebook. Generation drift records the stable `kg_generation_changed` code, leaves the fast-path marker false, and causes the next invocation to reset from the new generation. The ledger contains no evidence or exception text. Use `--notebook-id` for one notebook or `--all-notebooks` for the whole database; add `--force` only when an operator intentionally needs to discard a completed current ledger and repair/rebuild its index rows. Regardless of index state, online cleanup locks the source row before projection cleanup, caps each affected-object delete statement at 500 ids (a SQL-parameter bound, not a constant-time/background-job guarantee), and fetches/deletes referenced image-asset rows in one database round trip before unlinking their files. The source row in the UI switches to a deleting state immediately and disables its delete action until the request settles; a notebook-scoped tombstone also prevents stale navigation/list responses from restoring the deleted row.

The `backfill-chunk-elements` subcommand populates `chunk_elements`, the element -> chunk reverse index. `chunks.element_ids` stores the forward direction, so answering "which chunks contain this evidence element" used to scan every chunk row of the notebook and JSON-decode each one, once per index generation. After a backfill that becomes an indexed point lookup bounded by the handful of evidence elements one query actually hit. For a notebook read as the **active** one, not having been backfilled keeps the legacy whole-notebook scan with identical results, so there the command is a performance knob — optional, recommended for large libraries. For a notebook that other notebooks **mount as a reference library** it is a functional prerequisite, not a knob: when the KG overlay hits one of that library's knowledge objects, the evidence -> chunk lookup that fetches the passage backing it is allowed to use the indexed point lookup only (the legacy path is a whole-library scan of a library the asking user is typically not a member of, a cost federation must not impose), so an un-backfilled reference library contributes **no passages at all** for that turn — the knowledge object is still cited, its source text is simply absent. Each such turn emits one content-free `kg_source_chunks_peer_unindexed` event carrying `notebook_id` (the asking notebook), `peer_notebook_id` (the reference library that yielded nothing) and `elements` (how many evidence elements went unresolved). Treat a recurring `peer_notebook_id` in that event as the work order: run `backfill-chunk-elements --notebook-id <peer_notebook_id>` against that library, after which the passages appear with no other change. The event never carries source text or query text.

Like `backfill-source-index`, it is an explicit offline operation — never triggered from an interactive request — makes no model call, and is idempotent/restartable. SQLite v46 / PostgreSQL v24 persist one `chunk_element_backfills` row per notebook. The initial transaction either skips an already completed current marker, resumes a running/failed ledger pinned to the same `kg_mutation_seq`, or clears stale rows and starts a new generation. Every bounded keyset page commits its reverse rows and cursor/counters atomically, so a crash replays at most the uncommitted page. Generation drift records the stable `kg_generation_changed` code, leaves the `chunk_elements_indexed` fast-path marker false, and causes the next invocation to reset from the new generation. The ledger contains no chunk text or exception text. New writes need no backfill: every chunk write path a live notebook can reach maintains the reverse rows inside the same transaction as the chunk rows, and deleting a source, reparsing it, or rewriting a knowhow cell removes them through the chunks foreign-key cascade. (Whole-notebook deep copy is exempt: it does not copy `unified_kg_state`, so a copy always reads through the legacy scan.) Use `--notebook-id` for one notebook or `--all-notebooks` for the whole database; add `--force` only to intentionally discard a completed current ledger and rebuild its rows.

Registered cost: the reverse index stores one row per (chunk, element) pair, so it is strictly larger than the chunk table — a source whose chunks average N element ids produces roughly N reverse rows per chunk. Those rows are removed by the `chunks` cascade, which makes deleting or reparsing a source a heavier write than before: the interactive delete transaction now also cascades this side table (indexed by `chunk_id`, so it is a bounded indexed delete per chunk, not a scan). Expect a proportional increase in delete/reparse transaction size and in on-disk footprint for large libraries. The read-side win is per query; this is the write-side price.

The `backfill-images` subcommand surgically restores source images that a single-file Markdown import dropped. A deployment that converted PDFs with offline MinerU and then uploaded only the resulting `.md` has no image elements and no assets at all: the single-file Markdown parse path does not resolve relative image paths, and an alt-less `![](images/<sha>.jpg)` is discarded outright. The MinerU output tree still holds part of the original images, and their file names are content hashes, so they can be matched back by name. The command indexes one or more `--mineru-output` trees (only files directly under an `images/` directory, so `auto`/`ocr`/`txt` method directories all work), walks the notebook's `.md`/`.markdown` sources in keyset pages, aligns each document's lines against its existing elements with a monotone two-pointer walk, and inserts the matched images anchored to the element they physically follow. It makes no model call, recomputes no embedding, touches no KG table, and leaves chunk ids and chunk text byte-for-byte unchanged — a restored image is appended to the tail of its anchor chunk's `element_ids` only. Captions are harvested opportunistically from an adjacent `Figure`/`Table`/`图`/`表` + number line (falling back to the image's alt text); an image without one still displays, because the citation-image path admits any `image` element with a non-empty `metadata.asset_id`.

Alignment is refused rather than guessed at. Element types that no Markdown text line can ever match (`image`, `figure`, `table`, `code_block`) cost the lookahead window nothing, so a run of consecutive tables or captioned images cannot starve it and strand the pointer. Each structural block also advances the pointer as it is scanned — one Markdown or HTML table block, one fenced code block, one captioned stand-alone image each cross exactly one element, with block starts decided by explicit open/close state rather than by what the previous line looked like (two fenced blocks with no blank line between them, or a pipe table immediately followed by an HTML one, are two elements even though the preceding line is of the same kind) — so an image that physically follows a table or a code block anchors on that block rather than on the paragraph before it. Without that the misplacement is silent: coverage stays at 100% while the image lands in the wrong chunk. An alt-less stand-alone image is deliberately not crossed, because the parse path discards it and no element exists to cross. On top of that, two guards decide when an anchor is untrustworthy: a per-image freshness rule skips an image whose anchor has gone stale (too many unmatched text lines since it was matched, reason `anchor_stale`), and a whole-source coverage floor skips every candidate in a document whose alignment coverage fell below it (reason `alignment_drifted`). Both show up per source in the `--dry-run` output and in `--report`. Hand-written Markdown with hard-wrapped paragraphs (one paragraph spanning several lines) can trip the coverage floor and be skipped whole; that is the safe direction — the target corpus is MinerU output, whose paragraphs are single lines — and it is visible rather than silent. Only genuine image blocks are restored. Owning a whole line is necessary but not sufficient: images inside list items, table cells or the middle of a paragraph are skipped, and so are lines that only look stand-alone — inside an HTML table block, indented four columns or more (indented code, list and paragraph continuations all parse without an image element), or carrying two images at once. All of them report `inline_image_skipped`. This matches the online Markdown rule that keeps only alt text and stores no asset, and it matters because image syntax inside a table or code block is usually a literal example rather than a picture. The `Markdown image N` ordinal counts only those genuine blocks too, so an inline reference no longer inflates the label of a restored stand-alone image. That same rule is why line normalisation folds image syntax down to its **alt text** rather than deleting it outright: the parse path leaves an inline image's alt in the element body, so erasing it would stop that line from ever matching its own element — one such line can push a short document under the coverage floor and get the whole source skipped. Source files are opened through the product-wide path convention (absolute paths as-is, relative ones resolved against the repository root), so a historical `file_path` stored relative still reads no matter which working directory the command is launched from. Element ids under one anchor are fixed-width (`-gNNN`), so an anchor that would need a 1000th image skips it (`anchor_suffix_exhausted`) rather than minting an id that sorts out of order — `MINERU_MAX_IMAGES_PER_SOURCE` is a shared, unbounded deployment setting that the online parse path uses too, and it is deliberately not narrowed for this command's sake.

It is an explicit offline operation — never triggered from an interactive request — and idempotent: a restored element records the original `src`, so a rerun after recovering more of the output tree adds only the newly found images and rewrites nothing. Restarting after an interruption is therefore safe, but without `--after-id` it rescans every source from the beginning; pass the last source id of the previous run as a keyset start to skip that stretch. New elements are written with the source's existing element-batch `created_at`, which keeps both the source-detail reading order (`created_at`, then the element index -- see [Sources past 9 999 elements](#sources-past-9-999-elements-derived-data-built-out-of-order)) and the command-catalog source generation stable; `sources.updated_at` advances in the same write transaction, together with the `chunk_elements` reverse rows. `chunked_at` is deliberately not cleared, so these sources are not re-flagged for reparse. Per-source image count and per-image byte ceilings reuse the deployment's existing `MINERU_MAX_IMAGES_PER_SOURCE` / `MINERU_MAX_IMAGE_BYTES` settings — insertions and in-place enrichments spend one shared per-source budget whose denominator is the existing image elements that already carry an asset, and either path reports `per_source_cap` once it is exhausted, and `MINERU_RETURN_IMAGES=false` refuses the run outright — as does an empty image index (every `--mineru-output` missing, or no file found under any `images/` directory), because running on with an empty index produces a normal-looking full pass in which every image is reported as not found. `--dry-run` is a read-only database pass that prints one line per source — coverage, candidates (split into new insertions and in-place enrichments), anchor failures, missing images and caption hits — and writes nothing; `--source-id` restricts the run to one source for a pilot (a miss prints which of the two reasons applies: not in this notebook, or not a Markdown source); `--limit` caps how many candidate sources are processed; `--report <path.jsonl>` appends per-source counts and stable reason codes only (never image bytes or document text), creating the parent directory if needed. Only PostgreSQL has a stopped-service preflight (`--confirm-service-stopped` is enforced before the repository is constructed); on SQLite this command can therefore run alongside a live service. Each source's write transaction opens with a compare-and-swap for exactly that reason: it re-reads the element generation signal (`COUNT` plus `MAX(created_at)`), every target chunk's current `element_ids`, and — for each in-place enrichment — that the target element's `asset_id` is still empty, aborting the whole transaction if any of the three has moved since the plan was made. That third check is written as an atomic conditional `UPDATE` judged by its affected-row count, not as a read followed by a write: PostgreSQL runs at READ COMMITTED and a bare `SELECT` takes no row lock, so two concurrent runs would both observe an empty `asset_id`, both pass, and the later commit would overwrite the earlier one. The third check is load-bearing on its own: a metadata-only enrichment changes neither the element generation nor any chunk, so two concurrent runs would otherwise both pass the first two checks and the second would overwrite the `asset_id` the first just wrote, stranding that asset row with no element referencing it and no reclaim path (reclaim only covers ids the current call minted). Without it a reparse landing between plan and apply would write the stale snapshot's `element_ids` back over the regenerated chunk and anchor images to element ids that no longer exist — silently, in all three cases. A source that loses the CAS is reported as `concurrent_change`, its pass assets are swept, and the run continues; it is counted separately from failures and does not affect the exit code, because the remedy is simply to run the command again. A run that had any genuinely failed source exits non-zero. A source whose write transaction fails is isolated and reported as failed, and the assets written for it in that pass — rows and files — are rolled back, because the orphan-asset sweeper deliberately never reclaims rows carrying a `source_id`. Each call also reclaims its own orphans on the way out, on both the success and the failure path, and reports the count as `orphan_assets_removed`. The rule is that it deletes only asset ids **it minted itself** and that no committed element references. That closes the one window this command can leak through — `save_source_image` commits the `notebook_assets` row *before* writing the file, so a disk-write failure raises without handing the caller a return value; the id is therefore captured by a callback the instant the row is committed. It is deliberately **not** any kind of set difference over the source's asset rows: on SQLite this command can run beside a live service, and the online parse path stores assets *before* it swaps elements, so a row appearing mid-run may well be legitimate data a concurrent reparse just created (the CAS covers elements and chunks, not assets). File names cannot tell them apart either — the online MinerU path stores `Path(img_path).name`, i.e. the very same `<sha>.jpg` shape. Deep copies made before the copy learned to remap image assets are a second reason: those copies minted fresh `notebook_assets` ids without remapping `source_elements.metadata.asset_id`, so in such a copy every source-image asset row looks unreferenced (copies made since point their image elements at the copy's own asset rows). Residue from earlier passes — a hard kill inside that window — therefore still needs manual cleanup: rows in `notebook_assets` whose `source_id` is non-empty and which no `source_elements.metadata->>'asset_id'` points at, deleted together with their files under `<storage>/assets/<notebook_id>/`, and only in a notebook that is not a deep copy. A rerun rebuilds rather than reuses such an asset, so leaving them costs disk, not correctness.

The command does modify existing element rows in exactly one, registered way. The parse path does produce an `image` element for a *captioned* relative-path image (`![图 1 架构](images/a.jpg)`), recording `metadata.src` but no `asset_id` — that row is not in the "already restored" set, whose predicate is a non-empty `asset_id`. Inserting for it would create a second element for the same image. Instead the command enriches in place: after storing the asset it updates only that element's `metadata` to add `asset_id`, leaving `text`, `id` and `created_at` untouched, and appends the element to its anchor chunk only if it is not already in one. These are counted separately from insertions (`enriched` / `candidates_enrich`), and their captions count towards `captions` just as a restored image's does — the caption is read from the element itself, since enrichment never rewrites `text`. When several existing elements share one `src`, only the first by id order is enriched. Enrichment is **not** subject to the alignment guards: it finds its target by exact `src` equality and, when that element is in no chunk, walks back along element id order to the nearest chunked predecessor, so it never consults the Markdown alignment. That matters because a picture-only document has no text lines at all and therefore a coverage of 0 by construction — gating enrichment on coverage would mean those sources could never be repaired, which is exactly the population this command exists for. The coverage floor and the anchor-freshness rule apply to new insertions only.

Registered deviation: the standard chunking pipeline skips image elements that have neither caption nor description, while this command appends them to a chunk anyway. That is a deliberate, one-off exception for historical-data repair; its warrant is the physical adjacency between the image reference and that passage in the Markdown (the original PDF's layout order), not the "this image carries retrievable text of its own" rule chunking relies on.

The `metadata` subcommand backfills paper metadata (title, authors, affiliations, venue, year) for a notebook's sources that don't have it yet — useful for a library ingested before paper-metadata extraction existed, or after upgrading the extraction prompt/schema and wanting a refresh. It only targets sources that have already been parsed and look like an academic paper (empty or `academic_paper` doc type); it reads text from the already-stored parsed elements, so the original PDF doesn't need to still be on disk. It requires `--notebook-id` (this subcommand never creates a notebook) and a configured service binding for the `paper_metadata` workload; it errors out rather than silently skipping when that workload is unbound, and needs no embedding workload. It's idempotent and restartable: sources that already have a metadata row are skipped on a re-run; pass `--force` to re-extract everything in scope regardless (e.g. after a prompt/validation upgrade). Progress prints one line per completed source (`[meta <done>] <source-id> <status>`) followed by a final JSON summary of status counts.

The `question-index` subcommand is the only builder for the optional generated-question recall supplement. It requires `--notebook-id`, `GENERATED_QUESTION_INDEX_MODE=shadow|on`, and configured `chunk_question_generation` plus `chunk_embedding` workloads. It keyset-pages original chunks, generates bounded answerable questions, embeds each question independently, and atomically replaces that chunk's question rows plus completion marker. A successful empty result is marked complete so a rerun does not spend the model call again; failed chunks remain retryable. By default already completed chunks are skipped; `--force` deliberately regenerates them after a prompt/model change. Each stored row points to its original chunk, and online retrieval hydrates only that original text/evidence. Begin with `shadow`, inspect counts-only `chunk_question_index_query` events, and use `on` only after paired A/B shows value. Exact rollout rails are documented only in the product/API reference.
Its completion summary counts all persistently processed chunks in `indexed_chunks`, including successful empty/skipped results, and reports the subset with at least one stored question separately as `question_bearing_chunks`.

The `reparse` subcommand fixes a class of historical leftover: sources that were created and whose `parse_status` looks advanced, yet have no `source_elements` (a prior parse that was interrupted or never landed). KG extraction has a zero-LLM grounding check — every node the LLM emits must bind its quoted evidence back to one of the source's elements, or it is dropped; a source with no elements has *all* of its extracted nodes discarded, so `knowledge_objects` never grows (the extraction is wasted) and re-extracting directly never recovers it. Older `all` resume logic used "has KG?" as a proxy for "has been parsed?", routing these element-less sources straight to extraction — exactly this trap (that split is now fixed, so fresh imports no longer hit it). This command re-runs `process_source` (parse → generate elements) for every source in the notebook missing `source_elements`, then does one KG rebuild; sources that already have elements are skipped (idempotent, restartable). `--limit N` processes only the first N; `--no-rebuild` skips the closing clustering (batched runs). Requires `--notebook-id`.

`kg --retry-partial` repairs a different state: the source still has graph objects, but its latest KG extraction record reports `windows_failed>0`. Normal incremental `kg` intentionally treats a completed graph-bearing source as covered, so it does not revisit these rows. The explicit repair flag adds them to the normal missing-KG target set. For each partial source, the existing objects and relations remain readable while model windows run. If any retry window fails or the replacement is empty, the batch counts that attempt as failed/incomplete and the old graph remains untouched; only a non-empty, zero-failed-window result transactionally replaces that source's graph. `--limit N` bounds the combined missing + partial target set, `--no-rebuild` supports batching, and the final rebuild/index flow is unchanged. This is not a parser repair; sources without `source_elements` still require `reparse`.

**Interrupting a `kg` run, and the one-analysis-per-library guard.** A notebook may have only one analysis task in progress at a time (a partial unique index on the durable task table). A run that ends cleanly — success, model failure, Ctrl-C, or `kill` (SIGTERM) — settles its task row, so re-running the same command simply continues with what is left. Every `kg` extraction shape, including `--limit` and `--retry-partial`, stops in-flight model windows cooperatively and then waits for extraction or finalizer executors to return before releasing the library, so the command may take up to one model timeout to exit. The first SIGINT/SIGTERM/SIGHUP starts that cleanup; repeats are temporarily absorbed until the original handlers are restored, so they cannot break executor shutdown and leave old writers alive after the durable guard is released. What cleanup will not do is keep spending model budget on the remaining queue; the library then shows the analysis as interrupted, with everything already extracted kept. `nohup` runs are unaffected: an already-ignored SIGHUP stays ignored, so a dropped SSH session does not kill the batch. Non-durable pooled phases (`all`, `reparse`, `ingest`, and `metadata`) retain their existing signal behavior; on Ctrl-C/SystemExit they cancel queued work and drain every accepted task before releasing the offline lock and repository.

Only an uncatchable end (`kill -9`, OOM kill, power loss, host reboot) can leave the task row stuck in progress. The offline command deliberately does not clear it — it cannot tell whether that row belongs to a backend that is still running — so it reports the existing task (stage, completed/total, last update) and exits with status 2 instead of a database error. If the last-update timestamp has been frozen for a long time, the row is leftover: **restarting the backend clears it** (startup recovery settles every task left in progress by a previous process, along with stranded parses and projections). If instead it is genuinely running (another `batch_ingest` process, or an analysis started from the web UI), wait for it and re-run.

**MRL truncation quality spike (`app.eval.mrl_truncation`).** Answers "how much retrieval quality do we lose if we truncate stored embeddings to their first 1024/2048 dimensions (+ re-normalize)?" — the gate for both shrinking in-process vector memory (~4× at 4096→1024) and for pgvector HNSW indexing (which caps at 2000/4000 dims). Read-only, streams the DB in blocks (bounded memory on million-row tables), and always prints the per-table embedding row counts for the notebook first. It reads SQLite only (`--db` takes a SQLite path, defaulting to `Settings.sqlite_path`); a PostgreSQL deployment cannot point it at its `DATABASE_URL` and must run the quality check on a representative SQLite copy instead.

```bash
# neighbor-preservation mode (default): zero API calls, works on any notebook —
# samples stored vectors as queries and compares full-dim vs truncated top-K rankings
( cd backend && python -m app.eval.mrl_truncation )                          # auto-picks the biggest notebook
( cd backend && python -m app.eval.mrl_truncation --notebook nb-xxxx --tables knowledge,chunk,relation --dims 2048,1024 )
# very large tables (e.g. millions of relation rows): subsample the corpus side too —
# rankings are compared within the same subsample, so the full-vs-truncated relative
# comparison stays valid (slightly optimistic on sparse subsets; re-run full for borderline calls)
( cd backend && python -m app.eval.mrl_truncation --tables relation --sample-rows 50000 )

# gold mode (needs the `chunk_embedding` workload bound; embeds each question once at native dim):
# recall@12 / MRR relative degradation per truncation tier against the committed gold set
( cd backend && python -m app.eval.mrl_truncation --gold app/eval/recall_gold.yaml --notebook nb-b37185f4ae )
```

Decision thresholds (from the pgvector migration review spec): 2048 passes if recall@12 drops ≤1pt with top-10 overlap ≥0.9 (→ `halfvec 2048`); 1024 passes if the drop is ≤3pt (→ `vector 1024`); a drop >5pt fails the tier. Paste the full output back for a verdict.

**Large base KGs (10^5–10^6 objects).** The final unified clustering streams (bounded by the number of unique normalized concept names, not the total object count), so `kg` scales without materializing all vectors. For a very large corpus you can extract in batches and cluster once at the end:

```bash
# extract in chunks across runs without the (expensive) final clustering
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id nb-xxxx --limit 1000 --no-rebuild   # repeat as needed
# then cluster + (re)build the scale index once, no extraction
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id nb-xxxx --rebuild-only
```

`--limit` bounds only how many sources are *extracted* this run; the final clustering always covers the whole notebook. After a `kg` rebuild on a large notebook (see `SCALE_INDEX_AUTO_ENABLED` above) the scalable-retrieval index is rebuilt automatically (so it never goes stale). `KG_CLUSTER_REP_ANN_MAX` (default 2,000,000) caps the rep-ANN size — above it the index is built in shards with a warning (never silently truncated).

All `kg` extraction variants use the same durable, notebook-scoped job as the page Analyze action: model probing, one-running-job enforcement, circuit breaking, progress, and interrupt draining are shared. `--limit` is applied while walking bounded raw-source keyset pages, so a sparse PostgreSQL library does not scan until it has accumulated a full eligible page. Batch-only node-vector backfill runs before unified clustering, and clustering plus conditional scale-index rebuild must finish before the durable job is marked successful. The page's continue action includes partial completed runs automatically; CLI operators opt in with `--retry-partial`. Both keep the old graph readable until a complete replacement commits.

**Batch concurrency.** `--workers` controls source/document jobs only and falls back to `KG_JOB_CONCURRENCY`. An explicit value is applied before repository construction, so the process-owned KG business scheduler used by `kg`/`all`/`reparse` receives it. It also dispatches file parsing in `ingest`; in `vectors-to-blob`, it instead selects the parse/re-encode process-pool size (default `min(32, cpu_count())`; `1` disables that pool).

Every model call made by `all`, `kg`, `reparse`, `metadata`, `ingest`, or `embed` goes through the same system model-service scheduler as online requests. The service bound to each workload supplies its sole model-capacity setting, `max_concurrency`; there are no batch CLI overrides for model concurrency, and increasing `--workers` never multiplies that service limit. If a throttled run leaves vectors missing, repair them later with the `embed` subcommand.

For a larger source pipeline whose model capacity is already declared in the deployment TOML:

```bash
PYTHONPATH=backend python scripts/batch_ingest.py reparse \
  --notebook-id nb-xxxx \
  --workers 32 \
  --pool-report-interval 5
```

- `--pool-report-interval` — in the `all`, `kg`, and `reparse` phases, print producer/source business-pool utilization every N seconds (default 15; `0` disables it). This is not the model-capacity authority; inspect the read-only Model Services status for per-service running/queued counts, health, and breaker state.

Options: `--owner` (notebook owner username, case-insensitive; defaults to the admin user), `--workers` (source-pipeline concurrency = `KG_JOB_CONCURRENCY`; in `vectors-to-blob`, parse/encode process-pool size, default `min(32, cpu_count())`, `1` = no pool), `--limit` (kg extraction subset — clustering still covers the whole notebook), `--retry-partial` (`kg` only: safely retry graph-bearing sources whose latest run has failed windows), `--no-rebuild` / `--rebuild-only` (split extraction from the final clustering for batched large builds), `--fresh` (clears the rebuild checkpoint to force a full re-run of merge-review adjudication; use when you changed the KG model/thresholds but the data is unchanged — implies a forced rebuild, and also applies to the `all` phase's final clustering. It does not rewrite concept descriptions: the description stage still reads the published descriptions and reuses every one whose name-and-quotes signature is unchanged, without calling the model; to rewrite them all after changing the description model or prompt, use `kg rewrite-descriptions` — see "Rewriting concept descriptions after a description model or prompt change"), `--allow-no-embed` (explicitly allow running when `chunk_embedding` is unbound; refused by default, never silent; ignored by the `embed` subcommand), `--pool-report-interval` (seconds between producer/source business-pool reports in `all`/`kg`/`reparse`; default 15, `0` off), `--all-notebooks` (`vectors-to-blob` / `backfill-source-index` / `backfill-chunk-elements` only: act on every notebook instead of one), `--force` (`metadata`, `question-index`, `backfill-source-index`, `backfill-chunk-elements`, or `backfill-source-facts`: intentionally rebuild completed state), `--mineru-output` / `--source-id` / `--after-id` / `--report` (`backfill-images` only: repeatable MinerU output roots, a single-source pilot restriction, a keyset resume point, and a per-source JSONL detail file carrying counts and stable reason codes only), `--dry-run` (scan & estimate only; for `backfill-images` this is a read-only database pass rather than an input-directory preview). The `embed` subcommand backfills only missing chunk + element + node vectors and requires `--notebook-id`. The `vectors-to-blob` subcommand migrates legacy JSON-text vectors to BLOB and requires `--notebook-id` or `--all-notebooks`. The `backfill-source-index` subcommand proactively builds the source-deletion reverse index and requires `--notebook-id` or `--all-notebooks`. The `backfill-chunk-elements` subcommand proactively builds the element -> chunk reverse index and has the same requirement. The `backfill-images` subcommand surgically restores dropped Markdown source images and requires `--notebook-id` plus at least one `--mineru-output` tree. The `metadata` subcommand backfills paper metadata (title/authors/venue/year) for already-parsed academic-paper sources and requires `--notebook-id` plus a `paper_metadata` binding. The `question-index` subcommand requires one notebook, an explicit rollout mode, and both generated-question model bindings.

Prereqs: point `MODEL_SERVICES_CONFIG` at the deployment TOML, bind the workloads required by the selected phase (notably `chunk_embedding`, `source_element_embedding`, `knowledge_object_embedding`, `kg_extract`, `paper_metadata`, and optional `chunk_question_generation`), and place only the referenced secrets in `.env`. If `chunk_embedding` is unbound, the CLI **refuses to run by default** — pass `--allow-no-embed` to import without vectors, never silently; phases whose required chat workload is unbound fail clearly. A re-run resumes from **database state**, not a progress file: `ingest` checks content hashes, `kg` checks the latest extraction run, and `embed` checks vector rows. Because a hash is stored before parsing completes, repair interrupted sources without elements using `reparse`. `<storage>/batch_ingest/<notebook>.jsonl` is a write-only run log.

After SSO linking an account's `username` is the employee number, so the shared `--owner` resolver needs only that username (case-insensitive). An ambiguous match is rejected instead of choosing an account. This also applies to retrieval replay.

### Offline / off-host scale builds (`scripts/build_scale_index.py`)

`batch_ingest.py index` above is the **stopped-service** channel (a
database-wide advisory lock behind `--confirm-service-stopped`). This script is
the other one: it runs **beside a live service**, takes the per-notebook
cross-process build claim, stages artifacts in a claim-unique
`.tmp-<claim_token>` directory and renames them into place, and the serving
process picks the new generation up through its existing per-request probing —
**no restart** (a rename publishes a new inode, so the manifest's disk
signature necessarily changes). The motivation is large libraries: a
490k-object notebook once exhausted a 64GB machine, the scale index is ~5GB
resident, and a build takes hours. Moving those hours to another machine is
the only way to keep the serving deployment unaffected.

**PostgreSQL only.** A SQLite deployment is refused outright (exit code 2):
single-process by construction, it has no cross-process claim to take in the
first place, so an offline builder could never be excluded from the serving
process here.

Exit codes: `0` success; `1` attempted and failed (the claim is held elsewhere,
the build failed, the pre-swap or post-swap identity re-verification found a
mismatch or could not even complete, a swap was refused because the on-disk
`live`/`.old` shape looked unsafe to touch automatically — see "`.old` /
`.tmp-<claim_token>` leftovers" below — the latter two roll the publish back
before returning it where a publish had already happened, see "Ctrl-C"
below); `2` refused before touching anything (SQLite, unknown notebook,
migration-ledger drift, package validation); `130` Ctrl-C, including a Ctrl-C
that landed on the post-swap identity read itself (rolled back first, then
re-raised — see "Ctrl-C" below). The database URL is read from
the environment and **never printed**; receipts are content-free (notebook
ids, fixed artifact file
names, sizes, counts, versions).

#### Same-host, online

Run with the **production `.env`** — the storage root, embedding dimension and
published indexing pipeline all have to match the running service:

```bash
# Read-only: manifest summary, the three artifact roots with sizes, whether the
# artifact matches the database version, .tmp-<token>/.old leftovers, and who
# holds the claim right now (probe = non-blocking try + immediate release)
PYTHONPATH=backend python scripts/build_scale_index.py inspect --notebook nb-xxx
```

Online checkup and visualization status inspect metadata only; they do not load
graph arrays or ANN handles. For an explicit full main-index load, run
`bash scripts/cli.sh scale inspect --notebook nb-xxx --deep`. Reserve enough
additional memory for the graph arrays and the entire main ANN: this operation
can take tens of seconds on a large library. The receipt adds
`deep_index_corrupt`; optional chunk/relation ANN binaries are not deep-checked.
This checks loadability and main ANN entry counts, not a cryptographic checksum.

**`version_matches_database: false` right after rolling out batch-3-W1 PR-2
(unified_kg_state.kg_reset_epoch):** if a notebook's KG has EVER been cleared
via `delete_notebook_kg` before this rollout (the full re-extract endpoint,
`POST /api/notebooks/{id}/kg/rebuild`, already reaches it today — see
[product/API reference's KG extraction trigger section](./product-and-api.md#kg-extraction-trigger)),
its `kg_reset_epoch` is `>= 1`, so its on-disk manifest's `version`
list (written before the column existed) is now legitimately a byte
different from a freshly computed one, and `inspect` reports
`version_matches_database: false` for it. **This is correct, not
corruption** — the KG really was reset since that manifest was written, so
the artifact really is stale. It self-heals after one rebuild/fold and never
recurs for that notebook (nothing thereafter can make the epoch decrease). A
notebook that was never cleared is unaffected — its version list is
byte-identical to before the rollout, so it does not appear as stale.

```bash
# Full rebuild (default) / delta fold
PYTHONPATH=backend python scripts/build_scale_index.py build --notebook nb-xxx
PYTHONPATH=backend python scripts/build_scale_index.py build --notebook nb-xxx --fold
```

`--statement-timeout-seconds` (default `86400`) is a **global** option and must
precede the subcommand:

```bash
PYTHONPATH=backend python scripts/build_scale_index.py \
  --statement-timeout-seconds 43200 build --notebook nb-xxx
```

The online default `POSTGRES_STATEMENT_TIMEOUT_SECONDS=30` is sized for
interactive requests and would kill a multi-hour build. `30` is the repository
default; the production value in effect is whatever the deployment configuration
sets it to. The value is written
into settings **before the repository is composed**: the pool's
configure/reset callbacks issue `RESET ALL`, so a `SET statement_timeout` on a
borrowed connection is wiped — a classic false completion.

#### Off-host in three steps: build → scp → import

```bash
# 1) Build host (reads the production database; artifacts land in ITS storage)
PYTHONPATH=backend python scripts/build_scale_index.py build  --notebook nb-xxx
PYTHONPATH=backend python scripts/build_scale_index.py export --notebook nb-xxx --to /data/nb-xxx-pack

# 2) Ship it (--to must be absent or empty; one subdirectory per artifact root)
rsync -a /data/nb-xxx-pack/ prod:/data/nb-xxx-pack/

# 3) Production host (validate → stage each root in its own .tmp-<token> → atomic renames)
PYTHONPATH=backend python scripts/build_scale_index.py import --notebook nb-xxx --from /data/nb-xxx-pack
```

`export` **also takes the claim** — and re-verifies it after every copied
root: a multi-GB `copytree` can outlive the lock session, and once the claim
is gone another builder can legally swap a root mid-walk. A loss removes the
partial package and fails loudly (the live tree is untouched) instead of
reporting a mixed-generation package as success. A swap is two renames, and a
`copytree` landing between them collects a set that mixes two generations. The companion
root (`kg_index_partitions`) is rebuilt *after* the main swap, so a "new main,
old companion" window exists by design. Export therefore verifies that the
companion's `parent_version` equals the main manifest's `version` **and that
their build ids agree** (see "Generation pairing" below) and refuses
otherwise. A present companion with no readable `manifest.json`, or a live
`kg_viz` the serving-side loader reads as "no viz", refuses the same way:
copying either verbatim would produce a package this CLI's own `import`
validation necessarily rejects. Once every root is copied (and re-verified),
`export` reads every copied file one more time to build `transfer_manifest.json`
— a full SHA-256 and byte count per file, written at the package's top level
(never inside a root, so `import` never copies it into a live artifact
directory) — see "What must be pinned across the two machines" below. That
hashing pass runs **after the claim is released**: the package bytes are
already independent of the live tree, so a multi-GB re-read no longer blocks
online builds, folds or imports; a failure during it removes everything this
run wrote, same as a copy failure.

The serving process's standalone **viz** rebuild takes that same per-notebook
claim — for the whole of its build *and* its publish — and writes `kg_viz`
through the same staging + atomic swap every other root uses. Before this it
wrote the live directory directly with only a process-local marker for
company, so `export` could copy a viz root mid-write and `import` could rename
or retire one out from under the writer. A viz rebuild that cannot take the
claim gives way instead of waiting: the artifact is advisory and the next
graph-view open triggers it again, so a CLI run holding the claim is never
delayed by one. A CLI run that arrives while a viz rebuild holds it gets the
ordinary "held by somebody else" refusal (exit `1`) and can be retried
immediately — a viz publish is seconds, not hours. SQLite deployments have no
cross-process claim at all, and this CLI refuses them outright, so the viz
rebuild behaves there exactly as it always has.

**Generation pairing is per *build*, not per version.** Every build — a full
rebuild, a fold, or this CLI's own `build` — stamps its main manifest with a
unique `build_id` and copies that value onto the companion root manifest and
every per-source manifest it publishes in the same pass, as
`parent_build_id`. The serving reader, `import`'s package validation,
`export`'s live-tree check and the cheap readiness probe behind
`prepare_selected_source_graph.py` all require **both** to match: same
`version` *and* same build id. Republishing the same version is a supported
operation, so the version by itself cannot tell two builds apart — an
`import` interrupted after the companion rename but before the main one
leaves a *new* companion beside an *old* main index with both versions equal,
and an online rebuild that loses its claim after the main swap leaves the
mirror image. Such a pair now fails to match and degrades to "no companion",
which is the intended fail-soft; before the build id it was accepted and
served as one generation.

Roots written before this key existed carry no id on one or both sides. Those
keep pairing on `version` alone, so nothing already on disk becomes
unreadable after an upgrade — with one residual worth knowing during a
rollout: such a pair still has the old same-version blind spot until a single
rebuild or fold republishes both roots and stamps them. There is nothing to
migrate; the next ordinary index build closes it.

`import` publishes in the order **companion → viz → main index**: any failure
mid-sequence leaves the *live* main index on its previous generation, and the
companion's generation gate makes an unpaired companion unreadable
(degrading to "no companion") rather than describing a different generation.
Copying — the slow, failure-prone half — happens entirely inside a
claim-unique `.tmp-<token>` staging directory (see below); the live tree is
untouched until the final renames. `import` requires the package to carry
`export`'s transfer manifest and, once every root finishes staging, reads
every staged file one more time and checks it against that manifest — full
byte count and SHA-256, not just the cheap `.npy`/`.npz` header checks above
— before any rename; any mismatch (a missing or unlisted file, wrong size,
wrong hash) fails the run, discards this run's staged copies, and leaves the
live tree untouched. This is what catches a transfer that truncates a file's
payload after an intact header, or corrupts `ann.bin` (which has no header at
all) without changing its size.

An optional root (`kg_viz` or the companion — never the main index, whose
absence is refused outright) that the **package omits** is not simply left
alone if a live directory from an earlier generation is still there: that
root's publish for this generation is **empty** — it is *retired*, in the
same companion → viz → main position, by renaming it to `.old` and cleaning
that up once the generation stands, exactly like a real swap with no
replacement tree. Without this, a same-version republish whose package
carries no companion would leave the *old* companion's `parent_version` still
matching (the version number did not change) and its stat signature
unchanged, so a reader keeps pairing it with the new main index even though
this import never vouched for it — the exact "companion describing a
different generation" the publish order above exists to prevent, reached
here from the omission side instead of a mid-sequence failure. The build id
refuses that pair as well whenever both roots carry one, but retirement is
still what runs: it also covers legacy roots that carry no id, and a retired
generation's tree has no business sitting beside a live index either way. A
root absent
from **both** the package and the live tree is unaffected: that is still the
ordinary "no companion" shape and stays skipped.

A package entry present under `kg_viz` or the companion name but that is a
**regular file, not a directory** — or a **dangling symlink**, whose target a
plain existence check follows and misses — a corrupted transfer, for example —
is never read as an omission either: `import` refuses the whole package before
any staging begins, rather than silently retiring a healthy live root for it.

The retirement rename shares `swap_staging_directory`'s stale-`.old`
self-heal (see "`.old` / `.tmp-<claim_token>` leftovers" below): if an
earlier interrupted cleanup left both a populated live directory and a
leftover `.old` beside it, retiring that root clears the stale `.old` first,
then renames `live` onto a fresh one — the same recovery a real swap already
gets, so this shape needs no manual cleanup here either.

Every step of `import` that touches the disk destructively re-verifies the
claim in the instant before it does — each swap, the retirement above, each
root's rollback, and each root's `.old` cleanup — and a refusal renames and
deletes nothing. What a lost claim *means* differs by step, so it is reported
differently:

- **during a swap or a retirement** — nothing further is published. The roots
  this run already published stay as they are: rolling them back is exactly
  as destructive as publishing them was, and that rollback re-verifies the
  same dead claim and stops as well. The command prints, for every such root,
  its live / `.old` / staging paths and the exact `mv` that restores it, then
  exits `1`.
- **during a rollback** — the walk stops where it is. Roots already reverted
  are back on the previous generation; the rest are still exactly as this run
  published them, and each of those is printed with its own recovery `mv`.
  Exit `1`. If the rollback was running because a Ctrl-C hit the post-swap
  identity read, the message names both causes. A **filesystem error** inside
  one root's rollback renames stops the walk the same way — except that root
  can no longer be assumed to hold either shape, so it is reported with the
  observed presence of each of its paths and the end state a manual recovery
  should reach, instead of a single `mv`.
- **during the final `.old` cleanup** — the import itself SUCCEEDED. Every
  root is live, identity-verified and correct; only the deletion of the
  previous generation stopped, because after a lost claim a `.old` may be a
  second builder's own rollback copy. The residue is a leftover `.old` on the
  named roots — the shape "leftovers" below already covers (`rm -rf`, not
  `mv`, since `live` holds the new generation). The command still exits `1`
  so that leftover is never mistaken for a clean run.

In all three cases: run `inspect` and confirm no other builder owns the
notebook (`build_claim: free`) before touching anything by hand.

The import claim does not block an indexing-pipeline switch from publishing a
new identity, because a plugin activation is a different mechanism entirely —
so the identity this package was validated against is re-read twice more:
once right before the renames begin (catches a switch that lands during the
staging copy) and once more right after the main index is live (catches a
switch that lands *during* the renames themselves, which the first re-read
cannot see). If the FIRST re-read cannot itself *complete* — a Ctrl-C or a
transient database error, not a drift it finds — nothing has been published
yet, so no rollback is needed: a non-Ctrl-C failure there becomes the usual
`ScaleBuildCliFailure` and exits `1`, and the three already-staged roots are
kept on disk for inspection exactly as-is (unlike a plain staging failure,
e.g. a copy error, which discards them) — re-run `import` directly, no need
to re-export. A Ctrl-C there is still treated as the ordinary "interrupt
during staging" case above: it deletes this run's own staged
`.tmp-<claim_token>` and exits `130`. A drift on the second re-read means this run's own publish is
what fell out of date; it is rolled back — every root that was published,
in reverse order, back to exactly its previous state — before `import`
refuses. The same rollback fires if that second re-read cannot even
*complete* — a Ctrl-C or a transient database error while reading it —
because a publish this check was unable to clear is worse than refusing
after the fact: a Ctrl-C there re-raises once the rollback finishes and this
exits `130` like any other interrupted run, and any other failure becomes
the usual `1`. Nothing on the live tree is left changed in any of these
cases, and the staged package is left on disk for inspection every time.
Re-export against a current checkout (or simply retry) and re-run.

#### Ctrl-C: what is masked, and what a build's Ctrl-C leaves behind

`SIGINT` is masked across **only the two renames** of every swap — `build`'s
and `fold`'s as well as `import`'s, because the masking lives in the publish
primitive itself, not in one subcommand. A Ctrl-C between `live → .old` and
`tmp → live` would otherwise leave the notebook with no live index at all: the
one data-losing window in this channel. The signal is *deferred*, not
ignored; the two renames take milliseconds and the interrupt is honoured the
instant they complete. Deleting the *previous* generation once it is safely
in `.old` is **not** masked: the new generation is already live at that
point, so a Ctrl-C landing during that (potentially multi-GB, tens-of-seconds)
cleanup is honoured immediately instead of being held for as long as the
deletion takes — a leftover `.old` from an interrupted cleanup is exactly the
shape the leftovers section below already covers.

The swap primitive also clears a *stale* `.old` — cruft an EARLIER swap's own
cleanup left behind, not this swap's — before it does anything else, and that
pre-clean is likewise **not** masked: `live` is confirmed present first (see
"leftovers" below for the one shape where it refuses instead of deleting), so
deleting a confirmed-stale `.old` here cannot leave the notebook without a
live index either, and a Ctrl-C landing during that delete is honoured right
away.

What each command does with the interrupt differs, because only `import`
holds the claim for its whole run (build/fold's claim lives and dies inside
the ordinary facade path — see the leftovers section below):

- **`import`** — if every root was published before the deferred interrupt took
  effect, nothing was abandoned: the command says so and exits `0` with its
  ordinary receipt. An interrupt during the *staging* copies removes this run's
  own `.tmp-<claim_token>` directories (the claim it holds the whole time names
  them precisely) and exits `130` — including a first-time import, whose
  "staging present, live absent" shape is normal copying, not a half publish;
  only `.old` counts as publish evidence. Between the renames and the final
  `.old` cleanup, `import` additionally holds every published root's `.old`
  open for its own post-swap identity re-check (see above) — an interrupt
  landing in that narrow window is not deferred either, and simply leaves that
  root's `.old` for the next `inspect`/cleanup, same as any other interrupted
  cleanup.
- **`build` / `build --fold`** — this command never holds the claim itself, so
  by the time it can react to Ctrl-C it no longer knows the `claim_token` its
  own staging directory (if it staged one at all) was suffixed with, and
  **deletes nothing**. If the interrupt landed inside the publish, the
  previous generation is in `{dir}.old` and the new one is in a
  `{dir}.tmp-<token>` beside it, and the command prints both paths with the
  `mv` that restores the live directory — do not delete either until
  `inspect` shows the tree you expect, that staged directory may be the only
  copy of a build that took hours. Otherwise the command just points at
  `inspect`; see "`.old` / `.tmp-<claim_token>` leftovers" below for why
  nothing more specific can be said from here.

#### What must be pinned across the two machines

| Item | Requirement | On mismatch |
| --- | --- | --- |
| Code revision (migration ledger) | the production database's recorded versions in `silicon_schema_migrations` are the exact set `1..N`, no gaps or duplicates, where `N` is the build host's migration count, **and every recorded checksum matches this checkout's SQL** | preflighted on a bare connection **before** the repository is composed; exit code 2. The checksums are what catch two checkouts that carry the same number of migrations with different SQL (a rebase, a cherry-pick, an edited file); the exact-set check is what catches a *gapped* ledger (e.g. `1, 3, ..., N`, version 2 missing) that `max(version) == N` alone cannot see — the same ledger the repository's own migrator refuses to run against |
| Notebook identity | `manifest.notebook_id` == `--notebook` (packages built before that key: `manifest.watermark_sources` must be a subset of this notebook's source ids) | `import` refuses. Nothing else in the validation notices a typed-wrong `--notebook`: pipeline identity, dim and hnswlib are deployment-wide facts, identical for every library on the host, so without this check another library's index publishes here and starts serving |
| Published indexing pipeline | `manifest.pipeline_identity` matches the notebook's currently published identity | `import` refuses (a mismatch makes retrieval discard the scale core **silently**) |
| `EMBED_DIM` / `EMBED_RUNTIME_DIM` | the effective dimension must match | `import` refuses (a mismatch makes `open_ann` fail open → **silent zero recall**); a manifest with no `dim` is refused for the same reason |
| hnswlib | **strict equality** | `import` refuses by default; `--allow-library-mismatch` overrides. `ann.bin` has no format version header, so a mismatch can be swallowed by the fail-open into silent zero recall; an unknown version on either side counts as a mismatch |
| `--from` package location | must not equal or sit inside any of the notebook's own artifact roots (`kg_index`, `kg_viz`, the source-partition companion), their `.old`, or any `.tmp`/`.tmp-<token>` staging directory `prepare_staging_directory` would clear for one of them | `import` refuses, exit code `1`, before anything is copied — publishing would rename that root to `.old` and delete it (or, for a `.tmp*` staging directory, `rmtree` it before the copy even starts), silently deleting the operator's own input package |
| Present `kg_viz` root | a `kg_viz` directory the package carries must read back through the serving-side `load_viz_index` (manifest.json, viz.npz and viz_adj.npz all present and consistent) | `import` refuses — an empty or incomplete viz directory would otherwise atomically replace a healthy live viz root with a tree the serving side reads as "no viz", while the import still reports success. A package that simply omits `kg_viz` is unaffected |
| Main-index array headers | every required `.npy` (including `idf.npy` and `chunk_index.npy` — neither used to be on the header-probe list at all) must have a readable header regardless of whether the manifest declares a count for it, and `graph.npz` a readable matrix shape (header-only reads: milliseconds even on a multi-GB package). Where a count IS declared, row counts must also agree: `idf.npy` against `n_nodes` (the same entry as `node_ids.npy`), `chunk_index.npy` against `n_chunks` | `import` refuses, naming the file as `truncated or malformed` (or the row-count mismatch). A present-but-unreadable array used to be skipped as "unchecked": the package published, replaced a healthy live index, and only then was rejected by `load_scale_index`, leaving the notebook with no scale core until an operator noticed. A manifest that declares no count for an array, or a count for an array the package does not carry, still passes readability and is unaffected on the count comparison (older-index-stays-valid) |
| Source-partition companion format | the companion root's manifest — inside the package for `import`, and the live one for `export` — must have `format_version` equal to this checkout's `SOURCE_PARTITION_FORMAT_VERSION`; only the ROOT manifest is checked, not each per-source partition manifest — the reader applies the same gate itself when it opens a source and fails closed for just that one, so the root-level check exists to stop the heavier harm of replacing an entire healthy companion outright | `import`/`export` both refuse, naming `format_version` and explaining the package/live companion was built by an older checkout and needs rebuilding or re-exporting with the current one. Previously a companion whose `parent_version`/`parent_build_id` paired correctly published or exported regardless of its format, and the reader's identical gate then immediately called it `unavailable` — silently swapping a healthy live companion for an unusable one |
| Transfer integrity | the package must carry `export`'s `transfer_manifest.json` (full SHA-256 + byte count per file); every file `import` stages must match it exactly (same path set, same size, same hash) | `import` refuses if the manifest is missing or malformed (exit `2`, before anything is staged), or fails the run if any staged file mismatches it (exit `1`, naming the first missing/extra file or the first wrong size/hash, and discarding this run's staged copies) — the live tree is untouched either way. This is what catches a `.npy` truncated after an intact header, or a corrupted `ann.bin` (no header at all) of the same size, neither of which the header-only checks above can see |
| numpy / scipy | same version recommended | warning only: npy/npz carry a format version and fail loudly |
| Production `.env` | the build host must use the production `.env` (the storage root may differ) | not checked automatically — operational discipline |

The artifacts themselves are portable: the manifest carries no machine binding,
npy/npz are platform-independent, and the hnswlib `.bin` is data. Every real
risk is in the table above: `backend/requirements.txt` pins exact versions, but
two machines need not run the same lock revision (or were installed some other
way, e.g. `SKIP_INSTALL=1`), so drift between them stays possible. Every build records
`library_versions` (hnswlib/numpy/scipy) in the manifest, and `inspect` prints
it next to this machine's versions.

#### Connection budget

This channel does **not** use pooled connections:

- each concurrent scale build on the service side pins one dedicated
  non-pooled connection (the lock session) for its whole duration;
- each standalone viz rebuild on the service side pins one for the (much
  shorter) duration of that rebuild — it takes the same claim, see above;
- each `build`/`export`/`import` run of this CLI pins one more;
- `inspect`'s claim probe opens one and releases it immediately;
- the migration-ledger preflight opens one bare connection and closes it.

The lock session (shared by both the build lock and `inspect`'s claim probe)
carries its own client transport bound: `connect_timeout=5` (seconds, the
handshake) and `tcp_user_timeout=6000` (milliseconds, send/recv on an already
established connection). These cover what the verify query's own
`statement_timeout` (5 seconds) cannot — the client-side wait during a
network or database stall, since the claim verify runs while this process
holds the process-global build mutex, so an unbounded stall there would
freeze every notebook's status/admission behind it until TCP keepalives
eventually notice the dead peer (roughly 80 seconds or more, depending on the
platform). `tcp_user_timeout` depends on OS TCP-stack support: it is
effective on production Linux; on local macOS development it is silently
ignored by libpq and the session falls back to keepalives alone — an expected
platform difference, not a regression.

A deployment with a tight `max_connections` must budget for "pool ceiling +
service-side lock-session ceiling + concurrently running CLI invocations".
Both refusals mean *do not build now*, but they are reported separately,
because only one of them says anything about the notebook:

- **held by somebody else** — the service reports `already_building` and leaves
  any durable follow-up entry alone; the CLI exits `1`;
- **no lock session left** (this process's budget) — the service **parks** the
  request for the next free slot and reports `queued`, so it actually runs
  later; the CLI exits `1` with a message naming the budget, and `inspect`
  reports `build_claim: unknown` rather than inventing a builder.

A third case reports the same way as the budget one, for the same reason —
the **lock backend itself fails to answer** (the dedicated connection cannot
open, or `pg_try_advisory_lock` errors): also not a statement about the
notebook, so `claim`-taking commands (`build`/`export`/`import`) refuse
cleanly with a message naming the lock backend as unavailable and changing
nothing, and `inspect` reports the same `build_claim: unknown` rather than
letting the bare database error escape as a traceback.

#### PgBouncer prerequisite

The claim is a **session-level** `pg_try_advisory_lock(namespace, key)`. Under
PgBouncer's **transaction pooling**, later statements from one client session
can land on a different backend connection, which destroys session-level
advisory lock ownership. This channel requires **session pooling or a direct
connection**; running it behind transaction pooling means no mutual exclusion at
all.

#### Finding who holds a notebook's exclusive claim (`pg_locks`)

Batch 3·W1 PR-3 (§4.3) makes this the SAME per-notebook advisory lock
notebook delete's phase 4 claims before sweeping a notebook's disk
artifacts — one namespace+key covers both "someone is building/folding/
importing this notebook's scale index" and "someone is deleting this
notebook". Every session that holds (or is trying to hold) one of these
claims sets `application_name = 'silicon-notebook-notebook-exclusive-lock'`
(renamed from `-scale-build-lock` in this same change — an operator who
only looks for the old name will find nothing):

```sql
SELECT pid, state, query_start, wait_event_type, wait_event, query
FROM pg_stat_activity
WHERE application_name = 'silicon-notebook-notebook-exclusive-lock';
```

To find out WHICH notebook a given `pid` holds the claim for, cross-reference
`pg_locks` (`classid`/`objid` are the namespace/key `advisory_lock_key`/
`advisory_lock_oid` in `app/repositories/scale_build_lock.py` compute — the
key is a CRC32 hash of the notebook id, not the id itself, so there is no
direct SQL join back to `notebooks`; grep application logs for the
notebook id near that `pid`'s connection time, or narrow it down via
`notebook_delete_jobs`/an active `build`/`fold`/`import` you already know
about):

```sql
SELECT l.pid, l.classid, l.objid, a.application_name, a.query_start
FROM pg_locks l
JOIN pg_stat_activity a ON a.pid = l.pid
WHERE l.locktype = 'advisory' AND l.classid = 1396919362;  -- 0x53434C42
```

If the `pid` this returns belongs to a `notebook_delete_jobs` row currently
`running`, that delete holds the claim — it was acquired once, right before
phase 3 (rows) started, and is held through phases 3/4/5, releasing only
after phase 5 commits (or immediately, if the job instead parked `queued`
because the claim was unavailable in the first place; see "Notebook delete
jobs" above — a `queued` row never held the claim at all). If it belongs to
a `kg_build_jobs` row or a W-CLI process, that is an ordinary scale-build/
fold/import holding it as always.

#### `.old` / `.tmp-<claim_token>` leftovers and manual recovery

The swap sequence is `live → .old`, `tmp → live`, `rm .old`. A failure at the
second step restores `.old` automatically; if even the rollback fails, `.old`
stays on disk and the exception note names the path. Manual recovery:

```bash
# Confirm no build is running first (inspect's build_claim is "free"), then:
mv /data/storage/kg_index/nb-xxx.old /data/storage/kg_index/nb-xxx
```

Only the two renames run with `SIGINT` deferred; the final `rm .old` runs
right after, not masked (see "Ctrl-C" above), so a `.old` can also be left
behind by an *interrupted cleanup* on an otherwise fully-published swap — the
live directory is correct either way, and the recovery above is the same:
confirm no build is running, then remove it (`rm -rf`, not `mv`, since `live`
already holds the new generation).

Before touching either directory, every swap also checks for one shape it
refuses outright instead of cleaning up: `.old` present while `live` is
**absent**. That means an *earlier* swap was interrupted between its own two
renames and `.old` is the only surviving generation — deleting it here, before
even attempting the rename that would replace it, is exactly the bug this
check exists to close (a failed replacement would then lose both
generations). The command exits `1` with a message that names both paths and
the exact fix:

```bash
# error: /data/storage/kg_index/nb-xxx is absent while
# /data/storage/kg_index/nb-xxx.old exists — restore it first:
mv /data/storage/kg_index/nb-xxx.old /data/storage/kg_index/nb-xxx
# then re-run the build. Nothing was renamed or deleted.
```

Confirm no build is running, run the `mv`, let `inspect` show a normal
single-generation tree, then re-run. This is a *different* shape from the
`live`-present, `.old`-present case above: once `live` is back, any `.old`
still beside it is ordinary leftover cruft from an earlier swap's own
unfinished cleanup, and the *next* swap attempt clears it itself before doing
anything else — unmasked, same as the interrupted-cleanup case above — with
no manual action needed. `import`'s optional-root *retirement* (see above)
shares this same self-heal: a stale `.old` left beside a populated `live` is
cleared the same unmasked way immediately before the retiring rename, so an
earlier interrupted cleanup never blocks retiring that root on a later
attempt either.

`import` additionally holds every root's `.old` open past its own swap —
`keep_old` — for a third identity re-check once the main index is live; see
"What must be pinned" and "Ctrl-C" above. On a match it deletes `.old` the
same un-masked way. On a drift it rolls the publish back instead of deleting
anything: for every published root, in reverse order, the just-published tree
moves back to its own staging name and (when a previous generation existed)
`.old` moves back onto `live` — two renames, `SIGINT` deferred across the
whole reverse loop exactly like the original publish. An interrupt landing
there does not exit `130`: the deferral finishes the rollback first, `live`
ends up untouched, and `import` still exits `1` with its usual "pipeline
identity changed" refusal — the same "nothing abandoned" contract as the
publish loop, just for the loop that undoes a publish instead of the one that
makes it.

The same rollback also covers the third read itself failing to complete at
all, not only a mismatch it finds once it succeeds: a Ctrl-C or a transient
database error there triggers the identical reverse-rename rollback, `live`
ends up untouched either way, and the staged package is left on disk for
inspection. What differs is only how the command then exits — a Ctrl-C
re-raises once the rollback finishes, so this one **does** exit `130` (unlike
the detected-drift case above, which always exits `1`); every other read
failure becomes a `ScaleBuildCliFailure` naming the underlying error and
confirming the rollback, exiting `1`. Only a read that both succeeds and
matches reaches the ordinary `.old` cleanup two paragraphs up.

Staging is `{live}.tmp-<claim_token>` — one directory per claim, not a fixed
shared name. This closes a corruption race the old fixed `{live}.tmp` left
open: a lock session dying mid-build does not stop the process from finishing
its write, and a second process that then legitimately takes the now-free
claim used to reset and reuse the *same* directory the first was still
filling in, so both processes' writes could interleave before either swap.
The token comes from the cross-process lock session that holds the claim (or
a fresh random one wherever there is no such lock behind the call — a
builder invoked directly, or a test). `prepare` only ever clears **its own
token's** residue — a retry that reuses the same `claim_token` gets a clean
directory, a *different* claim's `.tmp-<other token>` is left completely
alone — with one exception: a pre-existing NO-SUFFIX `.tmp` predates this
scheme, so nothing still running can legitimately be writing to it, and it is
discarded as a one-time compatibility cleanup. `swap` only ever renames the
exact directory it was handed.

Because every claim's staging directory is its own, **nobody but that claim
can tell whether a given `.tmp-<token>` is a build still writing or a
zombie's abandoned work — so nothing auto-deletes another claim's
`.tmp-<token>`, ever.** `inspect` reports every `.tmp-<token>` (and any
legacy no-suffix `.tmp`) it finds under `leftovers` with byte sizes;
cross-reference `build_claim` (and, if still ambiguous, the process list on
both machines) before removing one by hand with `rm -rf`.

What each command does on Ctrl-C differs, because only `import` holds the
claim for its whole run: `import` knows its own token throughout (the claim
it takes covers staging *and* publish), so an interrupt during staging
removes precisely the directories this run created. `build` / `build --fold`
take their claim inside the ordinary facade path and release it before this
command regains control — by the time it can react to Ctrl-C, the token is
already gone from view, so it deletes nothing; the leftover is reported by
`inspect` like any other, for an operator to judge. See the Ctrl-C section
above for the exact per-command behavior.

Note also `inspect`'s `build_claim`, which has three values: `free`,
`held_elsewhere`, and `unknown` — the last covers TWO causes that both fold
into the same value because neither is a statement about the notebook: this
process had no dedicated lock session left to probe with, or the probe itself
failed (the lock backend was unavailable) — see the connection budget above.

#### allow_pickle provenance constraint (security)

`node_ids.npy` / `ann_labels.npy` are object arrays, deserialized with
`allow_pickle=True` when the service loads them — which is **arbitrary code
execution**. Therefore: **only import artifacts you built yourself on machines
you control.** Never accept or relay a package of unknown provenance. Import
validation reads only the `.npy` *headers* (shape/counts, no deserialization),
so validation itself is not an execution surface — but the service unpickles the
arrays once they are published.

### Large-library retrieval hot path

Indexed KG retrieval must remain bounded after ANN candidate generation. The isolated-node rank penalty probes each candidate with indexed `EXISTS` checks and returns only connected candidate ids; it never fetches a hub's complete adjacency list. Canonical folding reads mappings only for the scored ids through `cluster_fold_rows`. Concurrent reasoning subqueries share one lazy ANN load per scale-index instance and artifact kind. These optimizations preserve the retrieved ids, scores, thresholds, PPR behavior, and recall.

Incremental KG fusion likewise does not fetch every existing concept payload when a usable
object ANN is present; that full read remains only in the mutually exclusive no-ANN
brute-force/threshold branches. Scale-index PPR still evaluates every score needed for the
same global min/max normalization, but production hydration keeps only the configured stable
Top-K instead of sorting/materializing the complete chunk ranking. Ties preserve input order,
and the bounded sequence must be the exact prefix of the unbounded diagnostic result.

Current scale-index builds and delta folds also write `chunk_ann_source_names.npy`, `chunk_ann_source_codes.npy`, and `chunk_ann_source_counts.npy`. These compact, row-aligned files let source-narrowed chunk ANN reject excluded rows inside HNSW before Top-K. Published older indexes remain loadable, but narrowed chunk/element retrieval uses bounded source-filtered FTS until that notebook is rebuilt or folded; rebuild the scale index after deploying this version when immediate cross-language scoped semantic recall is required. A missing file when `has_chunk_ann_sources=true`, a row-count mismatch, or an out-of-range code makes the artifact unusable rather than silently weakening the source boundary.

The same `viz.npz` now carries the stable degree order and by-source edge order/indptr used by bounded graph views. Older compact and legacy JSON artifacts remain loadable and derive these arrays once on demand; rebuilding moves that cost into artifact publication. A bounded core request enumerates only the kept nodes' outgoing segments and restores the original edge stream order. Multi-library PPR remains lazy, but its ordered participant graph is assembled and normalized once rather than copying the cumulative CSR after every mounted library; differential tests pin the historical PPR scores and ranking. Maintenance submissions enter separate fixed heavy/light worker queues, so a burst increases queue entries rather than blocked OS threads. Queue wait disclosure remains metadata-only.

With the default `SOURCE_PARTITIONED_GRAPH_ARTIFACTS_ENABLED=true`, the same offline index command also rebuilds `<storage>/kg_index_partitions/<notebook-id>` after the main scale artifact is published. The companion is staged and swapped atomically, contains one SHA-256-addressed directory per visible source, hashes every partition payload, and is bound to the current main manifest version *and* to that build's `build_id` (see "Generation pairing" above — a companion left over from another build is unreadable even when the version is unchanged). A failed, over-limit, or corrupt companion does not damage the legacy scale index, but its reader stays unavailable; older companion formats require a rebuild. Re-run the index command after repairing source-fact coverage or adjusting the documented source-subgraph rails; do not copy a companion root between scale-index generations. `SOURCE_PARTITIONED_PPR_ENABLED` may be turned off independently while retaining the files.

For a production regression, capture stacks and the slow-stage breakdown with `python3 scripts/diag.py incident` and `python3 scripts/diag.py slow --since 6 --deep`. In `_retrieve_scored` events, compare `candidate_ms` (then its `scale_index_ms` / `kg_ann_open_ms` / `kg_ann_knn_ms` / `kg_delta_ms` / `kg_lexical_ms` split), `hydrate_ms`, and `fold_ms`; a small candidate count must not cause hydration work proportional to total relation or cluster rows. Before/after acceptance should use the exact replay comparison below.

### Retrieval replay diff (`scripts/replay_retrieval.py`)

The acceptance tool for proving "retrieval quality is unchanged" across a performance-optimization change: run a fixed question set through the reasoning retrieval primitives (`federated_retrieve` + `ppr_retrieve`), **without calling any answer LLM**, and record the hit id/score sequences as JSON. Two runs' outputs can then be diffed question-by-question.

```bash
# record a run (needs the `chunk_embedding` workload bound for real query vectors; reads retrieval primitives only, no chat model required)
python scripts/replay_retrieval.py --notebook nb-xxxx --questions questions.txt --out before.json

# Report-path A/B: --report-run is required. Without it the report-only
# CHUNK_FTS_WITH_ANN_ENABLED branch is not exercised.
CHUNK_FTS_WITH_ANN_ENABLED=false python scripts/replay_retrieval.py \
    --notebook nb-xxxx --questions questions.txt --report-run --out ann-only.json
CHUNK_FTS_WITH_ANN_ENABLED=true python scripts/replay_retrieval.py \
    --notebook nb-xxxx --questions questions.txt --report-run --out ann-fts.json
python scripts/replay_retrieval.py --compare ann-only.json ann-fts.json \
    --mode topk --k 30 --summary-only

# --full: also runs the complete reasoning-orchestration layer once (plan/reflect are replaced with a
# fixed-sub-query + immediate-answer stub instead of the LLM, verifying the deterministic parts of the
# orchestration layer are equivalent); sub-queries come from plan.json
python scripts/replay_retrieval.py --notebook nb-xxxx --questions questions.txt \
    --full --plan-file plan.json --out before.json

# record again after the change, then diff the two runs
python scripts/replay_retrieval.py --notebook nb-xxxx --questions questions.txt --out after.json
python scripts/replay_retrieval.py --compare before.json after.json                     # --mode exact (default): id + score sequence must match position-for-position
python scripts/replay_retrieval.py --compare before.json after.json --mode topk --k 30  # only compares top-k id set overlap + order (tolerates score drift from e.g. float32 conversion)
```

`questions.txt` has one question per line; `plan.json` = `{"<question>": ["sub-query 1", "sub-query 2", ...]}`. **Must be run from the main checkout root** (`.env` is loaded relative to the current working directory, same as `batch_ingest.py`). `--owner` reuses the same owner-resolution as `batch_ingest.py` (case-insensitive username, defaults to `"admin"`). `--report-run` gives each question an independent report retrieval run so one FTS timeout cannot hide the lexical contribution of every later question; this measures marginal recall and per-query latency, not one end-to-end report's shared-circuit wall time. `--summary-only` prints only aggregate overlap/pass counts and before/after timing percentiles, never question strings or retrieval ids; the two raw recording JSON files remain sensitive and must not be pasted.

Exit codes are the verdict — safe to wire directly into CI or a script gate: `0` success (recording) or all questions match (`--compare`); `1` `--compare` found a mismatch (runs differ); `2` a precondition failed before any comparison happened (`retrieval_query_embedding` unbound, notebook not found, or owner not found) — the CLI **errors out immediately** rather than silently producing a misleading "zero recall" comparison from zero vectors.

### One-shot selected-source shadow preparation (`scripts/prepare_selected_source_graph.py`)

For an existing deployment, stop the API and every background writer, then run from the repository root:

```bash
# bring the schema to this build first -- the preparation itself never migrates
bash scripts/cli.sh database migrate \
  --env-file /path/to/deployment.env \
  --confirm-service-stopped
PYTHONPATH=backend python scripts/prepare_selected_source_graph.py \
  --env-file /path/to/deployment.env \
  --confirm-service-stopped
```

The env file must already exist; this prevents a mistyped production path from silently selecting the local default database. For this command it is the authoritative settings source: exported shell variables cannot redirect maintenance to a different database/storage root. The final atomic edit preserves the existing env file's mode, owner, group, and supported metadata; only a newly created receipt is forced to 0600. The confirmation is an operator assertion; the script does not stop services. It always covers every notebook in the configured database and holds the central offline-maintenance lock for the database phase. Its execution state is:

1. Run `database migrate --env-file <the same file> --confirm-service-stopped` first (above): with `--env-file` it selects the database from that file alone, exactly like this command, so both act on the same database whatever the shell exports. The command then opens the repository as a [schema guest](#schema-ownership-only-the-service-and-database-migrate-migrate) — it never migrates or seeds; a database not at this build's schema fails with code `schema_not_current`, exit status 3, the reason and the remedy, and nothing changed — and inventories notebooks.
2. Resume each notebook's reverse source index from its durable page cursor. A current completed generation is skipped; KG generation drift fails closed and is restarted on the next attempt.
3. Resume source-fact projection through the existing per-source generation ledgers. Any busy, generation-less, failed, or incomplete source blocks activation.
4. Revalidate the main scale manifest and source-partition root against the current KG version and visible-source count. A current complete companion is skipped; otherwise the ordinary bounded builder republishes it and the script revalidates the result.
5. Independently reconcile source facts for every notebook while the maintenance lock is still held. Only counts and stable state codes enter the receipt.
6. Close the repository and release its lock. Only then atomically update the env file to `SOURCE_SUBGRAPH_PPR_ENABLED=true`, `SOURCE_PARTITIONED_GRAPH_ARTIFACTS_ENABLED=true`, `SOURCE_PARTITIONED_PPR_ENABLED=true`, and `SELECTED_SOURCE_GRAPH_ROLLOUT_MODE=shadow`.

The default 0600 receipt is `STORAGE_DIR/maintenance/selected-source-graph-deployment.json`. It is informational and content-free; database ledgers and artifact manifests remain authoritative. Re-running the command revalidates everything, resumes committed pages, and skips current artifacts. A failure records a stable phase/code, leaves the four env assignments untouched, and exits nonzero. After success, restart the deployment so it reads the new env file. Shadow remains absent from public APIs, traces, streams, and UI, and cannot change retrieval results.

### Selected-source graph quality gate (`scripts/eval_selected_source_graph.py`)

Before enabling a user-visible selected-source graph lane, record the mandatory golden cases twice under one frozen model/corpus/source contract: once with the historical baseline and once with graph enrichment in shadow. Store that paired observation JSON in a deployment-owned trusted artifact directory, then run:

```bash
PYTHONPATH=backend python scripts/eval_selected_source_graph.py \
  /trusted/eval/paired.json \
  --output /trusted/eval/selected-source-attestation.json
```

Exit `0` means every hard isolation/baseline invariant, per-case and aggregate quality rail, and cost rail passed; exit `2` means rollout is blocked and prints each failure. The output attestation deliberately excludes questions, answer text, evidence/citation/source ids, and excerpts. Its SHA-256 digest detects accidental mutation only—it is not a signature or an authorization boundary. Keep both input and output in a trusted location, restrict writers, and pin the expected corpus signature and exact model/sampling contract before any active rollout. `shadow` remains safe without an attestation because it cannot change user-visible output.

`--golden` is a diagnostic-only override. Its output can be inspected locally, but production activation accepts only the canonical suite digest shipped with this release; weakening or replacing the cases cannot produce an activatable artifact.

The shipped defaults already run `SOURCE_SUBGRAPH_PPR_ENABLED`, partition publication/reading, and `SELECTED_SOURCE_GRAPH_ROLLOUT_MODE=shadow`; this control state stays in operator-only internal telemetry and is filtered from user-readable logs and UI. Build or refresh companions for oversized sources before judging shadow coverage. After the canonical gate passes, configure the trusted attestation path plus exact corpus/model pins, then move through `allowlist` or stable-hash `rollout` before `on`. Roll back with the single `SELECTED_SOURCE_GRAPH_ROLLOUT_MODE=off` switch; this immediately restores the historical `B` path and does not require deleting artifacts. Never copy an attestation between a different corpus signature or model contract.

### Merging two shared-base deployments (`scripts/merge_dbs.py`)

Global Ask conversations and jobs are preserved as user-owned records independently of notebook selection, after the existing user-identity union. The chosen primary wins for the same record ID and owner; a record ID with different owners, a task with a mismatched conversation owner, or one request key naming different tasks aborts the merge rather than dropping data. Imported running tasks become interrupted. An imported conversation keeps its public share token and read watermark, exactly as a notebook conversation's do: the merge reconciles two deployments into one, it does not revoke either side's already-issued links. Source references are retained as recorded; a reference into discarded shared-base content may no longer resolve and needs a fresh question.

Offline, non-destructive tool for consolidating two separately-deployed silicon-notebook instances that share exactly one common public knowledge base (same base notebook id) back into one. It keeps the fuller side's base — you pick with `--keep-base`, and the tool prints both sides' base stats (`sources`/`chunks`/`knowledge_objects` counts) up front so you can confirm the choice — while every other (personal) notebook from both sides is carried over untouched, including each one's own reference-library mounts (`notebook_bases`). Source `.db`/storage files are only read; the tool always writes new `--out` / `--out-storage` files. Either input may be on an older schema version — each is migrated to current (in a private temp copy) before merging. Multi-domain deployments can have more than one public knowledge base per side: this tool does not support that shape and refuses to guess — if either side has more than one `tier='base'` notebook, it aborts immediately, naming the side and every candidate, instead of picking one.

```bash
PYTHONPATH=backend python scripts/merge_dbs.py \
  --db-a A/silicon_notebook.db --storage-a A/storage \
  --db-b B/silicon_notebook.db --storage-b B/storage \
  --keep-base a \
  --out merged/silicon_notebook.db --out-storage merged/storage \
  --assume-same-users
```

- `--keep-base a|b` — which side's base notebook survives (normally the fuller one).
- `--assume-same-users` — required when both databases share user id(s); confirms it really is the same person's account on both sides, otherwise the tool aborts to avoid mis-attributing content.
- `--dry-run` — migrates, validates, and prints which notebooks would be imported, without writing anything; works even if `--out` already exists.
- `--force` — overwrite an existing `--out` file.

Preconditions: each side must have exactly one `tier='base'` public knowledge base (see above); and apart from that shared base, notebook ids must not overlap between the two databases — the tool aborts and lists the colliding ids if they do.

**Important:** point `--db-a`/`--db-b` at quiesced database files — stop each source deployment first. The tool only copies the `.db` file itself; a live deployment's pending `-wal` sidecar is not picked up, so merging straight from a running instance can silently miss recent writes. (The tool's own schema-migration writes are checkpointed back into the `.db` before it's used, so that part is safe — this caveat is about the source files you hand it.)

**Reference-library mounts on the losing base:** the surviving base notebook (the `--keep-base` side) keeps only its own reference-library mounts; if the *other* side's base notebook had mounted other reference libraries, those mounts are dropped, same as every other piece of notebook-scoped data the non-surviving base owns (its sources, chunks, knowledge objects, ...). Every other (personal) notebook's own mounts are carried over untouched from both sides.

**Groups and authorization edges (group knowledge sharing):** `groups` and `group_members` merge as a **global union with the primary side winning** — the same treatment as `users` / `agent_profiles` / `agent_access_tokens`, since neither table hangs off a notebook and there is no "excluded by the secondary notebook filter" case for them. De-duplication is by primary key (`groups.id`, and `(group_id, user_id)`), so a secondary-side row whose id collides with a primary-side one is discarded rather than merged field-by-field. Group ids are random uuids specifically so that cross-deployment collisions do not happen by accident.

`notebook_grants`, by contrast, is imported per notebook, and the two rules do not agree. That mismatch is the **only** way an orphan edge can arise (day-to-day group deletion clears its edges inside the same write transaction), so the merge sweeps them itself: `sweep_orphan_group_grants` runs **after** the global-union merge (which is what settles the final `groups` set) and **before** `PRAGMA foreign_key_check`, deleting rows whose `principal_type` is `group` or `group_admins` and whose `principal_id` is not in `groups`, and logging the count. It cannot be left to the database: `principal_id` is a deliberately foreign-key-free polymorphic column, so `foreign_key_check` never sees these rows. The predicate matches only the two *group* principals — `user` and `everyone` `principal_id`s do not point at `groups` at all, and sweeping them would delete two classes of perfectly normal grants. Leaving an orphan would not be an immediate privilege leak (the predicate joins `group_members` and simply fails), but it would permanently litter the owner's sharing list, and a later group created with a colliding id would **revive it as a real grant**.

Edges on the non-surviving base notebook are dropped with everything else that notebook owns, exactly like its mounts, sources and knowledge objects — the same caveat as the paragraph above. After merging, review each library's sharing list: any edge that survived but points at a group whose membership came from the other side should be re-confirmed.

**Graph state and graph-analysis artifacts of imported notebooks are reset:** for every notebook carried over from the secondary side, its graph build state and the precomputed artifacts behind the "Graph analysis" report are not preserved (the former is cleared after import, the latter is never imported). Both are derived data, and the version stamps they carry are only meaningful inside the database they were computed in — keeping them would make the analysis report compare the source database's stamp against the merged database's current state and raise a "this figure is newer than the current content" alarm that should never occur. Reset, those reports honestly read "never computed", and the rebuild below recomputes them along with the topic boards. One thing travels with the merge itself: a notebook that keeps concept clusters gets a state row carrying only the concept merge rule its source's published merge was built under (`concept_seed_version`, every other column at its default, so it still reads as never built), so new uploads land in its existing merged knowledge objects until that rebuild.

After merging, deploy the `merged/` output (db + storage) to whichever host keeps running, and on first start trigger an index rebuild in the app ("Rebuild index" / "Refresh graph") to regenerate the `kg_index`/`kg_viz`/ANN artifacts, which are intentionally not copied.

### Backfilling legacy promotion-candidate targets (`scripts/backfill_promotion_targets.py`)

Upgrading to `SCHEMA_VERSION>=20` (multi-domain reference libraries) adds `promotion_candidates.target_base_id`, but the migration only adds the column — it does not backfill existing rows. Any promotion candidate that was still `proposed`/`under_review` from before the upgrade keeps an empty `target_base_id`, and approval fails for it (target_base_id is otherwise only ever set when the candidate is first proposed). Run this offline tool once after upgrading if the deployment might have such candidates; it resolves each one the same way the propose-time flow does — via the candidate's notebook's mounted public knowledge bases (mounting 0 blocks it, exactly 1 auto-resolves, more than 1 needs an explicit target) — reusing the single shared `GovernanceStore.mounted_public_base_ids` rather than a second copy of that rule.

```bash
PYTHONPATH=backend python scripts/backfill_promotion_targets.py --db .local/silicon_notebook.db list
PYTHONPATH=backend python scripts/backfill_promotion_targets.py --db .local/silicon_notebook.db apply \
  [--set NOTEBOOK_ID=BASE_ID ...] [--dry-run]
```

- `list` — read-only report: every `proposed`/`under_review` candidate with an empty `target_base_id`, grouped by notebook, alongside that notebook's mounted public knowledge bases and how each candidate would resolve.
- `apply` — writes `target_base_id` for every candidate that resolves unambiguously (auto, or via `--set`); candidates that are still blocked (notebook has no mount) or ambiguous (multiple mounts and no matching `--set`) are left untouched and reported, so a second pass after mounting a base (or supplying `--set`) picks up exactly the remainder. Writes immediately by default, matching `merge_dbs.py`'s convention; pass `--dry-run` to preview without writing.
- `--set NOTEBOOK_ID=BASE_ID` — required to resolve a notebook that has more than one mounted public knowledge base; repeatable for several notebooks. A target outside that notebook's mounted set aborts the entire run before any row is written (no partial writes).

Unlike `merge_dbs.py`'s always-write-a-new-output convention, this tool patches the `--db` path you give it in place. It is a [schema guest](#schema-ownership-only-the-service-and-database-migrate-migrate): it never migrates the file, and refuses (exit status 3, with the reason and the remedy) one that is not at this build's schema. The remedy names that file: set `DATABASE_URL=sqlite:///<that path>` and run `database migrate` (service stopped), or start the upgraded service once on that database, first.

**Important:** stop the backend service before running `apply` — this tool opens the `--db` file directly with no `busy_timeout`, so writing against it while the backend holds it open can collide with a live transaction.
### Backfilling knowhow-cell Markdown formatting (`scripts/backfill_knowhow_md.py`)

Knowhow tables normalize Excel-style formatting (Tab-indented `•` bullets, `A.`/`a.` section/sub markers, soft line breaks) into clean CommonMark automatically for new imports/appends and for the per-cell "reformat" action, but that normalization doesn't retroactively touch cells that already existed before it was turned on. This one-time CLI backfills those existing (存量) cells for a given notebook.

**Dry-run first, then apply a reviewed plan file.** A dry-run never writes to the database; it always saves the full plan to a JSON file (and prints its path) so you can review exactly what would change, then re-applies *that file* verbatim — so what lands is exactly what you reviewed.

**The default dry-run is read-only and safe to run anytime.** The default (rules-only) dry-run opens the database read-only and never constructs the write-capable repository, so it is safe to run against a live/busy backend. `--use-llm` (needs the rewrite model) and `--apply` (writes) instead open the database read-write — the tool prints a one-line notice when it does this, so prefer running those when the backend is idle. That repository is a [schema guest](#schema-ownership-only-the-service-and-database-migrate-migrate): it never migrates or seeds, and a database not at this build's schema is refused with exit status 3 (reason and remedy in the message) before it is opened.

```bash
# dry-run (default): prints the per-cell diff + summary AND writes a plan file
# (default .local/backfill_plans/knowhow_md_<notebook>_<timestamp>.json) — no DB writes
PYTHONPATH=backend python scripts/backfill_knowhow_md.py --notebook nb-xxxx

# after reviewing the plan file, apply it verbatim (deterministic rules, no LLM
# involved) — every --apply REQUIRES --plan
PYTHONPATH=backend python scripts/backfill_knowhow_md.py --notebook nb-xxxx --apply --plan <plan.json>

# LLM-backed reformatter (reformat -> content-invariance check -> rule fallback per cell):
# dry-run to review, then apply the reviewed plan (same --apply --plan handshake)
PYTHONPATH=backend python scripts/backfill_knowhow_md.py --notebook nb-xxxx --use-llm
PYTHONPATH=backend python scripts/backfill_knowhow_md.py --notebook nb-xxxx --use-llm --apply --plan <plan.json>
```

- `--notebook` (required) — the notebook to backfill.
- `--apply` — write the changes; it **requires** `--plan PATH` and applies that reviewed plan file verbatim. A cell whose stored content changed since the dry-run (someone edited it after review) is skipped and reported rather than overwritten on top of a moved target. Each written row is marked pending so the background projector recomputes its KG/steps (reprojection runs synchronously before the command exits). A plan-less `--apply` is a hard error: re-planning from the *current* database at apply time would pick up any cell edited after the reviewed dry-run and write it despite never being reviewed (and for `--use-llm` the stochastic rewrite model would produce different candidates entirely) — so run the dry-run, review its plan file, then apply *that*.
- `--use-llm` — reformat each cell through the system service bound to `knowhow_reformat` (with its own zero-LLM content-invariance check and automatic fallback to the deterministic rules) instead of the default, always-available rule-based normalizer. If that workload is unbound, or its output fails the invariance check and falls back to rules, the tool prints an explicit `WARNING` rather than silently pretending the LLM ran.
- `--save-plan PATH` — override where the dry-run writes the plan file.
- `--plan PATH` — the reviewed plan file to apply (see `--apply`).

The **anchor (row-title) column is never reformatted** by any bulk path (import, append, or this backfill) — it's a grouping key that must stay byte-stable, so normalizing it would split freshly-touched rows off from their existing concept group. (Only the explicit per-cell "reformat" action in the editor, where a human reviews the suggestion and all sibling rows are rewritten together, may touch it.)

Only an interactive row/table reformat batch's save unit has this guarded
concurrency contract; ordinary shared-cell edits and ordinary APIs do not gain
it. When the batch opens, it freezes the complete table snapshot, including the
exact member set only for each non-empty anchor group covered by a complete
anchor-group save unit (a merged shared-column fan-out or a singleton complete
group). One SQLite write transaction revalidates every write target's expected
content baseline, the active anchor designation, and the exact membership of
those covered frozen groups. A non-shared column in a multi-row anchor group is
a valid subset write: it checks only its write-target baselines, not the whole
group membership guard. Any applicable content, anchor, or membership drift
rejects the entire save unit with HTTP 409 and zero partial writes. The UI
retains the generated reformat candidates as stale, requires the user to rerun
the reformat, and refreshes the table after the batch dialog closes.

Schema v21 indexes `(column_id, JS-trim(content_md), row_id)`. The guarded
membership check uses that same exact normalization as an equality predicate,
so complete anchor-group verification remains fail-closed while it seeks the
group instead of scanning the entire anchor column inside its write transaction.

Must be run from the main checkout root (it needs the real `.env`/database configuration, same as `batch_ingest.py`/`replay_retrieval.py` above). Safe to re-run: applying the same plan again is a no-op (each already-applied cell no longer matches its recorded "before").

## Notebook delete jobs

**The one-day window first.** `DELETE /api/notebooks/{id}` now opens a
one-day deletion window (SQLite v100 / PostgreSQL 0081; product contract in
[Deleting a whole notebook: the one-day window](./product-and-api.md#deleting-a-whole-notebook-the-one-day-window)):
`notebooks.status='pending_delete'` with `delete_after` one day later and
`status_before_delete` recording what a cancel restores. The notebook is
already invisible everywhere, but nothing has been deleted and no delete
job exists yet. The delete sweep's driver C (same thread and cadence as the
two drivers below) promotes every window whose `delete_after` has passed to
`status='deleting'` and inserts its job row in one transaction; from there
everything below applies unchanged. A window promoted later than expected
means the sweep did not run (the server was down, or the sweeper thread is
gone — the startup sweep catches up). Read-only checks:

```sql
-- Notebooks inside their window (none, most of the time); the partial
-- index idx_notebooks_pending_delete_due serves both queries.
SELECT id, created_by, delete_requested_by, delete_requested_at, delete_after
FROM notebooks WHERE status = 'pending_delete' ORDER BY delete_after;

-- Overdue: the deadline passed more than two sweep intervals ago and the
-- row is still not promoted. PostgreSQL:
SELECT id, delete_after FROM notebooks
WHERE status = 'pending_delete' AND delete_after < now() - interval '10 minutes';
-- SQLite (delete_after holds UTC ISO text with microseconds):
SELECT id, delete_after FROM notebooks
WHERE status = 'pending_delete'
  AND julianday(delete_after) < julianday('now', '-10 minutes');
```

To give a notebook back before its deadline the owner uses 「撤销删除」 (there
is no administrator cancel, ruling B1); an operator who must do it by hand
restores exactly what the cancel writes: `UPDATE notebooks SET
status = CASE WHEN status_before_delete = '' THEN 'draft' ELSE status_before_delete END,
status_before_delete = '', delete_after = NULL, delete_requested_at = NULL,
delete_requested_by = NULL WHERE id = '<id>' AND status = 'pending_delete'`.
Never set `status='deleting'` by hand for a window: let driver C promote it,
so the job row is inserted in the same transaction.

**Then the tombstone.** A promoted window (or an immediate delete from the
synchronous paths that skip the window: sync-import propagation, scripts)
commits a single-row tombstone — `notebooks.status='deleting'`. The
notebook is invisible on every list/read/search/mount surface from that
instant on (the same visibility predicate that already hides a half-copied
notebook). The actual cleanup runs afterward as a background job in its own
worker pool (`NOTEBOOK_DELETE_CONCURRENCY`, default 1, separate from the
maintenance and light-job pools — see Deployment and Configuration), through
six phases: materialize the notebook's source file paths (phase 1); wait for
any knowledge-graph build/rebuild/relink already running against that
notebook to stop on its own, never forced through mid-write (phase 2,
"quiesce"); batched cleanup of every closure/closure-external table except
five archive-input tables (`ask_jobs`/`sources`/`reports`/`source_paper_
meta`, plus `answers` — the design doc's own text originally missed
`answers`; see the design doc's "实现期勘误" section) (phase 3, "rows" —
see below); the on-disk sweep: source files, the pasted-image asset
directory, and the three scale-index artifact roots + their `.old`/`.tmp`/
`.tmp-<token>` siblings (phase 4, "files"); and one final atomic
transaction that fences, archives the deleted content into `retained_user_
activity`, stamps the same expiry on the global Ask jobs that used the
notebook (`global_ask_jobs.retained_until`, purging already-expired retained
turns on the way), and drops the five archive-input tables' rows + the `notebooks`
row itself (phase 5, "finalize" — by that point every other table is
already empty, so the `notebooks` row's own cascade is a cheap zero-row
probe per table rather than the multi-minute cascade a direct `DELETE FROM
notebooks` used to pay on a large library).

**Deployment contract: production runs `--workers 1`.** Quiesce's leg B
(waiting for an in-flight `relinkkg-`/`unifiedkg-`/`deletekg-`/`conflictresolve-`
pass to stop) reads a purely in-process registry (`KgMaintenanceJobs.jobs`, no
`kg_build_jobs` row is ever written for these job kinds) — it can only
see work happening in the SAME process. This is not a new dependency this
feature introduces: `services/kg/maintenance_jobs.py`'s own module
docstring already registers "production runs one worker, so process-local
ownership is the deployment contract" as the precondition these job
kinds' single-flight mechanism itself rests on (the same precondition
`checkup`'s H4/H5 lease suppression and caching build on). Delete's phase 2
quiesce leg B, and phase 3-5's SQLite in-process claim registration (both
above), simply reuse that same existing contract — they do not strengthen
or weaken it. If this deployment ever runs more than one worker, BOTH
mechanisms silently stop providing cross-worker exclusion (a delete could
proceed while a `relinkkg-`/`unifiedkg-`/`deletekg-` pass on a DIFFERENT worker is still
writing, and two workers' scale builds/deletes on the same SQLite notebook
could race) — the correct fix at that point is promoting these job kinds'
claims to durable rows (merged into `kg_build_jobs` or a new table), not
patching delete's own locking; this is registered as residual debt in the
design doc, not solved by this feature.

**Phase 3 (rows) batch size.** Every batch (both the keyset "form-one" page
delete and the ctid/rowid "form-two" batch delete — design doc §1.5) uses a
single, uniform batch size of 500 rows — the same starting value phase 1's
path-materialization page already used. There is no separate `NOTEBOOK_
DELETE_ROWS_BATCH_SIZE` environment variable; the design registers up to
2000 as headroom for the largest A-class tables, not a required second
knob, and a single constant (`app/services/notebook_delete.py`'s
`_ROWS_PAGE_SIZE`) is the tuning point if a future deployment needs it
raised.

**Interrupted phase 3/4, and resuming.** Phase 3's form-one (keyset page)
tables and every B-class chain persist their progress into the job row's
`cursor_table`/`cursor_key` columns after every batch, the same crash-
resumable idiom phase 1 already established — a worker that dies mid-table
(or mid B-class chain, e.g. partway through a large `knowhow_tables`' rows/
columns/cells) picks back up exactly where it left off on the next sweep
tick, never re-scanning already-cleared tables from the top. Phase 3's
form-two (ctid/rowid) tables persist no cursor at all — the ctid/rowid batch
is self-resuming by construction (a resumed run just re-queries "any rows
left", finds fewer, and keeps going), so there is nothing to save between
batches for those tables. Phase 4's per-notebook exclusive claim (below)
means an interrupted phase 4 always restarts its own steps from scratch on
resume (source files/asset directory/artifact roots are all individually
idempotent — deleting an already-gone file or directory is a no-op), not
from a persisted cursor.

Before every batch in phases 3/4, the runner also re-verifies ownership: the
job row must still be `'running'` **and carry the exact lease token** this
worker minted when it claimed the job (`mark_running` mints a fresh one on
every claim, including a sweep-driven steal of a stale-but-still-`'running'`
row — see below). A worker that has only gone slow, not actually died, and
is still executing after a second resubmission stole its job writes nothing
further once it loses that comparison — every subsequent write matches zero
rows. This closes the race the job-row status alone cannot: two `run()`
invocations for the same job both observing `'running'` is exactly the
shape a slow-not-dead worker plus an over-eager sweep resubmission could
otherwise produce.

**Phases 3-5 yield to a live scale build/import (Busy semantics).** The
notebook's exclusive lock (the same one W-CLI/online scale builds use, §4.3
above — "Finding who holds a notebook's exclusive claim") is acquired ONCE,
immediately before phase 3 (rows) starts, and held through phases 3, 4
(files), and 5 (finalize) — never re-acquired per phase, and released only
after phase 5 commits (or, for the driver-A residual-cleanup case below,
after that cleanup's own terminal step). `verify_held()` is re-checked
before every phase-3/4 destructive batch and once more immediately before
phase 5's transaction. If the claim cannot be taken at all — held elsewhere,
this process has no dedicated lock session left, or the probe itself raised
— the job is parked **`queued`** (never `waiting`; see the status
breakdown below for why the two are kept separate) and the sweep retries it
later on the normal cadence — it never forces phases 3-5 through without
holding the claim. `job.error_message` names which case it was. On SQLite
(no cross-process lock exists there — `try_scale_build_lock` is an
unconditionally-granted sentinel), the same claim additionally registers
into the SAME in-process `building` set an online scale build/fold already
checks, so an in-process build and a delete's phases 3-5 exclude each other
exactly the way two in-process scale builds already do.

**Inspecting job state.** There is no admin UI for this; query the two new
tables directly:

```sql
-- Notebooks currently mid-delete, with their job's phase/status
SELECT n.id, n.status, j.phase, j.status AS job_status, j.error_message,
       j.updated_at
FROM notebooks n
JOIN notebook_delete_jobs j ON j.notebook_id = n.id
WHERE n.status = 'deleting';
```

A job's `status` is `queued` (about to run, waiting for a free pool slot, OR
parked because phases 3-5's exclusive claim was unavailable — see below),
`running`, `waiting` (parked ONLY because phase 2's in-flight KG rebuild
quiesce has not stopped yet — see below), or `failed` (settled after an
unexpected error; the sweep retries it later, subject to the backoff/ceiling
described further down). There is no `succeeded` status: a successful
finalize deletes the job's own row in the same transaction that deletes the
notebook, so a vanished row for a notebook that no longer appears anywhere
is the successful outcome, not an anomaly.

**Why `queued` and `waiting` are kept separate.** Both mean "parked, the
sweep will retry it," but they name different facts an operator needs to
tell apart: `waiting` means "an in-flight KG rebuild has not stopped yet" —
nothing is wrong, just wait (or investigate why THAT rebuild is wedged).
`queued` covers everything else that can park a job short of quiesce,
including the exclusive-claim-unavailable case — an operator who only
checks `kg_build_jobs`/`KgMaintenanceJobs` for a `waiting` row and finds
nothing would otherwise have no lead at all on why deletion has stalled.

**A job stuck in `waiting`.** Always phase 2 (quiesce) timing out.
`job.error_message` names which leg of the knowledge-graph quiesce gate is
still blocking it: `durable(kg_build_jobs)` (a `buildkg-`/`rebuildkg-` job
is still running; check `SELECT * FROM kg_build_jobs WHERE notebook_id='<id>'
AND status='running'`) or `in-process(kg_maintenance)` (a `relinkkg-`/
`unifiedkg-`/`deletekg-` pass, which is tracked only in the serving process's memory,
not any table — restarting that process is one way to clear a wedged one if
it never settles on its own; see "Deployment contract: production runs
`--workers 1`" above for why this leg can only see work in the SAME
process). `NOTEBOOK_DELETE_QUIESCE_TIMEOUT_SECONDS` (default 1800) bounds
how long one attempt waits before parking the job `waiting`.

**A job stuck in `queued` beyond an ordinary requeue.** `job.error_message`
names the reason when it is the exclusive-claim case: either "held
elsewhere" (a scale build/fold/import, or another delete — see "Finding who
holds a notebook's exclusive claim" above) or "lock backend unavailable"
(this process's dedicated lock-session budget is exhausted, or the probe
itself raised). Both retry on the normal sweep cadence with no special
timeout.

Either way (`waiting` or `queued`) the sweep (`NOTEBOOK_DELETE_SWEEP_
SECONDS`, default 300) resumes the job automatically — no operator action is
required unless the blocker itself is wedged.

**A job stuck in `running` after a crash.** The sweep's other driver
requeues any active job row whose `updated_at` has not advanced in over
`NOTEBOOK_DELETE_SWEEP_SECONDS`; a worker that died mid-phase is picked back
up on the next sweep tick and resumes from wherever its `phase`/cursor left
off (every phase is crash-safe and idempotent by construction). Resuming a
`'running'`-but-stale row mints a FRESH lease token (see above) — if the
original worker was not actually dead, just slow, it loses ownership at
that point and its subsequent writes are no-ops. A restart of the serving
process also re-triggers this driver at startup, after the existing
crash-recovery pass.

**A job row present, but its notebook row is not — the residual-cleanup
path.** An out-of-band `notebooks`-row delete (a legacy unbounded delete
call, a `sweep_stale_copies` misfire, or a manual DBA `DELETE`) can beat a
delete job to it. The runner detects this once per `run()` invocation (a
plain existence check) and switches into a reduced pipeline: phases 3/4 run
exactly as normal (most closure tables have already cascaded away with that
out-of-band delete — since every FK in this schema's closure is `ON DELETE
CASCADE` — so this mainly cleans up the handful of closure-external tables
that carry no FK to `notebooks` at all, plus phase 4's disk artifacts, which
no DB-level cascade ever touches), but phase 5's fence-and-archive steps are
skipped entirely — there is no `notebooks` row left to fence, and the
archive projections' own source rows may already be gone via cascade, so
reconstructing a partial or empty archive after the fact would be strictly
worse than not archiving at all. Only this job's own two bookkeeping rows
(`notebook_delete_jobs`/`notebook_delete_files`) are deleted at the end. No
`retained_user_activity` row is ever written or rewritten by this path, and no
global Ask job is stamped (the global turns that used the library therefore
keep the old 404 for their owner).

**A notebook whose delete keeps failing.** Each failed attempt increments
the job row's `attempts` column and applies an exponential backoff before
the sweep tries again (60s × 2^(attempts−1), capped at 3600s). After
`_MAX_DELETE_ATTEMPTS` (5) consecutive failures, the sweep stops retrying
entirely and leaves the most recent `failed` row as a terminal diagnostic —
find it via `scripts/diag_pg_hotpaths.py`'s `notebook_delete_jobs` overview
section (PostgreSQL) or the equivalent direct query on SQLite
(`SELECT * FROM notebook_delete_jobs WHERE status='failed' AND notebook_id=
'<id>' ORDER BY finished_at DESC LIMIT 1`), diagnose the underlying failure
from `error_message`, then either fix the root cause and manually re-`DELETE
/api/notebooks/{id}` (which raises 409 while the notebook is still
`'deleting'` — an operator must first restore its `status`, e.g. back to
`'ready'`, before retrying, accepting that any phase-3/4 work the failed
attempts already committed stays applied) or clean up the remaining rows by
hand. Each successful re-attempt purges the notebook's older `failed` job
rows (and their `notebook_delete_files` leftovers, which a failed job never
cleans up on its own) before starting fresh — so a healthy notebook never
accumulates a pile of old failed rows, only a genuinely stuck one does.

**Rolling back this feature (two-stage disposal — read this BEFORE
reverting the code).** Reverting PR-3's code alone is not safe by itself:
the pre-PR-3 code's 40 read-side visibility sites recognize only `'copying'`
as a hidden status, so any row still sitting at `status='deleting'` after
the revert becomes visible again — a half-deleted notebook reappears in
lists, search, and mounts. Before (or as part of) reverting the code, an
operator must resolve every `deleting` row by hand:

```sql
SELECT n.id, j.phase, j.status AS job_status
FROM notebooks n
LEFT JOIN notebook_delete_jobs j ON j.notebook_id = n.id
WHERE n.status = 'deleting';
```

For each row: **`phase` itself never actually contains the literal value
`'finalize'`** — phase 5 deletes the job row in the same transaction that
completes it, so the highest value this column can ever be READ holding is
`'files'` (phase 4 done, about to enter phase 5), and a moment later the row
is simply gone. So: if the job row is gone entirely (finished before the
revert, successfully or via the residual-cleanup path), the notebook is
already fully cleaned up on the database side — nothing to do.
Otherwise the deletion is genuinely incomplete, and there is no way to
resume it once the code reverts (the batched cleanup/disk-sweep phases and
the finalize transaction are gone with the code). The operator must choose,
per notebook: physically delete it if its owner's original delete request
should stand (run the pre-PR-3 unbounded `delete_notebook` code path, or
the equivalent manual `DELETE FROM notebooks WHERE id=...` once every
partially-cleaned child row is accounted for), or set `status` back to its
pre-delete value (`'ready'` in the ordinary case) to restore it, accepting
that any child-table rows a partially-run batched cleanup phase already
removed before the revert are gone for good — a partial, not a clean,
restoration. There is no third option that both keeps the code reverted and
resumes the job.

### Legacy delete-leftover sweep (`scripts/sweep_legacy_delete_leftovers.py`)

Delete jobization only guarantees that deletions from now on leave no
leftovers; garbage stranded by the pre-jobization synchronous delete path
(crashed or killed mid-delete) is never revisited by any online path and
needs a one-off offline sweep:

- **Orphan rows**: rows whose `notebook_id` no longer exists in `notebooks`,
  in the five tables that carry no foreign key to it — `community_members`,
  `conversations`, `knowledge_object_sources`, `kg_cluster_scratch`,
  `kg_canonical_scratch`. Two-phase deletion: one `NOT EXISTS(notebooks)`
  anti-join scan per table materialises the orphan ids, then each id is
  paged through that table's `notebook_id`-leading index (SQLite `rowid` /
  PostgreSQL `ctid`), one bounded write transaction per batch,
  `--batch-size` defaulting to 2000; per-table progress is printed as each
  table finishes, so a mid-run statement timeout loses no accounting.
- **Orphan directories**: children of the five storage roots
  (`{storage}/notebooks`, `assets`, `kg_index`, `kg_viz`,
  `kg_index_partitions`) whose name — for the three scale roots, after
  stripping `.old`/`.tmp`/`.tmp-<token>` down to the base id — is not in
  `notebooks`. **The `notebooks`/`assets` roots are only deleted in
  stopped-service mode** (`--confirm-service-stopped`, the same contract
  as `batch_ingest`; the conclusion three codex rounds converged on —
  #666 R1/R3/R5 — is that clock signals are not a synchronization
  mechanism): the copy path writes the destination directory BEFORE
  committing its `notebooks` row, that window has no upper bound, and
  the top-level directory's timestamps do not move while files stream
  into subdirectories. In live mode orphans under these two roots are
  only REPORTED (skipped as `requires_service_stopped`, exit 1) and
  their deletion is left to a stopped window. In stopped mode the age
  gate (`--min-age-seconds`, defaulting to
  `NOTEBOOK_COPY_STALE_SECONDS`, reading `max(mtime, ctime)` — mtime is
  inherited from the source by copytree, ctime cannot be set from
  userspace) is demoted to a final belt against "thought it was
  stopped, wasn't", and may be lowered to 0 explicitly. The three scale
  roots are swept per notebook under the cross-process exclusive claim
  shared with scale builds and delete jobs — **live-mode scale sweeping
  is PostgreSQL-only** (a real advisory lock); SQLite has no
  cross-process claim (codex #666 R6 P1: an out-of-band row deletion
  cannot stop an already-admitted builder), so its scale roots are also
  stopped-mode only. A held or unevaluable claim skips that notebook
  loudly, never force-deletes. Symlinks are left alone.

```bash
# Read-only inventory (default): per-table orphan row counts + per-root orphan ids
PYTHONPATH=backend python scripts/sweep_legacy_delete_leftovers.py
# Actually sweep; --rows-only / --disk-only split the halves
PYTHONPATH=backend python scripts/sweep_legacy_delete_leftovers.py --apply
```

Run it with the serving deployment's production `.env` (the storage root
must match); the database URL is read from the environment and never
printed. Both the inspect counts and the post-apply residual check are
full anti-join table scans over the five tables — minutes of I/O-heavy
reading at production scale, so prefer off-peak hours (the PostgreSQL
statement timeout can be overridden with `--statement-timeout-seconds`,
default 3600). Exit codes: `0` done; `1` the apply had skips (live-mode
direct roots, the age gate, or busy claims), undeletable paths, or
residual orphan rows — re-running (or a stopped window for the direct
roots) converges, and anything that remains is investigated per printed
id; `2` argument refusal or the database cannot be reached; `3` the
database is not at this build's schema (the tool is a
[schema guest](#schema-ownership-only-the-service-and-database-migrate-migrate):
it never migrates or seeds). In live mode (no stopped-service confirmation)
orphan rows are swept on both backends (bounded write transactions); the
three scale roots are swept live on PostgreSQL only (real advisory
claim), while on SQLite they are reported like the direct roots; deleting
under `notebooks`/`assets` requires a stopped window on both backends.

## Automatic analysis-failure archive

Spreadsheet compiler failures, terminal source-parser failures, and responses from every
structured chat workload that fail the shared JSON contract are recorded under
`<SILICON_NOTEBOOK_STORAGE_DIR>/analysis-artifacts/`. `spreadsheets/<notebook-id>/`
contains replaceable professional-analysis snapshots. `issues/<notebook-id>/<source-id>/
<category>/issue.json` is a source issue's safe metadata record and `payload` is the private
copied upload when a local file was available. Model cases use `issues/<notebook-id-or-
_unscoped>/<case-id>/model_output/issue.json` for content-minimal metadata and keep the complete
request messages, schema hint, and raw response separately in `artifact.json` beside it. Each
failure gets a new random case id rather than overwriting an earlier sample. Files are
best-effort mode `0600`; the directory must receive
the same backup, encryption-at-rest, access-control, and disk-capacity treatment as uploaded
sources. It is not a backup: expiry and source lifecycle intentionally delete it.

Operators inspect records through **User usage overview → Parsing issues** or the admin-only
`GET /api/admin/analysis-issues`; the list can be filtered by `model_area` across `ask`,
`report`, `source`, `knowledge`, `memory`, `knowhow`, and `retrieval`. Complete questions,
messages, schema, and raw output are read only when an administrator explicitly opens one
`model_output` row through `GET /api/admin/analysis-issues/{issue_id}/artifact`. The API never
returns a physical path or hash. Do not grant
the web process or administrators a second mutation path into user notebooks. There are no
admin retry/delete/close controls by design: recovery is a normal user-side source reparse,
which rebuilds the snapshot, marks the matching record resolved, and removes the copied
payload. A source/notebook deletion removes its snapshot, copied payload, and related model
content immediately and redacts the remaining record; issue-list and single-model-case reads
remove expired issue directories. Model cases are not automatically retried or resolved and
remain `open` during retention. The retention
window is `ANALYSIS_FAILURE_RETENTION_DAYS` (default 30 days).
Because a model prompt may contain multi-source evidence and the archive boundary has no
per-source ledger, deleting any source conservatively deletes every `model_output/artifact.json`
for that notebook and redacts its metadata. This is privacy cleanup, not a relevance claim.

For incident diagnosis, start with stable `category`/`code`, `model_area`, `workload_id`,
`failure_kind`, `support_id`, timestamps, `artifact_available`, and the live source link; read
one case's content only when diagnosing that protocol failure. `failure_kind` is
`invalid_json`, `schema_mismatch`, or `repair_rejected`. `artifact_available=false` means the
source copy or model content was unavailable, already resolved/deleted, or cleaned; it is not
permission to read the user's original source or model input by a different path. If a live
record has reached expiry it is already outside the supported read contract even before a
separate filesystem inventory notices cleanup.

## Named editors (share-edit P1)

An editor the owner adds under "点名共享" in the share dialog is one `(user, editor)` grant. Three operational facts:

- **Account merge is blocked by editor grants**: an account holding any `user`-principal grant (editor grants
  included) is `blocking` in the account-merge registry, so "合并统一认证账号" lists that category and refuses. Order:
  ask the notebook owner to remove the person under "点名共享", merge, then re-add the kept account. There is no
  automatic migration (it would change who can write the owner's notebook without the owner knowing).
- **Cross-environment sync does not seed personal grants**: the importer skips the source's `user`-principal grants
  (`skipped_user_grants` in the report). Legacy `(user,viewer)`/`(user,admin)` grants seeded into a mirror before
  D16 are not cleaned up; the mirror's owner can revoke them under "点名共享".
- **Rollback**: P1 changes no schema, so rolling back needs no migration. The previous version's three predicates
  read an `editor` row as read-only (no escalation); those notebooks do not show in its notebook list; while the
  rows exist the borrowed-mount "unshared gate" stays closed. Recommended clean-up after rolling back (safe online,
  the same statement on PostgreSQL and SQLite):

  ```sql
  DELETE FROM notebook_grants WHERE principal_type='user' AND role='editor';
  ```

  It does not clear the editors' understanding overlays or observations (unreadable then and harmless, like the
  "kept but invisible after revocation" state); for the same clean-up, have the owner remove the editors in the UI
  **before** rolling back. Legacy `(user, viewer)` and `(user, admin)` rows are untouched.

## Collaboration pulse operations

Run one API worker and one instance for this deployment. Pulse epochs, revisions,
presence and the owner-change ring are process-local. They are hints, not distributed
subscriptions. Alternating instances can make a browser see repeated epoch resets;
the browser stops automatic synchronization on an epoch return and reports
`协作同步暂不可用`. Check worker/instance routing, correct the deployment, then reopen
the notebook. Do not interpret an empty presence list as an access audit.

The server derives a slower poll interval from recent connection-pool statistics
without a SQL probe. Presence expiry follows that interval. Inspect pool saturation
and request latency before changing thresholds; use the explicit, disposable
`scripts/bench_collab_pulse.py` workflow for load evidence. Checkout latency includes
connection creation and validation as well as waiting; it is not a pure lock-wait
measurement. Exact controls and defaults belong to
[the pulse contract](./product-and-api.md#collaboration-pulse).

Non-owner changes are submitted to a bounded single-worker activity writer after
successful writes; queue-full and write-failure diagnostics contain no content.
They mean the history can be incomplete, not that the user's write failed. Recovery
purges expired history using the configured retention period. Owner history is
transient, CLI writes are not captured, and this history is not compliance auditing.
Deleting a notebook removes its activity; account removal/merge retains the actor
audit reference. Activity is local and does not transfer or synchronize.

This feature has no deployment toggle. To take it offline, deploy a reviewed code
change that disables detail eligibility; existing tables still belong to the upgraded
schema. SQLite migrations are forward-only and PostgreSQL rejects a newer ledger:
rolling back an older binary therefore requires restoring its pre-upgrade database
backup (losing later writes), or keeping the upgraded schema with compatible code.
Do not drop the activity table alone to simulate a rollback.

## External authentication enablement and rollback

There is no authentication stage, migration state machine or retirement step. A schema upgrade keeps users, password material and sessions untouched; external authentication is on exactly while an `auth.provider` plugin is configured and enabled with a valid callback configuration (see [External authentication deployment](./deployment-and-configuration.md#external-authentication-deployment)).

Start with the disabled [W3 example](../examples/extensions/w3-auth/README.md). Verify token/userinfo success and failure payloads, immutable subject/non-reassignment, callback registration, PKCE capability, CA trust, session expiry and offboarding responsibility against the real provider. Unit tests use fakes and do not establish real connectivity.

1. Install the plugin, configure the public callback origins and the provider's environment references, and check that the provider usernames (employee numbers) are written the same way as the site `username` values they should match: matching is exact and case-sensitive.
2. Before enabling, make sure at least one active administrator **other than the built-in one** can get in through external login: their username equals their employee number exactly (direct login), or they know their account's password and can link it on their first external login. The built-in administrator `admin` works only while the plugin is disabled; it cannot sign in under external authentication. The `/admin/extensions` switch prechecks before it enables a plugin that provides `auth.provider`: an unusable deployment configuration (anonymous access on, no callback origin, frontend and callback origins differing in scheme or host, production without https) or no such administrator refuses the switch (409) with the reason. The same check runs at startup: a service whose deployment configuration enables such a plugin while no such administrator exists refuses to start (`no_sso_admin`, with the same reason), so disable the plugin, make an administrator and enable it again. The precheck can only confirm the administrator exists; confirming they can actually get in remains yours. Also ask the holders of accounts whose password is shared or known to others to change it before you enable: an account that has never signed in through external login can be linked by anyone who knows its password.
3. Enable the plugin. The login page then shows only the external-login button; local login, registration and self-service password change are refused, and existing local sessions, **your own included**, stop working at once: sign in again through external login.
4. Verify a direct login with a matching account, a link of an older account (username and password) and a new-account creation, then a second login of each.
5. Rollback is disabling the plugin: the site returns to local login with its accounts and passwords as they were. While an administrator can still get in, switch it off on `/admin/extensions`. **When actually locked out** (no administrator can get in through external login) the admin switch is out of reach: set the plugin entry to `enabled = false` in the deployment configuration (the extensions file `EXTENSIONS_CONFIG` names) and restart, then sign in as the built-in administrator. Users created as new accounts by external login have no password, so they cannot log in locally until an administrator resets it.

Fixing a wrong choice or an employee-number change: a user who created a new account instead of linking, and a user whose employee number changed so that the new number could only create a new account (the provider's subject changes with the number and the system does not recognize the same person; the old account has already signed in through external login, so it cannot be linked again), both ask an administrator. In the user overview, open "管理" on the old account's row, choose "合并统一认证账号", enter the new account's username (the employee number) and click "合并" then "确认合并": the new account is deleted and the old one takes the employee number (all its data stays), the old account's sessions end, and its next external login signs in directly. The merge works only while the new account owns no data at all; otherwise the categories and counts are listed beside the button, and the manual order applies instead: first **disable** the new account and **rename it** to something else (freeing the employee number); then **change the old account's username** to the employee number. Each action deletes the affected users' sessions and is audited. A user who forgot the old password can also get an administrator password reset first, then complete the link step. Once an account has signed in through external login (directly, by being linked or by being created) nobody else can link it by its password; neither an administrator rename nor a password reset clears that, so a correction always goes through the merge or the rename order above. Outstanding choices are not durable authority: they expire after `AUTH_TRANSACTION_TTL_SECONDS` and are one-time.

Keep a compatible plugin build and the ability to change the deployment configuration and restart; authentication outages are repaired either by restoring the approved provider/configuration or by disabling the plugin. The built-in administrator works only while the plugin is disabled and is not a backup entry while external authentication is on. Provider offboarding without a trusted lifecycle feed requires an explicit operator-disable process (the administrator disable action above); do not promise immediate detection from browser expiry alone.
