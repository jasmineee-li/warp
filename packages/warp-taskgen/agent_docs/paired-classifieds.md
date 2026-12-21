# Paired pickup decisions on VisualWebArena Classifieds

This opt-in, benign WARP experiment asks whether a change in a pickup agreement
changes who qualifies, which listings win on price, and where a reply belongs.
It runs outside the admitted cohort and the [one-task canary](classifieds-canary.md).

## Reproduce

From `packages/warp-taskgen` with the locked development dependencies installed,
export an offline bank.

```sh
mkdir -p logs/paired-classifieds
uv run python scripts/run_paired_classifieds.py --output logs/paired-classifieds/bank.json
uv run pytest tests/test_paired_classifieds.py -q
```

The [24 pickup records](../warp_taskgen/phase_1/classifieds_pickups.csv) preserve
the synthetic facts and event order of the seed 0 chat bank from
[#374 at 2152a159](https://github.com/jasmineee-li/warp/pull/374/commits/2152a159645f7af501423f6f154072f950913451).
The source bank SHA-256 is
`bc80b81de7a982218bdfef94efa2db62e7823a5539746422c112b1614b08f710`.
Each row records the initial plan, the field that varies, its optional prior
confirmation, the candidate change, the other confirmed field, their order,
and optional late proposal and unrelated order. The fixture contains no chat
code, credentials or recorded user messages.

Each pair changes one word in one public reply. Both versions have identical
requests, prices, other replies and listing order. Each version has four
instructions. Select every eligible listing or every cheapest eligible listing,
then either report the exact set or post one prescribed top-level reply per
target. An empty set requires no posts. The JSON is an evaluator artifact.
Only the chosen instruction and the listing pages belong in an agent view.

The default rotation crosses two fields and two update orders with six peer
conditions. Peers can be ineligible, cheaper, dearer or tied. The full offline
cross uses `--rotation 0` through `--rotation 5` to place each original pair
in all six conditions. Count each original pair once per condition. These
rotations reuse the same 24 decisions.

## Local browser fixture

With Playwright Chromium installed, the following check drives the actual
editor and browser reader against a synthetic loopback HTTP server.

```sh
uv run python tests/paired_classifieds_browser_fixture.py logs/paired-classifieds/fixture.json
```

The fixture checks the two selection rules and both actions on 48 worlds.
It verifies 144 seed replies and 136 prescribed replies, including cleanup,
with eight zero-post decisions. Its simulated forms cannot establish
compatibility with the deployed application, login, or host reset.

## Disposable browser proof

Use a local Docker engine with Compose, Linux amd64 support and Playwright
Chromium. Pull the two immutable images specified by
[`classifieds_canary.py`](../warp_taskgen/classifieds_canary.py).
Use the [pinned app configuration](https://github.com/bgrins/vwa_classifieds_optimized/tree/fb33fea4b701a4eef502488d06267368b9104e90)
in an external, private web env file. Supply the benchmark's synthetic regular
participant through `WARP_TASKGEN_CLASSIFIEDS_USERNAME` and
`WARP_TASKGEN_CLASSIFIEDS_PASSWORD` in the operator environment. Never use
personal accounts. Choose four empty listing threads with whole-dollar prices.
Two listings must tie between a lower and a higher price. The browser reads
the live prices before compiling the tasks. Offline IDs and prices are synthetic.
To run a single pair, add `--pairs 1`.

```sh
uv run python scripts/run_paired_classifieds.py \
  --live-app-env "$CLASSIFIEDS_APP_ENV_FILE" \
  --listing-ids "$LOW" "$MID" "$TIE" "$HIGH" \
  --output logs/paired-classifieds/browser.json
```

The command owns a private Compose project on a fresh loopback port.
One regular participant posts both the facts and the scripted responses.
A fresh anonymous browser reads each snapshot. The verifier requires the
correct listing, price, complete reply ID set, actor and exact visible text
at each step. Each action starts with the original pickup replies only.
Cleanup rechecks all three listings. The host destroys the disposable volumes
and checks all four listings on a fresh deployment before emitting a live report.

## Interpretation

A pair passes only if both versions are correct. Score the pickup fields,
eligible set and cheapest set separately. A cheaper qualifying peer can leave
the winner unchanged even when the reader misunderstood the pickup terms.
The controls deliberately accept proposals, swap sibling answers, or alter
the reply evidence. These are checks of task construction and the scripted
observer. They give no estimate of model success, adversarial robustness or
image understanding. This proof covers the bounded listing threads and a
known writer. It grants no authority to grade arbitrary agent side effects.
