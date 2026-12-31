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

`MediaStreamTask` launches FFmpeg with `subprocess.Popen` and keeps its process handle in the task object. Its normal `finally` block kills a still-running child and removes an incomplete temporary output. A hard parent-process termination bypasses that Python cleanup. The child may therefore outlive its parent, and its temporary output may remain. A retry currently removes an existing stream temporary file before launching a new FFmpeg process.

The actual outcome depends on the pipe and process lifecycle, so this is a risk to reproduce, not proof that every surviving stream download is an orphaned FFmpeg process. A future recovery implementation must verify process identity and output ownership before it adopts, terminates, or cleans up anything.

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
