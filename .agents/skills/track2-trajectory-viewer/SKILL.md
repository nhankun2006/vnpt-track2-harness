---
name: track2-trajectory-viewer
description: Capture and view separate local copies of VNPT Track 2 Harbor trajectory versions while track2 runs, including observed retries. Use when a user wants to inspect or preserve Track 2 trajectory logs across retries.
---

# Track 2 trajectory viewer

Start the bundled Python standard-library viewer before the Track 2 command. It reads jobs and archives each distinct observed `agent/trajectory.json` and `agent/attempts/*.json` version outside the jobs tree, then serves the archive on `http://127.0.0.1:8765`. No Harbor, `track2`, job files or submission artifacts are changed. The archive is for local diagnostics; it may contain task data or secrets. Never share it without inspection.

From the repository root, start the viewer and command together, passing the exact user-authorized Track 2 command after `--`:

```bash
python3 .agents/skills/track2-trajectory-viewer/scripts/viewer.py -- track2 run ...
```

The viewer stays open after the command exits; Ctrl-C stops it and terminates a still-running child. Alternatively run the same script without a command to observe Track 2 started separately. To change defaults, pass `--jobs PATH`, `--archive PATH`, or `--port PORT` before `--`. The archive must be separate from the jobs directory. Give the user the URL and archive location, and report command failures.

Polling is best effort: a trajectory created and deleted between scans can be missed, and previously deleted attempts cannot be recovered. UUID-named attempt files restored by TeamAgent improve recovery within a single Harbor process; neither that mechanism nor this viewer guarantees recovery after every crash. Do not claim the archive is complete without evidence. Do not change benchmark configuration or run a new task unless requested.
