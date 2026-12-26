# Ranking: exact topic first, robots last

Two things push the right session down. A message that repeats one word of your query can outrank the message that contains all of them. And scheduled agents use the same words every day, so one nightly job can fill the whole result list.

## See it

Invented data: one human session about the problem, four runs of a nightly job, two loosely related sessions.

```
$ python3 hotmem.py search "invoice export timeout"
hot search (last 14 days, index built 0 min ago):
- [claude · 2026-12-25T16:26 · 3/3 words] invoice export times out for big customers | The «invoice» «export» «timeout» comes from the PDF step. I moved it to a… | ~/.claude/projects/shop/invoices.jsonl
- [claude · auto · 2026-12-26T20:26 · 3/3 words] Nightly invoice export check 2026-12-20 (+3 similar runs) | «invoice» «export» ok, «invoice» «export» ok, «timeout» count 0 | ~/.claude/projects/shop/nightly0.jsonl
- [extra · 2026-12-26T17:26 · 1/3 words] cart badge shows the wrong count after logout | Fixed: the badge cached the «timeout» value. | ~/synced/laptop-1/cart.jsonl
- [codex · 2026-12-26T14:26 · 2/3 words] write a test for the invoice export queue | write a test for the «invoice» «export» queue | ~/.codex/sessions/2026/12/rollout-1.jsonl
```

With `search --all` the four nightly runs take the first four places and the human session comes fifth.

## How it works

- **Matched words.** The text score of a row is multiplied by the squared share of query words it contains. `3/3 words` shows the count for the best row.
- **Automated runs.** A session is marked `auto` when the log says it was started headless or by a scheduler, or when its first prompt starts like one (`<scheduled-task`, `You are a subagent`, `[cron]`). One reply from a person makes it a normal session again. Its score is multiplied by 0.3.
- **Repeats.** Automated runs with the same title, digits ignored, are folded into the best one with `(+3 similar runs)`. Human sessions are never folded.
- **Cleaner text.** Blocks that the harness injects into a user message are cut out, and the text the person typed after them is now indexed. In 1.0 a message starting with such a block was dropped whole.
- **Codex forks.** A forked Codex session keeps its own id. In 1.0 it was filed under its parent.

Nothing is hidden: automated runs are lower in the list and folded, and `--all` gives every run its own line and full score.

## Limits

- A rare word still weighs more than a common one. In the example above a 1/3 match on a fresh session stands above a 2/3 match.
- Detection relies on fields and phrases current agents write. A scheduler with an unusual prompt and no marker counts as human, and a one-message human chat that starts with "You are an agent" counts as automated.
- A forked Codex session still contains the history copied from its parent, so both can match.
- This is keyword search. A synonym is not a match.

## Undo

Use `search --all`, or set `AUTO_WEIGHT = 1.0` in `hotmem.py`.
