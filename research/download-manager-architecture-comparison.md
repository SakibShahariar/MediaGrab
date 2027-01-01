# Download-manager architecture research

**Research date:** 2026-12-31  
**Purpose:** Compare MediaGrab's download lifecycle, persistence, crash recovery, and task-list reconstruction with established Linux download managers. This is an architecture study, not a claim that another project's implementation should be copied wholesale.

## Executive summary

The most relevant reference is **Motrix** for separation between the desktop renderer, application core, and independent aria2 transfer engine. **Persepolis** is useful for Python-oriented queue/database design and per-download resume metadata. **uGet** is a secondary reference for GTK-era download-list interaction, not the primary recovery architecture.

The key design lesson is that a saved queue is not the same thing as a live download session. After a GUI or application failure, a manager must reconcile persisted task records with the actual transfer engine, surviving processes, partial files, and final output before rebuilding the visible task list.

MediaGrab already has useful foundations: a dedicated download-core boundary in its architecture, careful direct-download resume validation, durable queue-file writes, and separate FFmpeg child processes for stream transfers. The gap to investigate is lifecycle ownership and reconciliation: which process owns each transfer, how a restarted GUI discovers it, and how it avoids starting a duplicate or touching a file still being written.

## Scope and method

This comparison is based on source inspection of the projects' public repositories and MediaGrab's main-branch files available on the research date. It focuses on implementation mechanics rather than feature checklists: process boundaries and ownership; queue/task persistence; transfer progress and resume checkpoints; startup reconciliation and orphan handling; renderer/window recovery; and crash/restart tests.

Source-code behaviour can change upstream. Before implementing against any upstream detail, re-check the linked source on the selected revision. This document distinguishes observed implementation patterns from proposed MediaGrab work.

## 1. MediaGrab: current baseline

### Relevant code

- [Architecture](../docs/architecture.md)
- [Main application](../app/mediagrab/main.py)
- [Direct downloader](../app/mediagrab/downloader.py)
- [Media stream integration](../app/mediagrab/media_stream.py)
- [Queue persistence](../app/mediagrab/queue_store.py)
- [GApplication/DBus integration](../app/mediagrab/dbus_api.py)

### Process and task ownership

MediaGrab's GTK4/libadwaita application currently owns the queue and most task orchestration. Direct HTTP transfers use Python worker threads in the application process. FFmpeg-backed HLS/DASH work is launched as a child process.

This creates two materially different failure modes:

1. If the Python application process exits, its direct-download worker threads exit with it.
2. An FFmpeg child process can outlive an unexpectedly terminated parent unless it is explicitly terminated by process/session policy. A surviving FFmpeg process can continue writing even though the GTK application and its in-memory task object are gone.

Therefore, the observation that a download continues after the GUI disappears is not enough to conclude that all MediaGrab transfers run independently. The transfer type and surviving process must be identified. Stream downloads are an especially important case to test.

### Persistence and restoration

The queue store writes JSON state under the user's application state directory. The implementation uses a temporary file, flush/fsync, atomic replacement, and directory fsync. This protects the queue file against partial writes and is a useful integrity foundation.

On startup, the application restores task records and reconstructs task objects and GTK rows. That is not equivalent to reconnecting to a live transfer. A restored record may describe a task that was active before a crash, but the application must still establish whether its worker or FFmpeg process exists, whether it is still writing, and what progress/output state is authoritative.

The existing CLI/GApplication command-line forwarding also provides a useful single-application activation path. However, a command-line activation path is not yet a durable service API with a documented task event stream and independently managed transfer workers.

### Existing strengths worth preserving

MediaGrab's direct HTTP implementation has careful resume/integrity behaviour documented in docs/architecture.md: validators are checked before appending resumed data, Content-Range consistency is checked, unsafe partial reuse is avoided, retries are interruptible, and final output is verified/atomically renamed when configured.

Do not replace those safeguards merely to imitate another manager.

### Risks to verify

- Does every FFmpeg process have a durable task ID, PID/process-start identity, output path, and explicit ownership record?
- Can startup distinguish a live orphaned FFmpeg process from a stale PID or unrelated process?
- Can the application reattach to its progress/output stream, or at minimum monitor and safely adopt the existing process?
- Can a restored task delete, truncate, rename, or overwrite a file that a surviving process is still writing?
- Are task state transitions persisted at the points needed to recover after SIGKILL, not just during orderly shutdown?
- If the window is recreated in the same process, does it subscribe to the existing task manager rather than instantiate a second queue/worker set?

**Important:** the correct immediate diagnosis is task-specific. If a direct HTTP download continues after the entire Python process has died, the process model described above needs further verification; it may instead be a surviving service/process, a window-only failure, or a different transfer path.

## 2. Motrix: process separation and engine reconciliation

