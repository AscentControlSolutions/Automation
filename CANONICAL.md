# What in this tree is LIVE, and what is a dead fork

Written 2026-08-15 by board row 206, after measuring every file here against what is
actually running. Read this before you edit anything in this directory.

## THE ONE-LINE VERSION

Everything at the top level of this repo is a **DEAD FORK** frozen on 2026-05-30.
The only live thing here is **`dashboard/`**, and `dashboard/` is **its own git repo**.

## Measured, not assumed (2026-08-15)

| path | lines | last written | live? |
|---|---|---|---|
| `service.py` | 636 | 2026-06-03 | **NO** — the live one is `C:\meeting-processor-env\service.py` on RexHarrison (1,361 lines, NSSM service `MeetingProcessor`). This copy is 725 lines behind. |
| `gpu_logger.py` | 967 | 2026-06-04 | **NO** — the live one is on RexHarrison (1,097 lines). |
| `dashboard/app.py` | 958 | 2026-07-28 | **YES** — serving `:8080` right now. |

Nothing on dnvzombie runs from the top level of this tree: no systemd unit, no docker
container, no process. Confirmed by `readlink -f /proc/<pid>/cwd` for every listener,
which is the only reliable check — never the directory name.

## ⚠ THE TRAP THIS FILE EXISTS TO DEFUSE

`dashboard/` has its **own `.git`** (initial commit 2026-06-20, "Ascent AI dashboard,
secrets externalized"). It is clean and current: its HEAD is the 2026-07-28 commit, and
that commit is byte-identical to the running file.

This parent repo *also* used to track `dashboard/app.py` — at its stale 656-line May
version. That meant **a `git checkout .` or `git reset --hard` run in this directory
would have overwritten the live dashboard with a two-month-old file** and taken `:8080`
down, while `git status` innocently reported it as a modified file.

Row 206 defused it: the parent now `git rm --cached`s `dashboard/` and ignores it. The
files are untouched on disk; the nested repo is the sole owner. **Do not re-add them.**

## If you came here to change the dashboard

```bash
cd ~/projects/meeting-processor/dashboard   # the NESTED repo — commit here
# it has no systemd unit; restart is manual:
setsid nohup python3 app.py </dev/null >> dashboard.log 2>&1 &
```

## If you came here to change the transcriber or the broker

You are on the wrong machine. Go to `C:\meeting-processor-env` on RexHarrison, where
every deployed change now has a commit (row 206) and `bash t206_verify.sh` proves it.

## Why the dead files were left dirty rather than committed or reverted

Committing them would have manufactured history for code that was never deployed
anywhere; reverting them would have destroyed a fork's local edits for no gain. They are
left exactly as found, and the nightly drift probe skips this repo **by name** with this
file as the reason — so its dirt can never masquerade as an un-committed deploy.
