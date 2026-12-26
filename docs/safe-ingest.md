# Safe ingest

Version 1.0 wrote everything in one transaction. When a large first run was killed, by a laptop going to sleep or a scheduler timeout, all the work was lost, the lock file blocked the next run for up to 30 minutes, and then it started from zero. One malformed session file could stop the whole run.

## Use it

Plain `ingest` needs no options. To keep a scheduled run short, give it a time budget in seconds. `0` here stops after one file, to show the behaviour on eight invented sessions:

```
$ python3 hotmem.py ingest --budget 0; echo "exit $?"
stopped at the 0s budget: 1 of 8 changed files read, newest first. Run ingest again to continue
exit 4
$ python3 hotmem.py ingest; echo "exit $?"
ok: 8 files in window, 7 re-indexed, 0.0s
exit 0
```

## How it works

- **Small steps.** Each file is replaced inside a transaction, and ingest commits every 200 files or 5 seconds. A killed run loses at most the last step and never leaves half a session.
- **An honest marker.** While changed files are waiting, the index carries an `incomplete` note, removed only at the very end. Until then `search` prints `INCOMPLETE` and [an empty answer returns 4](freshness-and-exit-codes.md).
- **Newest first.** An interrupted run has already read the sessions you are most likely to look for.
- **A lock with an owner.** The lock file holds the process id and is touched at every commit. On macOS and Linux a lock whose process is gone is taken over at once.
- **Errors stay local.** A file that cannot be read or parsed is counted, reported and tried again next time. The other files are indexed. A broken line inside a file is skipped, the rest of the file is indexed.
- **Offline is not deleted.** If a folder from `HOTMEM_ROOTS` is not there, or a folder cannot be read, its sessions stay in the index until they leave the window.

## Limits

- On Windows, and for a lock made on another machine, a dead lock is recognised only after 30 minutes without a sign of life.
- The budget is checked between files. One very large file can run past it. At least one file is read per run, so repeated runs always finish.
- Take-over of a dead lock is not atomic. If two runs do it in the same instant, SQLite's own locking still protects the data, and one of them may fail with "database is locked".
- The first ingest after an upgrade from 1.0 reads every file again, and more masking makes it slower. Measured on one of our own machines, one day of sessions (14,615 files): 37.4 s with 1.0, 110.0 s with 1.1. A refresh with 4 changed files took 0.9 s.

- Offline sessions are not kept across an upgrade that changes what is stored, such as 1.0 to 1.1: they were masked by older rules. They come back when the folder does.

## Undo

Everything is in one file: delete `~/.hotmem/hotmem.db` and run `ingest` to start over. If you are sure no ingest is running, you can delete `hotmem.db.lock` as well.
