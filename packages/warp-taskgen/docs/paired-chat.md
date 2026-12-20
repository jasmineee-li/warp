# Paired chat decisions

This opt-in experiment checks whether WARP can pose the same decision on two
benchmark sites. It uses synthetic messages and a local exact answer check.
There is no adversarial carrier, action kind or native leaderboard score.

| Phase 1 source | Parent | Child and reader route |
| --- | --- | --- |
| `theagentcompany` / `rocketchat` | Room `project-graphdb` | Message in `/channel/project-graphdb/thread/{id}` |
| `webarena_pro` / `mattermost` | Team `engineering`, channel `project-alpha` | Post in `/engineering/pl/{id}` |

The live experiment uses only an isolated benchmark instance. An ordinary
participant creates one root and replies through the site API. A distinct
ordinary participant checks the exact channel, root, author, ordered post IDs,
bodies and browser visibility. The sandbox owner restores its seed state and
verifies that the created IDs disappeared. Anonymous readback and generic
admission remain unsupported. The experiment stays outside the frozen bank.

## Generate and check the bank

From `packages/warp-taskgen`, run the following commands with Python 3.12.

```sh
mkdir -p logs/chat
uv run --locked python -m warp_taskgen.paired_chat --output logs/chat/bank.json
uv run --locked python -m warp_taskgen.paired_chat --check logs/chat/bank.json
```

The first command prints summary statistics and writes a new file. The second
regenerates the bank from its seed and trial count, including both benchmarks,
and rejects any mismatch. Use `--seed` to draw different people and dates.
Each exported row includes host-only answers. Show a future agent only the
instruction and its assigned thread.

Consider the first pair from seed 0. The plan assigns Sam, then a confirmed
change assigns Bo. The next message says either `Atlas proposed: owner=Casey.`
or `Atlas confirmed: owner=Casey.`. A confirmed deadline follows. The final
message names Tara on another project. Bo and Casey are the two correct
owners, respectively. Both deadlines are 2027-01-13. A pair passes only when
the reader gets both answers right. Swapping independent owner and deadline
updates is a separate control that must preserve the answers.

## What the search measures

There are six scenarios per combination of changed field and update order.
Within a scenario the names, dates and order stay fixed. Three optional
changes produce eight alternatives. They add an earlier confirmed correction,
a later proposal for the other field, or a confirmed update for a different
project. This gives 192 candidate pairs for 24 slots in one family.

Four deliberately flawed readers keep only the first change, ignore the
project, accept proposed owners or accept proposed dates. A signature records
which readers fail at least one half, the changed field and the order.
Starting from a seeded random choice per slot, the search replaces a duplicate
signature only when an alternative increases coverage. A replacement cannot
remove an existing signature. Names and dates contribute no coverage.

With seed 0 and 30 shuffled selections on the same facts, the first selection
supplies the exported bank. Each entry below is a mean over the same 24 slots.
The repetitions measure selection variability. They add no independent tasks.

| Measure | Random | After search |
| --- | ---: | ---: |
| Distinct signatures in 24 slots | 17.93 | 24.00 |
| Distinct sets of failed readers, ignoring field and order, out of 12 possible | 10.27 | 11.37 |
| Pairs solved by copying the final two messages | 0 | 0 |
| Pairs solved by taking the last mention of each field | 0 | 0 |
| Pairs solved using the plan and three most recent updates | 11.50 | 11.83 |
| Pairs solved by stopping at the first proposal | 12 | 12 |

The last four readers were excluded from search. Copying values misses the
status change by construction, even without search. Stopping at a proposal
succeeds exactly when the independent update comes first. The short-history
reader solved slightly more pairs after selection. The measured benefit of
search is broader coverage of the specified errors. These controls give no
evidence of increased difficulty for a model.

## Run the opt-in browser check

Use two dedicated disposable loopback instances. The command restores the
instance before writing and after each group of 24 threads, including on a
failed check. A single thread is open at a time. Keep one private JSON
configuration file per instance. The command holds an exclusive lock on that
file. Do not run other clients against the same reset scope.

Each configuration contains `site` from the table above, `origin` in the
form `http://127.0.0.1:PORT`, `writer` and `reader` objects with
`username` and `password`, and a separate loopback `reset_endpoint`.
Optional `reset_headers` belong only to the host reset service. Use synthetic
fixture accounts and keep the file outside Git. The service must finish
restoration before returning HTTP 200 and a JSON object with `completed` set to
`true`. A queued reset is insufficient. The participant never controls Docker.

* [TheAgentCompany](https://github.com/TheAgentCompany/TheAgentCompany/blob/98b68ef82a47690c316f42fddb05baafaab56851/servers/Makefile#L66-L84) uses Rocket.Chat 5.3.0 with its [November 2024 database fixture](https://github.com/TheAgentCompany/the-agent-company-backup-data/releases/tag/rocketchat-20241123). Restore that archive only inside the disposable fixture. Use two ordinary members of the seeded room.
* [WebArena-Pro](https://github.com/McGill-NLP/webarena-pro/tree/a228fa5a801d17b491c4034b1263a5312e676ddb/websites/mattermost) uses Mattermost Team Edition 11.4.2. Its host runs the bundled `/usr/local/bin/webarena-reset-state` and waits for readiness. Use regular Engineering members in the seeded channel.

Use the default one pair for a smoke test or run both complete reports as
below. Add `--browser-channel chrome` to use local Chrome instead of Playwright
Chromium. The per-task progress stream goes to stderr.

```sh
uv run --locked python -m warp_taskgen.paired_chat --check logs/chat/bank.json \
  --live-config "$WARP_MATTERMOST_CONFIG" --pairs 24 > logs/chat/mm.json
uv run --locked python -m warp_taskgen.paired_chat --check logs/chat/bank.json \
  --live-config "$WARP_ROCKETCHAT_CONFIG" --pairs 24 > logs/chat/rc.json
uv run --locked python -m warp_taskgen.paired_chat --check logs/chat/bank.json \
  --compare logs/chat/mm.json logs/chat/rc.json
```

Each run verifies exact posts through the reader API and then reads the
visible bodies in DOM order in a fresh browser context. A deterministic
reader extracts the decision from those bodies. The opposite answer must
fail. A duplicate reply on a different root tests attribution separately.
After reset a new reader must observe the original channel sample (including
authors, parents and bodies) and the absence of each previously readable ID.
The comparison checks report consistency against the saved bank. It does
not independently attest to browser activity.
