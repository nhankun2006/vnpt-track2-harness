---
name: track2-trajectory-viewer
description: Capture and view separate local copies of VNPT Track 2 Harbor trajectory versions while track2 runs, including observed retries. Use when a user wants to inspect or preserve Track 2 trajectory logs across retries.
---

# Track 2 trajectory viewer

Start the bundled archiver before the Track 2 command. It uses Linux inotify events to watch the job files and updates one archive file per observed TeamAgent attempt outside the jobs tree. It creates synthetic viewing-only trials under `.trajectory-archive/harbor-attempts` and runs the installed Harbor View at `http://127.0.0.1:8765`. Synthetic trials have no official result or score. The archiver does not change Harbor, `track2`, job files or submission artifacts. The archive may contain task data or secrets; inspect it before sharing.

From the repository root, start the viewer and command together, passing the exact user-authorized Track 2 command after `--`:

```bash
python3 .agents/skills/track2-trajectory-viewer/scripts/viewer.py -- track2 run ...
```

Harbor View stays open after the command exits; Ctrl-C stops it and terminates a still-running child. Alternatively run the same script without a command to observe Track 2 started separately. To change defaults, pass `--jobs PATH`, `--archive PATH`, `--harbor PATH`, or `--port PORT` before `--`. Harbor must be installed; the default executable is the kit's `.venv/bin/harbor`. The archive must be separate from the jobs directory. Give the user the URL and archive location, and report command failures. Non-ATIF trajectories remain archived but cannot be displayed in Harbor View.

The archive updates the latest observed trajectory while an attempt runs, including after a 429 or normal completion; it does not wait until completion to start saving. A file can still be deleted before the watcher reads an event, events can overflow, and previously deleted attempts cannot be recovered. UUID-named attempt files restored by TeamAgent improve recovery within a single Harbor process. For agents without attempt files, the viewer uses one fallback ID per observed trial lifetime. Do not claim complete recovery without evidence. Do not change benchmark configuration or run a new task unless requested.
