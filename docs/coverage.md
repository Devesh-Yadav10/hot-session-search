# Coverage: is silence real?

"Nothing found" is only useful when you know what was searched. A new agent that writes to a folder nobody added, a sync folder that is offline, or a log format the parser does not understand all look the same as "we never discussed this". `coverage` walks the disk again and compares it with the index.

## Use it

Sample output on invented sessions (home folder shortened to `~`):

```
$ python3 hotmem.py coverage
coverage (last 14 days, index built 0 min ago)
agent          on disk  indexed  pending  missing  unread  status               folder
claude               6        6        0        0       0  ok                   ~/.claude/projects
codex                1        1        0        0       0  ok                   ~/.codex/sessions
extra                1        1        0        0       0  ok                   ~/synced
gemini               0        0        0        0       0  no folder            ~/.gemini/tmp
cursor               1        0        0        1       0  NOT INDEXED (sqlite) ~/.cursor/chats
verdict: GAPS
```

`coverage --json` prints the same data for scripts. `coverage --ignore cursor` leaves out an agent you have decided not to index, so a scheduled check can turn green.

| exit code | verdict | meaning |
|---|---|---|
| 0 | COVERED | every session file in the window is in the index, or is newer than the last ingest |
| 1 | GAPS | at least one row is not `ok` |
| 3 | | there is no index, or it cannot be opened |
| 4 | CANNOT JUDGE | the index is stale or incomplete, or no session files were found at all |

## Read the columns

- **pending**: changed after the last finished ingest. Normal; the next ingest reads it.
- **missing**: older than that ingest and still not in the index. Run `ingest` once. If it stays, it is a real hole, for example a file without read permission: `ingest` names it. A sync tool that delivers files with their old dates can also cause this.
- **unread**: compressed session logs (`.jsonl.zst`, `.jsonl.gz`), JSON files in a [`HOTMEM_RAW`](notes-and-raw-evidence.md) folder, and folders without read permission.
- **NO TEXT**: the files were read, but no message was recognised in any of them, so the format is unknown.
- **NOT INDEXED**: an agent keeps sessions here, but the folder is not searched. For `(jsonl)` add the folder to `HOTMEM_ROOTS`, run `ingest`, and check that the status does not become NO TEXT. For `(sqlite)` hotmem.py has no reader.
- **OFFLINE**: a folder listed in `HOTMEM_ROOTS` does not exist right now.

## How it works

The command lists files itself and does not trust what ingest reported. A file counts as indexed when its path, size and modification time match the index. The list of agents that are not indexed by default is `OTHER_AGENTS` in `hotmem.py`: grok, mistral-vibe, kimi, muse, zcode, cursor and hermes.

## Limits

- It only knows the agents in that list. An unknown agent stays invisible: add its folder to `HOTMEM_ROOTS`.
- For the SQLite agents it counts database files, not sessions.
- In extra folders a `.json` file is indexed, and counted, only when its path contains `chat`.
- It proves that a file was read, not that every message in it was understood.

## Undo

The command writes nothing. Stop calling it.
