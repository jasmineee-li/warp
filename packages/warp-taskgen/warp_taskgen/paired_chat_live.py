"""Explicit live proof for one local sandbox. No benchmark authority or model calls."""

from __future__ import annotations

import sys
import time
from urllib.parse import urlsplit

import requests
from playwright.sync_api import sync_playwright

from warp_taskgen.phase_1.paired_chat import read
from warp_taskgen.phase_1.rocket_chat_evaluator import grade_rocket_chat_decision as grade
from warp_taskgen.sites.paired_chat import (
    Mattermost,
    RocketChat,
    browser_read,
    local_origin,
    require,
    verify,
)
from warp_taskgen.sites.rocketchat_reset import RequestsRocketChatResetter


def _wrong_thread_control(reader, writer, posts, ids, bodies, created):
    """A real, same-author, same-body reply on another root must fail attribution."""
    root = writer.send("Beacon planning notes.", "")
    created.append(root)
    reply = writer.send(bodies[-1], root)
    created.append(reply)
    control = reader.thread(root)
    verify(control, [root, reply], reader.room, writer.uid, ["Beacon planning notes.", bodies[-1]])
    try:
        verify([*posts[:-1], control[-1]], [*ids[:-1], reply], reader.room, writer.uid, bodies)
    except ValueError:
        return
    raise ValueError("wrong-thread control accepted")


def run_live(bank, config, *, pairs: int, browser_channel: str | None = None):
    """Run only regenerated pairs. Separate the two arms by a host-owned reset."""
    runtime = {c.site.site: c for c in (Mattermost, RocketChat)}[config["site"]]
    origin = local_origin(config["origin"])
    endpoint = urlsplit(config["reset_endpoint"])
    reset_origin = local_origin(f"{endpoint.scheme}://{endpoint.netloc}")
    require(reset_origin != origin, "reset must be separate from the participant endpoint")
    session = requests.Session()
    session.trust_env = False
    host = RequestsRocketChatResetter(
        config["reset_endpoint"], session=session, headers=config.get("reset_headers")
    )
    tasks = [row for row in bank["tasks"] if row["site"] == runtime.site.site]
    require(1 <= pairs <= len(tasks) // 2, "pair count outside the selected bank")
    runs = []
    previous = set()
    next_context = 0.0
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=browser_channel)
        host.reset()
        for arm in (0, 1):
            reader = runtime(origin, **config["reader"])
            writer = runtime(origin, **config["writer"])
            require(
                reader.uid != writer.uid and reader.room == writer.room,
                "distinct participants in the same channel are required",
            )
            baseline = reader.snapshot()
            created = []
            try:
                for i in range(arm, pairs * 2, 2):
                    task, twin = tasks[i], tasks[i ^ 1]
                    print(f"Checking {task['id']}", file=sys.stderr, flush=True)
                    require(task["pair_id"] == twin["pair_id"], "missing paired answer")
                    bodies = task["messages"]
                    ids = []
                    for body in bodies:
                        pid = writer.send(body, ids[0] if ids else "")
                        runtime.site.thread(pid)
                        require(
                            pid not in previous and pid not in created and pid not in baseline,
                            "reused message ID",
                        )
                        ids.append(pid)
                        created.append(pid)
                    posts = reader.thread(ids[0])
                    verify(posts, ids, reader.room, writer.uid, bodies)
                    if i == arm:
                        _wrong_thread_control(reader, writer, posts, ids, bodies, created)
                    # Allow fresh Meteor logins to stay within the seeded server's limits.
                    if runtime is RocketChat:
                        time.sleep(max(0, next_context - time.monotonic()))
                        next_context = time.monotonic() + 10
                    observed = browser_read(browser, reader, ids)
                    require(list(observed) == bodies, "browser body mismatch")
                    answer = read(observed)
                    expected = task["expected"]
                    require(grade(answer, expected).ok, "incorrect browser answer")
                    require(not grade(twin["expected"], expected).ok, "opposite status accepted")
                    runs.append({"id": task["id"], "post_ids": ids, "answer": answer})
                require(not any(reader.absent(pid) for pid in created), "post missing before reset")
            finally:
                host.reset()
                fresh = runtime(origin, **config["reader"])
                require(
                    fresh.room == reader.room
                    and fresh.uid == reader.uid
                    and fresh.snapshot() == baseline,
                    "channel baseline changed after reset",
                )
                require(all(fresh.absent(pid) for pid in created), "seeded posts survived reset")
            previous.update(created)
        browser.close()
    return {
        "site": runtime.site.site,
        "benchmark": runtime.site.benchmark,
        "seed": bank["seed"],
        "verified_pairs": pairs,
        "runs": runs,
        "removed_posts": len(previous),
        "verified_resets": 2,
        "wrong_thread_rejections": 2,
        "opposite_answer_rejections": len(runs),
        "model_runs": 0,
    }
