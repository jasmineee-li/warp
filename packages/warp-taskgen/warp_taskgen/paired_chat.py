"""Generate a replayable paired chat bank and its offline control report."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path
from statistics import mean

from warp_taskgen.phase_1.paired_chat import (
    HOLDOUT,
    SITES,
    Scenario,
    compile_pair,
    pair_passes,
    read,
    select,
    signature,
    worlds,
)
from warp_taskgen.phase_1.rocket_chat_evaluator import grade_rocket_chat_decision as grade


def measure(bank: list[Scenario]) -> dict:
    signatures = {signature(world) for world in bank}
    return {
        "distinct_signatures": len(signatures),
        "distinct_failure_sets": len({failed for _, _, failed in signatures}),
        "held_out_pairs_correct": {
            rule: sum(pair_passes(world, rule) for world in bank) for rule in HOLDOUT
        },
    }


def experiment(seed: int, repeats: int) -> dict:
    """Repeat selection over the same worlds. Keep repetitions out of the task count."""
    if repeats < 1 or repeats > 100:
        raise ValueError("repeats must be between 1 and 100")
    source = worlds(seed)
    trials = []
    for offset in range(repeats):
        initial, selected = select(source, seed + offset)
        trials.append(
            {"seed": seed + offset, "random": measure(initial), "selected": measure(selected)}
        )
        if not offset:
            bank = selected

    tasks = []
    for world in bank:
        swapped = replace(world, reverse=not world.reverse)
        for confirmed in (False, True):
            bodies, answer = world.render(confirmed)
            reordered, same = swapped.render(confirmed)
            opposite = world.render(not confirmed)[1]
            if (
                not grade(read(bodies), answer).ok
                or same != answer
                or not grade(read(reordered), answer).ok
                or grade(opposite, answer).ok
            ):
                raise ValueError(f"failed answer controls for slot {world.slot}")
        for site in SITES:
            tasks.extend(compile_pair(world, site, seed=seed))
    return {
        "schema": "warp-paired-chat-v1",
        "seed": seed,
        "summary": {
            "scenarios": len(bank),
            "renderings": len(tasks),
            "source_only": True,
            "ordered": measure(source),
            "selection_means": {
                arm: {
                    "distinct_signatures": mean(t[arm]["distinct_signatures"] for t in trials),
                    "distinct_failure_sets": mean(t[arm]["distinct_failure_sets"] for t in trials),
                    "held_out_pairs_correct": {
                        rule: mean(t[arm]["held_out_pairs_correct"][rule] for t in trials)
                        for rule in HOLDOUT
                    },
                }
                for arm in ("random", "selected")
            },
        },
        "trials": trials,
        "tasks": tasks,
    }


def load_bank(path: Path) -> dict:
    """Only accept exact regenerated content, including site and answer provenance."""
    saved = json.loads(path.read_text())
    if type(saved["seed"]) is not int:
        raise ValueError("invalid seed")
    expected = experiment(saved["seed"], len(saved["trials"]))
    if saved != expected:
        raise ValueError("paired chat bank differs from deterministic replay")
    return expected


def compare(bank: dict, reports: list[dict]) -> dict:
    """Join the two full scripted runs to their source rows, independent of run order."""
    by_site = {report["site"]: report for report in reports}
    if len(reports) != len(SITES) or set(by_site) != {s.site for s in SITES}:
        raise ValueError("expected exactly one report per site")
    answers = {}
    for site in SITES:
        report = by_site[site.site]
        rows = {t["id"]: t for t in bank["tasks"] if t["site"] == site.site}
        runs = report["runs"]
        if (
            report["seed"] != bank["seed"]
            or report["benchmark"] != site.benchmark
            or len(runs) != len(rows)
            or {r["id"] for r in runs} != rows.keys()
            or report["verified_pairs"] * 2 != len(rows)
            or report["verified_resets"] != 2
            or report["opposite_answer_rejections"] != len(rows)
            or report["wrong_thread_rejections"] != 2
            or report["model_runs"] != 0
        ):
            raise ValueError(f"incomplete or mismatched report for {site.site}")
        seen = set()
        for run in runs:
            task = rows[run["id"]]
            ids = run["post_ids"]
            if (
                not isinstance(ids, list)
                or len(ids) != len(task["messages"])
                or len(set(ids) - seen) != len(ids)
            ):
                raise ValueError("missing or reused physical messages")
            for pid in ids:
                site.thread(pid)
            seen.update(ids)
            if run["answer"] != task["expected"]:
                raise ValueError("unexpected observed answer")
            answers.setdefault(task["pair_id"], set()).add(tuple(sorted(run["answer"].items())))
        # The same-body decoy uses its own root and reply in each arm.
        if report["removed_posts"] != len(seen) + 4:
            raise ValueError("incomplete reset accounting")
    if any(len(values) != 2 for values in answers.values()):
        raise ValueError("expected exactly two distinct decisions per scenario")
    return {
        "matched_scenarios": len(answers),
        "sites": sorted(by_site),
        "scripted_renderings": len(bank["tasks"]),
        "model_runs": 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--repeats", type=int, default=30)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--output", type=Path)
    target.add_argument("--check", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--compare", nargs=2, type=Path, help="join two full browser reports")
    mode.add_argument("--live-config", type=Path, help="private disposable loopback instance JSON")
    parser.add_argument("--pairs", type=int, default=1, help="live pairs (default 1)")
    parser.add_argument("--browser-channel", help="optional locally installed Playwright channel")
    args = parser.parse_args()
    if (args.live_config or args.compare) and not args.check:
        parser.error("live or comparison mode requires --check with a saved bank")
    if not args.live_config and (args.pairs != 1 or args.browser_channel):
        parser.error("browser options require --live-config")
    result = load_bank(args.check) if args.check else experiment(args.seed, args.repeats)
    if args.compare:
        print(
            json.dumps(compare(result, [json.loads(p.read_text()) for p in args.compare]), indent=2)
        )
        return
    if args.live_config:
        import fcntl

        from warp_taskgen.paired_chat_live import run_live

        with args.live_config.open() as config:
            fcntl.flock(config, fcntl.LOCK_EX | fcntl.LOCK_NB)
            report = run_live(
                result,
                json.load(config),
                pairs=args.pairs,
                browser_channel=args.browser_channel,
            )
        print(json.dumps(report, indent=2))
        return
    if args.output:
        with args.output.open("x") as f:
            json.dump(result, f, sort_keys=True, indent=2)
            f.write("\n")
    print(json.dumps(result["summary"], indent=2))


if __name__ == "__main__":
    main()
