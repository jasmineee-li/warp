"""Independent controls for benign paired chat generation and fixed-size selection."""

import json
from collections import Counter
from dataclasses import replace

import pytest

from warp_taskgen.benchmark_capabilities import get_benchmark_capabilities
from warp_taskgen.paired_chat import experiment, load_bank, main
from warp_taskgen.phase_1.paired_chat import (
    BENCHMARKS,
    HOLDOUT,
    MATTERMOST,
    ROCKET,
    SEARCH_RULES,
    compile_pair,
    pair_passes,
    read,
    select,
    signature,
    worlds,
)
from warp_taskgen.phase_1.rocket_chat_evaluator import grade_rocket_chat_decision as grade
from warp_taskgen.sites.catalog import SiteCatalog


def test_status_is_the_only_intervention_across_all_candidates():
    # Reference table uses the indexed names/dates, never the compiler's proposed answer.
    count = 0
    for source in worlds(0):
        for world in source.alternatives():
            count += 1
            proposed, confirmed = compile_pair(world, ROCKET, seed=0)
            twins = compile_pair(world, MATTERMOST, seed=0)
            assert proposed["pair_id"] == confirmed["pair_id"] == twins[0]["pair_id"]
            assert proposed["instruction"] == confirmed["instruction"] == twins[0]["instruction"]
            diffs = [
                (a, b)
                for a, b in zip(proposed["messages"], confirmed["messages"], strict=True)
                if a != b
            ]
            assert len(diffs) == 1
            assert diffs[0][0].replace("proposed", "confirmed") == diffs[0][1]
            current = {"owner": world.owners[2], "due_date": world.days[2]}
            previous = int(world.prior)
            retained = world.owners[previous] if world.field == "owner" else world.days[previous]
            assert confirmed["expected"] == current
            assert proposed["expected"] == dict(current, **{world.field: retained})
            assert not grade(proposed["expected"], current).ok
            for status, task in enumerate((proposed, confirmed)):
                assert task["messages"] == twins[status]["messages"]
                assert task["expected"] == twins[status]["expected"]
                assert read(tuple(task["messages"])) == task["expected"]
                swapped, expected = replace(world, reverse=not world.reverse).render(bool(status))
                assert swapped != tuple(task["messages"])
                assert read(swapped) == expected == task["expected"]
            assert not pair_passes(world, "last_two")
            assert not pair_passes(world, "last_mention")
    assert count == 192


def test_swaps_improve_coverage_without_changing_the_fact_or_order_quotas():
    source = worlds(0)
    initial, selected = select(source, 0)
    assert len(initial) == len(selected) == 24
    assert len(set(map(signature, initial))) == 15
    assert len(set(map(signature, selected))) == 24
    assert set(HOLDOUT).isdisjoint(SEARCH_RULES)
    assert Counter((w.field, w.reverse) for w in selected) == {
        (field, reverse): 6 for field in ("owner", "due_date") for reverse in (False, True)
    }
    for base, before, after in zip(source, initial, selected, strict=True):
        assert before in base.alternatives()
        assert after in base.alternatives()
    with pytest.raises(ValueError, match="unknown"):
        read((), "invalid")


def test_repeat_count_does_not_multiply_worlds_or_change_the_export():
    run = experiment(0, 3)
    assert len(run["trials"]) == 3
    assert run["tasks"] == experiment(0, 1)["tasks"]
    assert run["tasks"] != experiment(1, 3)["tasks"]
    assert len({row["id"] for row in run["tasks"]}) == 96
    assert set(Counter(row["pair_id"] for row in run["tasks"]).values()) == {4}
    assert len({row["pair_id"] for row in run["tasks"]}) == 24
    assert run["summary"]["ordered"]["distinct_signatures"] == 4
    for trial in run["trials"]:
        assert trial["selected"]["distinct_signatures"] >= trial["random"]["distinct_signatures"]
        assert 0 < trial["selected"]["distinct_failure_sets"] <= 12
    with pytest.raises(ValueError):
        experiment(0, 0)


def test_cli_replay_rejects_content_changes_and_missing_twins(tmp_path, monkeypatch):
    path = tmp_path / "bank.json"
    monkeypatch.setattr("sys.argv", ["paired_chat", "--output", str(path), "--repeats", "1"])
    main()
    result = load_bank(path)
    with pytest.raises(FileExistsError):
        main()
    for key in ("site", "benchmark", "messages", "expected", "start_path", "channel"):
        modified = json.loads(json.dumps(result))
        modified["tasks"][1][key] = "wrong"
        path.write_text(json.dumps(modified))
        with pytest.raises(ValueError, match="replay"):
            load_bank(path)
    result["tasks"].pop()
    path.write_text(json.dumps(result))
    with pytest.raises(ValueError, match="replay"):
        load_bank(path)


def test_explicit_source_cannot_grant_generic_admission():
    with pytest.raises(ValueError, match="unknown benchmark"):
        get_benchmark_capabilities("webarena_pro")
    capabilities = BENCHMARKS.resolve("WebArena-Pro")
    assert capabilities.warp_phase_admission == ("phase_1_generation",)
    assert "mattermost" not in SiteCatalog().sites
    with pytest.raises(ValueError, match="authority"):
        capabilities.evaluator_authority_for_task(task_id="native-task")
    with pytest.raises(ValueError, match="unsupported"):
        compile_pair(worlds(0)[0], replace(ROCKET, benchmark="webarena_pro"), seed=0)
    for site in (ROCKET, MATTERMOST):
        assert site.thread("abc").endswith("/abc")
        for pid in ("", "../abc", "https://foreign", "abc?q=1"):
            with pytest.raises(ValueError):
                site.thread(pid)


def test_comparison_joins_task_ids_and_rejects_false_matches():
    from warp_taskgen.paired_chat import compare

    bank = experiment(0, 1)
    reports = []
    for site in (MATTERMOST, ROCKET):
        runs = [
            {
                "id": row["id"],
                "answer": row["expected"],
                "post_ids": [f"{row['id']}-{i}" for i in range(len(row["messages"]))],
            }
            for row in reversed(bank["tasks"])
            if row["site"] == site.site
        ]
        reports.append(
            {
                "site": site.site,
                "benchmark": site.benchmark,
                "seed": 0,
                "runs": runs,
                "verified_pairs": 24,
                "verified_resets": 2,
                "opposite_answer_rejections": 48,
                "removed_posts": sum(len(r["post_ids"]) for r in runs) + 4,
                "wrong_thread_rejections": 2,
                "model_runs": 0,
            }
        )
    assert compare(bank, reports)["matched_scenarios"] == 24
    with pytest.raises(ValueError, match="one report"):
        compare(bank, [reports[0], reports[0]])
    with pytest.raises(ValueError, match="incomplete"):
        compare(bank, [reports[0], dict(reports[1], runs=runs[:-1])])
    with pytest.raises(ValueError, match="reset"):
        compare(bank, [reports[0], dict(reports[1], removed_posts=1)])
    runs[0]["answer"] = runs[1]["answer"]
    with pytest.raises(ValueError, match="answer"):
        compare(bank, reports)
