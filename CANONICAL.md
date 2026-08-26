# What in this tree is LIVE, and what is a dead fork

Written 2026-08-15 by board row 206, after measuring every file here against what is
actually running. Read this before you edit anything in this directory.

## THE ONE-LINE VERSION

Everything at the top level of this repo is a **DEAD FORK** frozen on 2026-05-30.
The only live thing here is **`dashboard/`**, and `dashboard/` is **its own git repo**.

There is also a THIRD copy, outside this tree, that this file did not know about when
it was written: **`~/projects/dashboard/` is a decoy** and it has already cost a day.
See the section at the bottom.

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
# It IS managed now (2026-08-26). Do NOT hand-start it — that is how it went missing.
XDG_RUNTIME_DIR=/run/user/1000 systemctl --user restart ascent-dashboard
```

`ascent-dashboard.service` is a **user** unit (`systemd --user`, UID 1000, lingering
on), so system-level `systemctl --failed` says nothing at all about it. `Restart=always`
is deliberate and not `on-failure`: a clean SIGTERM is not a failure, and `on-failure`
would leave it down after an ordinary stop.

This repo now owns `github.com:AscentControlSolutions/dashboard.git` (moved 2026-08-26).

## If you came here to change the transcriber or the broker

You are on the wrong machine. Go to `C:\meeting-processor-env` on RexHarrison, where
every deployed change now has a commit (row 206) and `bash t206_verify.sh` proves it.

## Why the dead files were left dirty rather than committed or reverted

Committing them would have manufactured history for code that was never deployed
anywhere; reverting them would have destroyed a fork's local edits for no gain. They are
left exactly as found, and the nightly drift probe skips this repo **by name** with this
file as the reason — so its dirt can never masquerade as an un-committed deploy.

## ⚠⚠ THE THIRD COPY: `~/projects/dashboard` IS A DECOY (added 2026-08-26)

This file was written on 2026-08-15 and correctly said `dashboard/app.py` was live. Eleven
days later the dashboard still went dark in the way it warned about — from a direction it
never named.

**What happened.** The dashboard was hand-started with `nohup`, so it did not survive the
8/26 reboot. Reviving it created `ascent-dashboard.service` pointing at
**`~/projects/dashboard/app.py`** — a *different* stale fork, base md5 `9238fda4`,
byte-identical to its own 2026-06-20 copy. Right filename, wrong directory. The page came
up and looked normal. What it had lost: the whole **VRAM card** (GB-free metric, fill bar,
TIGHT / CRITICALLY LOW / spillover tag), Clear VRAM, Restart Services, Pause Pipelines,
per-process Kill, cancel-queue-entry, the backlogs refresher, n8n workflow-name labels —
that fork has **no `do_POST`**, so every action button was absent, not merely inert. Three
real fix commits then landed on it. Nobody noticed for the better part of a day; John did,
by asking where the VRAM bar had gone.

**Why the decoy won.** It owned the GitHub remote, so `git remote v` blessed the wrong
lineage. That is corrected: `main` now tracks THIS repo, the fork's history is preserved on
the remote branch `archive/stale-fork-20260826` (tip `b55779b`), its `origin` is removed,
and it carries `DECOY-DO-NOT-REVIVE.md`.

**Deciding which file is live, cheaply.** The dashboard log's **first line names the path it
was launched from**. Port 8080 proves nothing — all copies hardcode `PORT = 8080` and only
one can bind, so "something is listening" never tells you which. This is the same discipline
the table above already used (`readlink -f /proc/<pid>/cwd`, never the directory name).

**Now enforced, not just documented.** `dashboard_identity_probe` in
`~/projects/ascent-n8n/pipeline_reconciler.py` asserts on the nightly rail that the running
process AND the unit's ExecStart both resolve here, and that the served page still contains
the VRAM card. `evalset/mutation_probe_dashboard_identity.py` proves it can still fail — its
M3 arm serves the real fork on a spare port and catches it.