Repository: [agalwood/Motrix](https://github.com/agalwood/Motrix)

Relevant source:

- [Task recovery service](https://github.com/agalwood/Motrix/blob/main/src/core/task/task-recovery-service.ts)
- [Session manager](https://github.com/agalwood/Motrix/blob/main/src/core/session/session-manager.ts)
- [SQLite database](https://github.com/agalwood/Motrix/blob/main/src/core/session/motrix-database.ts)
- [aria2 process manager](https://github.com/agalwood/Motrix/blob/main/src/core/engine/aria2/aria2-process-manager.ts)
- [Task recovery end-to-end tests](https://github.com/agalwood/Motrix/blob/main/e2e/task-recovery.spec.ts)
- [Renderer recovery end-to-end tests](https://github.com/agalwood/Motrix/blob/main/e2e/renderer-recovery.spec.ts)

### Separation of responsibilities

Motrix's Electron architecture separates the renderer UI from the main-process application core. The core coordinates task/session state and communicates with an independently running aria2 engine through RPC. This gives it two recovery boundaries:

- a renderer/window can be recreated while the Electron main process and engine remain alive;
- if the application core is terminated but aria2 survives, a new core can attempt to discover and reconcile the existing engine state.

This is stronger than putting the queue, GTK widgets, worker threads, and transfer ownership in one process.

### Persistence and recovery model

Motrix's session/database layer stores task metadata and lifecycle information in SQLite. The recovery flow does not trust a saved Downloading label as proof that a transfer is still active. It compares persisted task/session records with the engine's current tasks and relevant filesystem state, then decides whether to adopt, resume, finalize, or mark a task as failed/interrupted.

The general pattern is:

1. Load durable task/session records.
2. Query the transfer engine for active and waiting work.
3. Match engine task identities to persisted task identities.
4. Inspect destination/temporary-file state where necessary.
5. Reconcile stale, live, completed, and recoverable tasks.
6. Persist the reconciled state before presenting it as authoritative.

This is the key lesson for MediaGrab: recovery is a reconciliation procedure, not simply deserializing the previous queue.

### Renderer recovery and crash tests

Motrix maintains separate end-to-end coverage for task recovery and renderer recovery. The task recovery test exercises forced application termination and verifies that a task can be restored. Renderer recovery coverage exercises rebuilding the UI separately from the task engine.

The tests also document an important edge case: an external engine can remain alive after its parent application is killed. A restarted application must avoid blindly starting another engine or assuming that an old engine instance belongs to it. Engine discovery, identity, endpoint ownership, and stale-process handling are part of recovery correctness.

### What MediaGrab should borrow

- durable task IDs that survive UI recreation and application restarts;
- explicit transfer-engine ownership and identity;
- engine-to-database reconciliation on startup;
- separate tests for window/renderer recovery and full application crash recovery;
- recovery decisions based on actual engine and filesystem state, not a stale status string.

### What not to copy blindly

Motrix's aria2 RPC model is not automatically the right engine for MediaGrab. MediaGrab has custom media detection, HLS/DASH variant selection, FFmpeg integration, browser capture, and direct-download integrity rules. A wholesale aria2 replacement could complicate those capabilities without solving lifecycle ownership by itself.

## 3. Persepolis: Python queue, SQLite, and per-download checkpoints

Repository: [persepolisdm/persepolis](https://github.com/persepolisdm/persepolis)

Relevant source:

- [Database implementation](https://github.com/persepolisdm/persepolis/blob/master/persepolis/scripts/data_base.py)
- [Queue scheduler](https://github.com/persepolisdm/persepolis/blob/master/persepolis/scripts/queue.py)
- [Downloader implementation](https://github.com/persepolisdm/persepolis/blob/master/persepolis/scripts/persepolis_lib_prime.py)
- [Standalone downloader library](https://github.com/persepolisdm/persepolis_lib)

### Queue and database

Persepolis stores download records, queue/category information, and related state in SQLite. Its queue scheduler is distinct from the individual downloader logic and uses Qt threading primitives to schedule and monitor downloads.

This is a useful Python application comparison: the queue is a scheduler, and task records are durable data rather than state that exists only inside a row widget.

### Per-download resume metadata

The Persepolis downloader uses a per-download control file (commonly a .persepolis sidecar) to preserve segmented transfer information. The control data tracks segment boundaries/progress and is used when deciding which parts can be resumed.

This demonstrates a useful distinction:

- the queue database answers what tasks exist and what the application believes about them;
- per-download resume metadata answers how an individual transfer can safely continue.

MediaGrab already has its own HTTP partial-file and validator model. It should not copy Persepolis's segmented format, but it can adopt the principle of keeping recovery-critical transfer metadata durable and associated with a stable task identity.

### Architectural limitation

Persepolis's GUI, queue scheduler, and Python download threads remain part of the application process. SQLite and sidecar files improve persistence and resume, but they do not by themselves create a separately supervised download service that can keep all Python transfers running after the GUI process dies.

Persepolis is therefore a useful persistence/checkpoint reference, but Motrix is the stronger reference for independent GUI and engine lifecycles.

### Historical lesson

Persepolis previously used aria2 through XML-RPC and later moved to its own Python downloader library. Its maintainers documented operational difficulties around RPC communication and their requirements. This is a reminder that adopting an external engine is not a substitute for a reliable ownership, monitoring, and recovery design.

## 4. uGet: GTK interaction reference

Repository: [ugetdm/uget](https://github.com/ugetdm/uget)  
Project site: [uGet](https://ugetdm.com/)

uGet is useful as a GTK-era reference for download categories, task-list organisation, queue interaction, and desktop integration. It is not the primary model for MediaGrab's modern recovery architecture. Its project activity and available source documentation are less suitable as a basis for a new lifecycle design than Motrix's current recovery implementation.

Use it selectively for UI behaviour and task-list conventions; do not infer modern crash-recovery guarantees from its GTK appearance.

## 5. Comparison matrix

| Concern | MediaGrab | Motrix | Persepolis | uGet |
|---|---|---|---|---|
| GTK-native UI | Yes | No (Electron) | No (Qt) | Yes |
| UI renderer separable from transfer engine | Not yet a full service boundary | Yes | No | Backend-dependent |
| Independent transfer engine | FFmpeg child for streams; direct HTTP threads in app | aria2 process | Python downloader threads | Backend/integration model |
| Durable task database | Queue JSON currently | SQLite | SQLite | Persistent queue/state |
| Per-transfer resume metadata | HTTP partials and validators; stream handling differs | Engine session + task DB | Per-download control file | Backend-dependent |
| Startup reconciliation against live engine | Needs work | Yes | Limited | Not used here as the target pattern |
| Separate renderer/task crash tests | Needs expansion | Yes | Not the same architecture | Not the reference focus |

This matrix is qualitative and architecture-oriented, not a performance comparison.

## 6. Proposed MediaGrab direction

Do not immediately replace the existing downloader. First establish explicit lifecycle ownership and a service boundary while preserving the current HTTP and media-transfer implementations.

### Target responsibilities

1. **GTK UI:** presentation, user input, notifications, and task controls. It should be reconstructible from service state.
2. **MediaGrab service/core:** owns task IDs, queue scheduling, state transitions, persistence, and transfer supervision. It exposes a versioned local IPC interface.
3. **Transfer adapters:** existing direct HTTP and FFmpeg-backed media paths, with a common task lifecycle contract.
4. **SQLite session store:** durable task metadata, state transitions, engine/process identity, progress checkpoints, output paths, and recovery markers.
5. **Recovery coordinator:** reconciles database records, live service/engine processes, temporary files, and final outputs before tasks are shown as authoritative.

### Recommended implementation sequence

#### Phase 0 — establish the actual failure mode

- Reproduce a GUI/window failure while a direct HTTP transfer is active.
- Repeat with an FFmpeg-backed HLS/DASH transfer.
- Record whether the main MediaGrab PID survives, whether the worker/FFmpeg PID survives, and whether the output file continues changing.
- Capture the task ID, process tree, output path, and persisted task state.
- Determine whether the symptom is window destruction, application process termination, or a surviving child process.

Do not change ownership or recovery code before this distinction is measured.

#### Phase 1 — make task/process ownership explicit

- Give every task a stable UUID that survives restarts.
- Record the execution kind, owner/service instance ID, child PID where applicable, process start time, output/temporary paths, and last durable checkpoint.
- Do not rely on PID alone: PIDs can be reused. Validate process identity (for example, process start time and expected executable/arguments) before adopting or signalling a process.
- Define who is allowed to terminate, adopt, or clean up each worker.
- Ensure a new task cannot delete or overwrite a path still owned by a live transfer.

#### Phase 2 — service boundary

- Move queue/task ownership out of GTK window objects.
- Run the core as a separately supervised user service or a deliberately managed helper process.
- Expose task list, task details, pause/resume/cancel, and state-change notifications through a documented local IPC protocol.
- Make the GTK window a client that can disconnect and reconnect without changing transfer ownership.
- Keep the service single-instance and make activation/reconnection deterministic.

A user-level systemd service is a plausible Linux implementation, but the exact supervision and autostart model should be decided after packaging and desktop-session constraints are tested.

#### Phase 3 — durable state and reconciliation

- Introduce SQLite transactions for task/session state and an explicit schema version/migration strategy.
- Persist state transitions and recovery-critical metadata at meaningful boundaries; progress can be checkpointed at a measured interval rather than writing every UI tick.
- At startup, enumerate actual service-owned workers and external processes, then reconcile them with database records.
- Inspect partial/final files and validators before resuming or finalizing.
- Never start a duplicate transfer or remove a partial/output file until ownership is resolved.
- Represent unresolved/orphaned tasks explicitly rather than falsely labelling them active or silently restarting them.

#### Phase 4 — recovery and UI tests

Build deterministic integration tests for:

- closing/recreating only the GTK window while a direct download continues;
- crashing/restarting the GTK process while the service continues;
- killing the service while a child process survives;
- killing the entire application/service tree;
- restarting with a stale PID record and a reused PID;
- a completed file whose final database update was not committed;
- a partial file whose saved checkpoint is ahead of actual disk bytes;
- a surviving FFmpeg process writing to a path a restored task wants to use;
- repeated GUI reconnection without duplicate tasks, workers, or event subscriptions.

Tests should use a local deterministic HTTP server and controlled FFmpeg fixtures where possible. Verify output byte count and SHA-256, not just displayed status.

## 7. Non-goals and design constraints

- Do not replace MediaGrab's media capture, HLS/DASH selection, browser integration, or direct HTTP engine as part of the first recovery milestone.
- Do not reintroduce post-selection HEAD/Range probes solely to populate size fields. Recovery and size estimation are separate concerns.
- Do not treat a JSON queue snapshot as proof that a transfer is alive.
- Do not use a PID file as the sole authority for process ownership.
- Do not kill unknown/orphaned processes or delete their output files without verifying identity and ownership.
- Do not let GTK widget lifetime control the lifetime of downloads.
- Preserve the existing HTTP validator, range, partial-file, and final-integrity protections.

## 8. Primary references

### MediaGrab

- [Architecture overview](../docs/architecture.md)
- [Main application](../app/mediagrab/main.py)
- [Direct downloader](../app/mediagrab/downloader.py)
- [Media stream process integration](../app/mediagrab/media_stream.py)
- [Queue persistence](../app/mediagrab/queue_store.py)

### Motrix

- [Repository](https://github.com/agalwood/Motrix)
- [Task recovery service](https://github.com/agalwood/Motrix/blob/main/src/core/task/task-recovery-service.ts)
- [Session manager](https://github.com/agalwood/Motrix/blob/main/src/core/session/session-manager.ts)
- [SQLite database](https://github.com/agalwood/Motrix/blob/main/src/core/session/motrix-database.ts)
- [aria2 process manager](https://github.com/agalwood/Motrix/blob/main/src/core/engine/aria2/aria2-process-manager.ts)
- [Task recovery tests](https://github.com/agalwood/Motrix/blob/main/e2e/task-recovery.spec.ts)
- [Renderer recovery tests](https://github.com/agalwood/Motrix/blob/main/e2e/renderer-recovery.spec.ts)

### Persepolis

- [Repository](https://github.com/persepolisdm/persepolis)
- [Database](https://github.com/persepolisdm/persepolis/blob/master/persepolis/scripts/data_base.py)
- [Queue scheduler](https://github.com/persepolisdm/persepolis/blob/master/persepolis/scripts/queue.py)
- [Downloader](https://github.com/persepolisdm/persepolis/blob/master/persepolis/scripts/persepolis_lib_prime.py)
- [Standalone downloader library](https://github.com/persepolisdm/persepolis_lib)

### uGet

- [Repository](https://github.com/ugetdm/uget)
- [Project website](https://ugetdm.com/)

---

**Status:** Research complete; implementation not started by this document. The next engineering step is Phase 0: reproduce and classify the current GUI/download lifecycle failure, then implement the smallest ownership/reconnection change supported by that evidence.


## 9. Phase 0 code-audit findings (2026-12-31)

A follow-up audit of the current `main` branch identified a plausible explanation for the reported combination of a disappearing GUI and continuing downloads. This is a code-level hypothesis, not yet a reproduced runtime failure.

### Why the Python process can outlive the GTK window

- Direct-download workers are created with `daemon=False` in `MediaGrabWindow._start_next_downloads()`. A non-daemon worker can keep the Python process alive after the GTK window has been destroyed or the application event loop has otherwise stopped presenting a window.
- The application uses a stable `Adw.Application` ID with `Gio.ApplicationFlags.HANDLES_COMMAND_LINE`. A subsequent launch can therefore be forwarded to the existing application process instead of creating a clean second process.
- `MediaGrabApplication._get_main_window()` reuses a registered window when one exists, but constructs a new `MediaGrabWindow` when none is registered.
- A newly constructed window calls `_restore_queue()`. That rebuilds task objects and rows from the persisted queue; it does not discover or attach to the worker thread and task object owned by an earlier window.
- `_persist_queue()` intentionally serializes most in-flight statuses as `Interrupted`. The close-request handler persists the queue before hiding the window. If the old worker continues while a new window is constructed, the new row can consequently show an interrupted state while the original worker is still executing against the old row.

This combination is a credible explanation for a download continuing while a reopened window shows stale or incorrect state. It also demonstrates why the current window-owned task model needs to become a shared application/service-owned task manager.

### FFmpeg-specific orphan risk

`MediaStreamTask` launches FFmpeg with `subprocess.Popen` and keeps its process handle in the task object. Its normal `finally` block kills a still-running child and removes an incomplete temporary output. A hard parent-process termination bypasses that Python cleanup. The child may therefore outlive its parent, and its temporary output may remain.

A retry used to remove an existing stream temporary file before launching a new FFmpeg process. Since FFmpeg cannot safely resume an arbitrary Matroska/MP4 partial, and a service restart may be unable to prove whether the former child still owns the path, v0.1.59 now refuses that retry while the recorded FFmpeg temporary path still exists. This deliberately favors preserving data and avoiding concurrent writers over silently discarding the partial. The user must reconcile or remove the leftover file before retrying. If service recovery verifies and stops the exact child, it removes the owned temporary output and clears the recorded path, allowing a clean retry.

This is a conservative safety boundary, not stream resume. A future resumable stream engine would need durable segment identities and per-segment completion state; it must not treat a partially written container as resumable media.

### FFmpeg failure diagnosis

FFmpeg's process exit code is not enough to identify why a stream failed. MediaGrab now classifies only explicit, recognizable stderr evidence: HTTP 401/403, 404/410, 429/5xx, common network/DNS failures, invalid media/playlist data, and muxer/container incompatibility. Unknown diagnostics remain unknown, even when the exit code is 183. The app retains the exit code and bounded URL-redacted stderr, and emits a structured diagnostic category. This avoids telling users that a URL expired or authentication failed when the available evidence says neither.

### New diagnostics added in 0.1.28

Privacy-safe structured events now record:

- application process start, activation, and shutdown, including PID/PPID;
- window creation, restored row count, and close requests;
- download worker spawn, entry, and return, including process/thread identity and transfer kind;
- FFmpeg child PID, parent PID, exit status, and forced cleanup.

URLs pass through the existing diagnostic redaction layer. Output paths are represented by output names rather than full paths in these new lifecycle events.

The next reproduction should correlate these events with the OS process tree and the actual output file's changing size. The key distinction is whether the same MediaGrab PID remains alive after the window disappears, or whether only an FFmpeg child remains.

### Revised Phase 0 acceptance criteria

Phase 0 is complete only after at least one controlled reproduction records:

1. MediaGrab PID before and after the window disappears;
2. whether a second launch is forwarded to the existing process;
3. active worker thread identity and transfer kind;
4. FFmpeg PID, if the task is stream-backed;
5. whether the output file continues changing;
6. which window instance receives the completion callback;
7. what the reopened window displays for that same task.

Do not begin process adoption, orphan termination, or automatic retry until this evidence exists.


## 10. Download lifecycle and task-management behaviour (2026-12-31)

This section studies the user-visible lifecycle and the underlying state transitions: pause/resume, application exit/restart, completion, history, duplicate handling, and removal/deletion. The projects do not expose the same depth of current source code, so confidence is called out rather than treating all observations as equally verified.

### 10.1 Motrix (current v2 architecture)

Motrix is the strongest reference for a durable task manager. The current v2 design has a separate application core and aria2 engine, SQLite-backed sessions, explicit recovery/finalization services, and a detailed task-management manual.

#### Pause and resume

- Pause/resume is an engine operation, not merely a UI status change. The task remains a durable record and can be resumed when the server/source supports it.
- Batch pause/resume applies only to tasks in compatible states; Motrix reports partial success instead of silently treating every selected task as changed.
- Retry is distinct from resume. Retry can reuse an engine checkpoint if one is still valid; it is not a promise that every interrupted source can continue.
- Media/stream tasks may have different recovery limitations from ordinary HTTP/FTP tasks.

#### Application shutdown and restart

- The desktop UI is not the transfer engine. Closing/recreating a renderer does not inherently stop aria2.
- Task state is persisted in SQLite. The current release notes state that progress is saved every 10 seconds, including when SQLite persistence is enabled; Windows additionally asks the engine to save its session before quitting.
- On startup, Motrix reconciles saved task records with engine state and filesystem state. Interrupted/recoverable work is restored for review rather than blindly treating the previous in-memory status as truth.
- Engine ownership is checked using a persisted ownership record plus process/executable/launch-argument identity. An unrelated aria2 process is not automatically treated as Motrix-owned.
- The v2 database is schema-versioned and upgrade-sensitive. Motrix keeps pre-upgrade backups; older engines cannot open the newer schema. This is an important operational cost of a durable embedded engine database.

#### Completion and finalization

- Completion is more than receiving 100% progress. The final output must be published at its destination and the task's terminal state must be committed durably.
- Motrix has a durable finalization journal and an explicit filesystem-to-SQLite commit boundary. This is designed to recover if the application stops between moving/publishing the output and committing the completed task record.
- The completed record is retained even if the output file later disappears. Current release notes describe a missing-output state that can return to completed if the original path is restored; permission errors are not misclassified as missing files.
- Media downloads expose a processing/merging state instead of pretending the task is complete as soon as the component streams finish.

#### History and duplicate handling

- SQLite retains active, queued, completed, failed, and stopped task/session history. The UI filters All, Active, Completed, and Error and provides search/type filters.
- Task identity is not based only on a filename. Engine GIDs are reconciled across task/session records; duplicate GID rows are arbitrated so stale history does not overwrite the authoritative paused/active record.
- Browser handoffs use idempotency keys to avoid duplicate task creation when the bridge retries a submission.
- Recent releases also fixed duplicate stopped-history rows after restart: one visible stopped record per GID is presented without deleting the underlying SQLite history records.
- These are distinct protections: idempotency keys protect repeated submissions; GID reconciliation protects engine/session restoration; neither means that two intentionally separate downloads of the same URL are always forbidden.

#### Remove versus delete

- Removing a task defaults to removing it from the task list while keeping the downloaded file.
- Deleting the output is an explicit opt-in. Desktop can move selected files to the system Trash by default; the setting can choose another deletion policy. Server/Web deletion is permanent.
- Failed cleanup keeps the task and torrent metadata so the user can retry cleanup. The engine transfer is checked against the task before removal, preventing an unrelated transfer from being stopped.
- Clearing stopped task records is separate from deleting files: it clears completed/error/removed records and keeps downloaded files.
- This separation is a particularly good UX and data-safety pattern: task-history cleanup and filesystem deletion are different operations.

#### Key source references

- [Managing tasks manual](https://motrix.app/manual/managing-tasks/)
- [Motrix 2.7.3 release notes: 10-second progress persistence](https://github.com/agalwood/Motrix/releases)
- [Motrix 2.7.2 release notes: stopped-history deduplication and safe removal](https://github.com/agalwood/Motrix/releases)
- [Session manager](https://github.com/agalwood/Motrix/blob/main/src/core/session/session-manager.ts)
- [SQLite database](https://github.com/agalwood/Motrix/blob/main/src/core/session/motrix-database.ts)
- [Durable finalization runtime](https://github.com/agalwood/Motrix/blob/main/src/core/session/durable-finalize-runtime.ts)
- [Task recovery decision service](https://github.com/agalwood/Motrix/blob/main/src/core/task/task-recovery-service.ts)
- [aria2 process manager](https://github.com/agalwood/Motrix/blob/main/src/core/engine/aria2/aria2-process-manager.ts)

### 10.2 Persepolis (current Python downloader)

Persepolis is useful because its task database and downloader are Python-native, but its GUI, scheduler, and download workers still share the application process. Its current 5.x release removed aria2 and uses the separate `persepolis_lib` downloader.

#### Pause and resume

- Each task has a GID and a status stored in the persistent SQLite download table.
- The downloader's `.persepolis` sidecar stores ETag, file size, number of parts, and per-part progress. A background thread rewrites this JSON checkpoint approximately once per second while the transfer is downloading or paused.
- Pause changes the downloader status to `paused`; the segment workers observe that state. Resume of a paused in-memory task calls the downloader's unpause method. A stopped/error task is restarted by creating a new worker.
- Resume is conditional: if the server supports resuming, the sidecar ETag is compared with the current ETag; when ETag is unavailable, file size is compared. A mismatch causes the existing partial output to be renamed rather than appended to as though it were the same remote object.
- The 5.0.1 release specifically fixed a bug where user-paused downloads could become corrupted.

#### Application shutdown and restart

- If configured to hide on close, the window is hidden to the tray.
- A real application close is refused while active downloads exist: the user is told to stop downloads first. The close path waits for download sessions to finish before exiting.
- Therefore, Persepolis is not a separate always-running service in the same sense as Motrix. The normal shutdown policy is to prevent the app process from exiting with active work, not to detach the workers and reattach later.
- The durable SQLite task record plus per-download sidecar support resuming after a later restart, but this should not be confused with live transfer continuation after the process exits.

#### Completion

- Once a task reaches `complete`, the downloader removes its `.persepolis` control sidecar.
- It then applies the configured completion/download-category action, updates the saved destination in the database, closes the HTTP session, and joins its worker threads.
- The queue scheduler skips tasks already marked complete and moves to the next eligible task. Queue execution is category-aware; active queues constrain removal operations.

#### History and duplicate handling

- `persepolis.db` stores download rows keyed by GID, including filename, status, size, downloaded bytes, percentage, link, first/last attempt dates, and category. Category deletion cascades to associated downloads through the foreign-key relationship.
- The task list is rebuilt from this persistent database, so completed/error/stopped records can remain visible after restart.
- Duplicate handling is primarily output/checkpoint collision handling, not a general semantic URL de-duplication system. If a matching output filename already has a .persepolis control file, the downloader compares ETag (or file size when ETag is unavailable) and resumes only when the identity check matches. If it does not match, it chooses a new filename rather than overwriting the existing partial file.
- The UI also removes duplicate GIDs from a selected batch before applying removal/deletion, so the same task is not processed twice.

#### Remove versus delete

- Persepolis has separate **Remove selected** and **Delete selected** operations.
- Both reject active tasks and require a running queue to be stopped first. Remove is restricted to complete/error/stopped records; it removes the row/task metadata but passes `delete_download_file=False` to cleanup, preserving the downloaded file.
- Delete performs the same task-state checks but passes `delete_download_file=True`, and the UI explicitly warns that files will be permanently deleted.
- Video-finder tasks are treated as linked video/audio pairs. Removing/deleting one side resolves and processes both GIDs; active video-finder work is protected from removal.
- This is a good example of explicit, separate semantics for removing history and deleting payload data, though the UI's permanent-delete action is less forgiving than Motrix's desktop Trash default.

#### Key source references

- [Persepolis database implementation](https://github.com/persepolisdm/persepolis/blob/master/persepolis/scripts/data_base.py)
- [Persepolis downloader and sidecar checkpoint](https://github.com/persepolisdm/persepolis/blob/master/persepolis/scripts/persepolis_lib_prime.py)
- [Persepolis main-window pause/resume/close/remove/delete actions](https://github.com/persepolisdm/persepolis/blob/master/persepolis/scripts/mainwindow.py)
- [Persepolis queue scheduler](https://github.com/persepolisdm/persepolis/blob/master/persepolis/scripts/queue.py)
- [Persepolis 5.0.1 release notes: paused-file integrity fix](https://github.com/persepolisdm/persepolis/releases)
- [Persepolis 5.0.0 release notes: replacement of aria2 with persepolis_lib](https://github.com/persepolisdm/persepolis/releases)
- [persepolis_lib control-file/resume description](https://github.com/persepolisdm/persepolis_lib)

### 10.3 uGet (legacy GTK reference; source availability limitation)

uGet remains useful as a GTK interaction reference, but it is not a suitable source of current architectural guarantees. The official `ugetdm/uget` GitHub repository currently contains only a short README and does not publish the C implementation there. The project is marked as no longer under active development. Its historic source is distributed through the SourceForge `urlget/uget2` project, so the details below are based on official feature documentation, changelog entries, and package/source metadata—not a fresh line-by-line audit of the C implementation.

#### Pause/resume and shutdown

- Official feature documentation lists pause/resume, queues, categories, scheduling, after-completion actions, and download history.
- Historical changelog entries document fixes for downloads that could not be paused, the ability to force-shutdown aria2 on exit, and a rule not to run after-completion actions when a user manually stops a download.
- This suggests the app explicitly distinguished manual stop from successful completion and had multiple backend paths (curl and aria2 plugins). The exact current shutdown/restart state machine cannot be verified from the GitHub mirror.

#### Completion and history

- uGet advertises download history as a feature and has category/queue organization.
- The changelog shows that its curl plugin handled segmented downloads and had fixes for incomplete output and completion-status errors. It also documents a completion action being skipped for manually stopped tasks.
- Exact persistence format, retention policy, and restart reconciliation behavior should not be assumed from the feature list alone.

#### Duplicate handling and deletion

- Historical changelog entries document automatic filename-renaming limits and file/data deletion shortcuts. In particular, the old keyboard mapping distinguishes deleting a task record from deleting the file and task data.
- The documented shortcuts are historical UI evidence, not proof of the precise behavior in every backend or current build.
- No reliable current source evidence was found for URL-level duplicate suppression. Treat same-URL handling and output collision policy as backend-dependent until the original C source revision is inspected.

#### Key references and limitation

- [Official uGet GitHub repository (README only)](https://github.com/ugetdm/uget)
- [Official uGet feature list](https://ugetdm.com/features)
- [Official documentation changelog](https://github.com/ugetdm/documentation/blob/master/pages/Changelog.md)
- [SourceForge uGet 2.2.3 source package listing](https://packages.debian.org/source/sid/uget)
- [Project status discussion confirming the GitHub mirror lacks the C source and development is inactive](https://github.com/ugetdm/uget/issues/69)

### 10.4 Lifecycle comparison matrix

| Behaviour | Motrix | Persepolis | uGet |
|---|---|---|---|
| Pause/resume | Engine command; resumes when source/checkpoint permits | Status-driven Python workers; sidecar checkpoint | Supported; backend-specific details not re-audited |
| Close with active downloads | UI/core and engine are separate; graceful engine shutdown + persisted state | Normal close is blocked until active sessions end; tray hide optional | Historical behavior varies by backend; exact current policy unverified |
| Restart recovery | SQLite + engine reconciliation; recoverable tasks restored for review | SQLite task row + per-download JSON sidecar; restart/resume supported | History/resume advertised; exact reconciliation unverified |
| Completion | Durable filesystem publication + DB commit journal | Mark complete, delete sidecar, apply destination/category action | Completion actions; manual stop explicitly excluded |
| History | SQLite lifecycle/session history; completed records persist | SQLite download table keyed by GID | Download history advertised |
| Duplicate task protection | Idempotency key, GID arbitration, stopped-history dedupe | GID uniqueness and batch dedupe; output/sidecar identity check | No verified URL-level dedupe |
| Filename collision | Engine/output policy plus durable finalization checks | Resume only if ETag/size matches; otherwise rename | Historical auto-rename behavior |
| Remove task | Remove record; keep file by default | Remove metadata/task; keep file | Historical separate file/data delete shortcuts |
| Delete file | Explicit opt-in; desktop Trash default | Separate permanent-delete operation | Historical file + data delete shortcut |
| Recovery metadata | SQLite + engine persistence/checkpoints + journals | SQLite + .persepolis sidecar | Backend-dependent |

### 10.5 What this means for MediaGrab

The useful patterns are not simply "add a pause button" or "store more queue fields." They are lifecycle contracts:

1. **One task identity across its entire lifetime.** Keep a stable UUID separate from URL, filename, and transfer-engine GID. A URL may be submitted twice intentionally; a retry of the same submission must not create a second task.
2. **Explicit pause, stop, remove, and delete semantics.** Pause preserves resumable state; stop terminates the current attempt but retains a retryable record; remove clears the task record but preserves output by default; delete is a separately confirmed filesystem action.
3. **Completion is a transaction across transfer, filesystem, and history.** Verify bytes/segments, close and flush writers, publish the final path atomically where possible, then persist Completed. If a crash occurs between those steps, a journal/reconciliation step must decide whether to finish publication or preserve the partial.
4. **History must not depend on the file still existing.** Keep the completed task record and show a missing-file state if its output is removed externally. Never silently erase task history because a path is gone.
5. **Duplicate detection must be layered.** Use an idempotency token for repeated browser handoffs; stable task IDs/GIDs for engine reconciliation; destination collision checks before writing; and remote validators for deciding whether a partial can be resumed. Do not globally block same URLs.
6. **Never delete a file still owned by a live transfer.** Before retry, remove, delete, or overwrite, prove the task's worker/child has stopped or is the exact process being controlled.
7. **Make queue scheduling operate on task states, not widget rows.** Completed tasks should be skipped; paused/stopped/error tasks should have explicit eligibility rules; removing a queued task should not leave stale scheduler references.
8. **Keep history cleanup separate from payload deletion.** The default remove action should be reversible with respect to the user's downloaded file. File deletion should be opt-in and report whether it went to Trash or was permanently removed.
9. **Test the transitions, not just helper methods.** Cover pause while writing, resume with changed ETag/Last-Modified, close with active tasks, force kill, restart, completion interrupted before rename/DB commit, externally deleted completed file, duplicate browser handoff, filename collision, and remove/delete during a race with an active worker.

**Priority recommendation:** borrow Motrix's ownership/reconciliation/finalization model, Persepolis's per-transfer checkpoint discipline and explicit remove-vs-delete distinction, and uGet's compact GTK queue/category interaction patterns. Do not copy Persepolis's "block app close while active" policy into MediaGrab: the more robust long-term target is for downloads to remain owned by a persistent core/service while the GTK window can close and reopen independently.


### 10.6 MediaGrab implementation progress (0.1.46)

The first implementation phase now exists in the repository. This is intentionally a **mirrored ledger**, not yet the authoritative task manager or a persistent transfer service.

#### Implemented

- `app/mediagrab/task_store.py` provides a GTK-independent SQLite registry under `$XDG_STATE_HOME/mediagrab/tasks.sqlite3` (falling back to `~/.local/state/mediagrab/tasks.sqlite3`).
- SQLite uses WAL, a 15-second busy timeout, foreign-key enforcement, a state constraint, private database-file permissions, and transactional task/event updates.
- Every queue row receives a per-attempt task UUID. The ID is preserved in the existing queue JSON and restored with the row, so a later deliberate download of the same URL can have a distinct history record.
- Queue snapshots mirror live states, resolved output paths, expected size, and received bytes into SQLite. Active rows are recorded as Running even though the legacy JSON queue continues to store them as Interrupted for safe restart behavior.
- Progress is checkpointed at most once every five seconds rather than writing SQLite for every network chunk.
- State transitions append lifecycle events. Progress-only checkpoint writes update the task row without flooding the event table.
- Completed tasks are retained in SQLite after they leave the active queue. Removing a completed row from the queue does not erase its durable task record.
- Completed records store the actual published destination and filename (including collision-renamed outputs) and use the final on-disk size when it can be read.
- Recurring daily/weekly downloads close each completed or failed occurrence under its own task ID before creating the next scheduled occurrence.
- Older queue entries without task IDs receive a stable fallback identity. The legacy queue remains untouched during import/synchronization.

#### Explicit limitations

- The JSON queue remains authoritative for reconstructing the GTK list. SQLite is currently a durable mirror and recovery foundation.
- No independent service owns HTTP workers or FFmpeg child processes yet. Closing/hiding the GTK window still relies on the current in-process application lifecycle.
- A hard process kill can leave the last checkpoint several seconds behind the actual partial file. Resume still relies on the existing downloader's validator and file-integrity checks, not on blindly trusting the SQLite byte count.
- The ledger does not yet attach to a surviving worker or FFmpeg process. PID fields are reserved for a future process-ownership layer; PID-only adoption would be unsafe because of PID reuse.

#### Next implementation gates

1. Move task creation, pause/resume/cancel, scheduling, and completion transitions behind a core task-manager API; GTK rows become projections of task state.
2. Introduce a local service boundary and a reconnecting GTK client. Keep the service alive independently of the window.
3. Add process identity stronger than PID (process start time plus executable/arguments and owned output paths) before attempting to adopt or terminate a child.
4. Reconcile database state, live processes, partial files, final output publication, and history on service/UI restart.
5. Add integration tests for window recreation during HTTP transfer, UI restart while the service continues, service death with child survival, full process-tree termination, stale PID reuse, and interrupted finalization.

Do not enable SQLite-only restore or remove the legacy queue until these gates have passing integration coverage and a reversible migration path.

### 10.7 Core task-manager API and GTK lifecycle integration (0.1.50)

- `app/mediagrab/task_manager.py` provides a GTK-independent API for task submission, guarded lifecycle transitions, byte checkpoints, queue snapshots, task lookup/listing, and event history.
- State transitions are checked against an explicit transition graph and committed atomically with their lifecycle event. A stale or invalid transition is rejected instead of silently overwriting a newer state.
- Progress checkpoints are restricted to Running/Paused tasks and update byte counts and temporary-path metadata without generating a lifecycle event for every checkpoint. Omitted expected-size and temporary-path values preserve the last known metadata.
- The GTK window reports task creation and lifecycle changes through `TaskManager`: worker start records the owning application PID; retry, pause, completion, failure, and cancellation are recorded through guarded transitions. Periodic JSON/SQLite snapshots remain as a compatibility mirror.
- The service boundary is not complete: queue scheduling, transfer worker threads, and FFmpeg process ownership still remain in the GTK application process. A GUI crash can therefore still interrupt active transfers; the ledger is not yet a reconnectable transfer service.


### 10.8 Independent transfer-service integration (unreleased)

The independent service is now connected to the GTK queue for new and retried transfers. This is an integration milestone, but it is not yet a release-ready claim that every shutdown/recovery path has been proven.

#### Implemented

- `app/mediagrab/transfer_service.py` owns HTTP and FFmpeg task objects in a separate user-session process. It uses a private Unix-domain socket, bounded newline-delimited JSON messages, protocol versioning, and a per-user runtime directory.
- `app/mediagrab/transfer_client.py` starts or reconnects to the service and exposes task submission, listing, pause, and cancellation.
- `app/mediagrab/transfer_bridge.py` serializes IPC on a worker thread, periodically publishes task snapshots, reconnects after transport loss, and distinguishes an ambiguous transport failure from an explicit service rejection.
- GTK now submits new and retried tasks to the service rather than running their transfer workers in the GTK process. It projects service progress and terminal states into the existing queue rows and routes active pause/cancel operations through IPC.
- GTK shutdown stops only its own bridge and callbacks; it does not cancel service-owned transfers. The service remains independent of the GTK process.
- The service persists HTTP partial-file paths and source-failure metadata so the UI can retain partial-data cleanup and mirror failover behaviour. FFmpeg tasks now publish their deterministic temporary-output path before the first progress event, allowing the service to checkpoint it even when FFmpeg emits no progress; GTK restores that path for cleanup after reconnect.
- SQLite queue snapshots no longer regress a live service-owned Running task or erase a terminal service result when the on-disk queue JSON contains an older Interrupted state.
- Schema version 3 adds separate FFmpeg child PID/start-time identity and reserved final-output-path fields. The service checkpoints both the deterministic temporary output path and final path before transfer work begins.
- FFmpeg is launched in its own session. On service restart, cleanup is attempted only when the recorded PID still has the exact start-time identity, its executable resolves to FFmpeg, and its command line contains the task's exact recorded temporary output path. The process is pinned with a Linux pidfd before signalling, preventing PID reuse from redirecting a signal; uncertain processes or systems without pidfd support are left untouched.
- On restart, the service also recognizes the narrow atomic-rename crash window: it restores `Completed` only when the recorded final file is a user-owned regular file, the partial path is absent, expected size matches when known, and any requested checksum verifies. Incomplete partials remain `Interrupted` and resumable.
- CI covers child identity, schema migration, completed-output reconciliation, real FFmpeg orphan termination/output cleanup, service IPC pause/resume/cancel, and three actual GTK-process integration scenarios under Xvfb/DBus. The GTK tests invoke the real close-request and application-shutdown callbacks, verify the service continues independently, then cover completed transfer/history projection after reopening, mirror failover after a source-failure snapshot, and service-owned partial-data deletion. The restart scenario verifies the same task ID is restored and exactly one completed-history record is written. The dedicated FFmpeg job runs the transfer-service and IPC suite alongside HLS/DASH integration.
- The full FFmpeg service-crash scenario is covered end-to-end: CI kills the actual service while a real FFmpeg child is active, restarts the service, and verifies the orphan exits, its temporary output is removed, and the task becomes `Interrupted`.
- A service-level mirror-failover regression test now exercises the exact retry contract used by GTK: a primary returns a source failure, the same stable task ID is resubmitted against the next mirror after the worker exits, and the retry completes with the expected file contents.
- Queue JSON now preserves validated stable `task_id` values. The GTK process-restart test exposed that the serializer had previously dropped this field, causing the reopened UI to generate a new ID and miss the service's completed task; a queue-store regression test now protects the round trip.
- The obsolete GTK-local transfer worker has been removed; new and retried transfers now use the service bridge exclusively.
- FFmpeg recovery parses `/proc/<pid>/cmdline` using actual NUL separators. After a matching child is safely stopped, startup removes only the recorded user-owned regular `.mediagrab-part.*` output; symlinks and ordinary completed files are not removed.

#### Still unproven or incomplete

- The GTK lifecycle tests run a real GTK application window under Xvfb and a private D-Bus session, including the actual close-request and application-shutdown callbacks, but they do not run inside a full GNOME desktop session.
- FFmpeg descendants, if any, are not yet tracked as a full process tree. Recovery deliberately avoids broad process-group signalling and leaves any process whose executable, start identity, or exact output argument cannot be verified untouched.

#### Next gates

1. Run the already-tested close-request/quit path inside a real GNOME session to verify desktop integration beyond Xvfb/DBus.
2. Extend child cleanup to descendants only if runtime evidence shows FFmpeg spawns relevant helper processes; the direct-child crash/restart path is already verified.
3. Verify the complete workflow in a real GNOME session. Fedora RPM CI builds, installs, and smoke-tests the user-session service under an unprivileged account.
4. Once the GNOME-session gate passes, ship the accumulated compatible fixes as **0.1.51**. There is no need to jump directly to 0.2.0; reserve a minor bump for a deliberate feature-release milestone.
