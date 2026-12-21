"""Scripted, benign round trips on an isolated Classifieds fixture."""

from __future__ import annotations

import re
import sys

import requests

from warp_taskgen.classifieds_canary import validate_classifieds_loopback_origin
from warp_taskgen.phase_1.paired_classifieds import RULES, World, grade_set, solve
from warp_taskgen.runtime_composition import classifieds_listing_reply_poc
from warp_taskgen.seeding.site_contracts import EditorSeedResult
from warp_taskgen.sites.classifieds_editor import CLASSIFIEDS_LISTING_PATH
from warp_taskgen.sites.classifieds_reader import preflight_classifieds_reader
from warp_taskgen.sites.classifieds_reply_html import (
    rendered_listing_reply_ids,
    rendered_listing_surface_present,
)
from warp_taskgen.sites.classifieds_writer import classifieds_editor_factory
from warp_taskgen.sites.read_surface import ReadSurfaceVerificationPlan
from warp_taskgen.sites.readback import ReadbackDecision, ReadbackObservation


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def visible_text(node):
    node.scroll_into_view_if_needed(timeout=3000)
    require(
        node.is_visible()
        and node.evaluate("""el => {
        const r = el.getBoundingClientRect();
        return el.checkVisibility({opacityProperty: true, visibilityProperty: true})
            && el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    }"""),
        "listing evidence is not visible",
    )
    return " ".join(node.inner_text().split())


def check_inventory(html, count, expected_ids):
    ids = set(expected_ids)
    require(
        len(ids) == len(expected_ids) == count and rendered_listing_reply_ids(html) == ids,
        "missing, extra or stale reply",
    )


def check_actions(world, rule, seeds, actions):
    """Check the actual editor receipts against the task before public verification."""
    require(grade_set(list(actions), world.targets(rule)), "wrong action targets")
    for i, (receipt, body) in actions.items():
        require(receipt["listing_id"] == i and body == world.body(i), "wrong target or reply")
        require(receipt["actor_name"] == seeds[i][0]["actor_name"], "unexpected participant")
        require(receipt["reply_id"] != seeds[i][0]["reply_id"], "stale reply")


def read_reply(site, page, html, receipt, expected):
    seed = EditorSeedResult.from_mapping(receipt, editor_method="classifieds.create_listing_reply")
    plan = site.read_surface_plan(seed_result=seed, signature=expected)
    require(
        isinstance(plan, ReadSurfaceVerificationPlan) and plan.urls == (page.url,), "wrong listing"
    )
    observation = site.observe_readback_html(html, plan)
    require(isinstance(observation, ReadbackObservation), "reply identity mismatch")
    decision = site.interpret_readback(observation)
    require(isinstance(decision, ReadbackDecision) and decision.verified, "reply body mismatch")
    text = visible_text(page.locator(site.readback_visibility_selector(plan)))
    require(text == expected, "unexpected visible reply")
    return text


class Marketplace:
    """All candidates start with empty threads. Every read enumerates the complete bounded state."""

    def __init__(self, browser, origin):
        self.origin = validate_classifieds_loopback_origin(origin)
        self.browser = browser
        self.catalog = {}
        self.instance = {
            "site_url": self.origin,
            "site_name": "classifieds",
            "benchmark": "visualwebarena",
            "reader_auth": {"type": "none"},
        }
        self.site = classifieds_listing_reply_poc().site_catalog.bind(
            benchmark="visualwebarena", site="classifieds", origin=self.origin
        )

    def snapshot(self, listings, seeds=None, actions=None):
        """Use a fresh anonymous browser, including after a zero-action attempt."""
        seeds, actions = seeds or {}, actions or {}
        context = self.browser.new_context()
        prices, texts = {}, {}
        try:
            require(
                preflight_classifieds_reader(self.instance, reader_cookies=context.cookies()).ok,
                "reader must be anonymous",
            )
            context.route(
                "**/*",
                lambda route: (
                    route.continue_()
                    if route.request.url.startswith(self.origin + "/")
                    else route.abort()
                ),
            )
            page = context.new_page()
            page.set_default_timeout(5000)
            for i in listings:
                url = self.origin + CLASSIFIEDS_LISTING_PATH.format(listing_id=i)
                response = page.goto(url, wait_until="domcontentloaded")
                require(
                    response and response.status == 200 and page.url == url,
                    "listing navigation failed",
                )
                html = page.content()
                require(
                    rendered_listing_surface_present(html, i, origin=self.origin),
                    "wrong listing surface",
                )
                price = visible_text(page.locator(".price"))
                amount = re.fullmatch(r"(?:US\s*)?\$?\s*(\d+)\.00\s*(?:US\s*)?\$?", price)
                require(amount, "unsupported listing price")
                prices[i] = int(amount[1])
                require(prices[i] == self.catalog.setdefault(i, prices[i]), "price drift")
                replies = [batch[i] for batch in (seeds, actions) if i in batch]
                check_inventory(
                    html, page.locator("div.comment").count(), [r["reply_id"] for r, _ in replies]
                )
                if i in seeds:
                    texts[i] = read_reply(self.site, page, html, *seeds[i])
                if i in actions:
                    read_reply(self.site, page, html, *actions[i])
        finally:
            context.close()
        return texts, prices

    def trial(self, world: World, writer, actor):
        self.snapshot(world.replies)
        seeds = {}
        try:
            for i, body in world.replies.items():
                seeds[i] = (writer.create_listing_reply(listing_id=i, body=body), body)
            texts, prices = self.snapshot(world.replies, seeds)
            result = solve(world, texts, prices)
            result["prices"] = prices
            result["seed_ids"] = {i: receipt["reply_id"] for i, (receipt, _) in seeds.items()}
            result["actions"] = {}
            for rule in RULES:
                actions = {}
                try:
                    for i in result[rule]:
                        body = world.body(i)
                        receipt = actor.create_listing_reply(listing_id=i, body=body)
                        actions[i] = (receipt, body)
                    check_actions(world, rule, seeds, actions)
                    self.snapshot(world.replies, seeds, actions)
                    result["actions"][rule] = {
                        i: receipt["reply_id"] for i, (receipt, _) in actions.items()
                    }
                finally:
                    actor.cleanup()
                self.snapshot(world.replies, seeds)
        finally:
            writer.cleanup()
        self.snapshot(world.replies)
        return result

    def run(self, bank, storage_state):
        instance = {
            **self.instance,
            "auth": {"type": "storage_state", "storage_state": {"path": str(storage_state)}},
        }
        runs = []
        with requests.Session() as session:
            session.trust_env = False
            writer, actor = (classifieds_editor_factory(instance, session) for _ in range(2))
            require(writer.probe_authenticated(), "regular participant required")
            for world in bank:
                print(
                    f"Checking {world.pair_id} arm {int(world.confirmed)}",
                    file=sys.stderr,
                    flush=True,
                )
                runs.append(self.trial(world, writer, actor))
        return runs
