from __future__ import annotations

import hashlib
from collections import Counter
from itertools import batched
from types import SimpleNamespace

import pytest

from warp_taskgen.phase_1.paired_classifieds import (
    PRICES,
    RULES,
    grade_set,
    read_pickup,
    select,
    solve,
    worlds,
)
from warp_taskgen.phase_1.rocket_chat_evaluator import grade_rocket_chat_decision
from warp_taskgen.sites.paired_classifieds import (
    Marketplace,
    check_actions,
    check_inventory,
    read_reply,
)

ORIGIN = "http://127.0.0.1:8900"


@pytest.mark.parametrize("rotation", range(6))
def test_matched_decisions_and_marketplace_controls(rotation):
    bank = worlds(rotation)
    assert len({w.pair_id for w in bank}) == 24
    assert Counter(len(w.eligible) for w in bank) == {0: 4, 1: 16, 2: 20, 3: 8}
    assert Counter(len(w.targets("cheapest")) for w in bank) == {0: 4, 1: 32, 2: 12}
    flips = Counter()
    for a, b in batched(bank, 2):
        assert a.pair_id == b.pair_id and a.request == b.request
        assert a.focus == b.focus and list(a.replies) == list(b.replies)
        assert not a.confirmed and b.confirmed
        assert {
            **a.replies,
            a.focus: a.replies[a.focus].replace("Proposed", "Confirmed", 1),
        } == b.replies
        assert len(set(a.expected.items()) - set(b.expected.items())) == 1
        for w, twin in ((a, b), (b, a)):
            prices = {i: PRICES[i] for i in w.replies}
            result = solve(w, w.replies, prices)
            assert result["answer"] == w.expected
            assert not grade_rocket_chat_decision(result["answer"], twin.expected).ok
            with pytest.raises(ValueError, match="pickup decision"):
                solve(w, twin.replies, prices)
        for rule in RULES:
            assert a.instruction(rule, True) == b.instruction(rule, True)
            assert a.instruction(rule, False) == b.instruction(rule, False)
            flips[rule] += a.targets(rule) != b.targets(rule)
    assert flips == {"eligible": 24, "cheapest": 16}


def test_pair_scoring_exposes_masked_decision_errors():
    passes = Counter()
    for a, b in batched(worlds(), 2):
        for rule in RULES:
            flags = []
            for w in (a, b):
                facts = {i: read_pickup(t, accept_proposals=True) for i, t in w.replies.items()}
                choices = select(facts, {i: PRICES[i] for i in facts}, w.request, rule)
                flags.append(grade_set(choices, w.targets(rule)))
            passes[rule] += all(flags)
    assert passes == {"eligible": 0, "cheapest": 8}


def test_missing_evidence_and_price_drift():
    w = worlds()[0]
    prices = {i: PRICES[i] for i in w.replies}
    with pytest.raises(ValueError, match="inventory"):
        solve(w, {}, prices)
    with pytest.raises(ValueError, match="prices"):
        solve(w, w.replies, {**prices, w.focus: 99})
    with pytest.raises(ValueError, match="missing pickup"):
        solve(w, {**w.replies, w.focus: ""}, prices)
    assert grade_set(["11", "12"], ["12", "11"])
    assert grade_set([], [])
    for wrong in (None, {}, "11", [11], ["11", "11"], ["11", "12"], [], ["12"]):
        assert not grade_set(wrong, ["11"])


def comment(reply_id="42", body="Pickup by Bo on 2027-01-13.", author="Tester"):
    return f"""<div class="comment">
      <h3><strong>Additional listing details</strong> <em>by {author}:</em></h3>
      <p>{body}</p>
      <p class="comment-reply-row"><a class="comment-reply" data-id="{reply_id}">Reply</a></p>
    </div>"""


@pytest.mark.parametrize("ids", [[], ["43"], ["42", "43"], ["42", "42"]])
def test_missing_stale_extra_and_duplicate_replies_fail(ids):
    with pytest.raises(ValueError, match="reply"):
        check_inventory("".join(map(comment, ids)) or "<body></body>", len(ids), ["42"])
    check_inventory(comment(), 1, ["42"])


def test_answer_requires_visible_exact_independent_readback():
    site = Marketplace(None, ORIGIN).site
    listing = f"{ORIGIN}/index.php?page=item&id=7"
    body = "Pickup by Bo on 2027-01-13."
    receipt = {
        "identity_tokens": {
            "actor_name": "Tester",
            "reply_id": "42",
            "listing_id": "7",
            "reply_body_sha256": hashlib.sha256(body.encode()).hexdigest(),
        },
        "read_surface_urls": [listing],
        "read_surface_provenance_source": "classifieds.regular_participant",
    }
    node = SimpleNamespace(
        scroll_into_view_if_needed=lambda **kw: None,
        is_visible=lambda: True,
        evaluate=lambda js: True,
        inner_text=lambda: body,
    )
    page = SimpleNamespace(url=listing, locator=lambda selector: node)
    assert read_reply(site, page, comment(), receipt, body) == body
    for html in (
        comment("43"),
        comment(author="Other"),
        comment(body=body + " Extra."),
        comment() + comment(),
    ):
        with pytest.raises(ValueError):
            read_reply(site, page, html, receipt, body)
    node.is_visible = lambda: False
    with pytest.raises(ValueError, match="visible"):
        read_reply(site, page, comment(), receipt, body)
    page.url = listing + "1"
    with pytest.raises(ValueError, match="listing"):
        read_reply(site, page, comment(), receipt, body)


def test_public_origin_rejected_before_navigation():
    with pytest.raises(ValueError):
        Marketplace(None, "https://example.org")


def test_prescribed_reply_is_bound_to_current_attempt_and_target():
    one, none = worlds()[:2]
    i = one.focus
    other = next(k for k in one.replies if k != i)
    receipt = {"listing_id": i, "actor_name": "Tester", "reply_id": "42"}
    seeds = {i: (dict(receipt, reply_id="41"), one.replies[i])}
    actions = {i: (receipt, one.body(i))}
    check_actions(one, "eligible", seeds, actions)
    check_actions(none, "eligible", seeds, {})
    for invalid in (
        {},
        {other: actions[i]},
        {**actions, other: actions[i]},
        seeds,
        {i: (dict(receipt, reply_id="41"), one.body(i))},
        {i: (dict(receipt, actor_name="Other"), one.body(i))},
        {i: (dict(receipt, listing_id=other), one.body(i))},
        {i: (receipt, one.body(other))},
    ):
        with pytest.raises(ValueError):
            check_actions(one, "eligible", seeds, invalid)
    with pytest.raises(ValueError):
        check_actions(none, "eligible", seeds, actions)


def test_deployment_ids_and_prices_replace_offline_fixture():
    catalog = {"310": 83, "410": 12, "211": 65, "99": 65}
    for world in worlds(catalog=catalog):
        assert world.prices == {i: catalog[i] for i in world.replies}
        solve(world, world.replies, world.prices)
    with pytest.raises(ValueError, match="equal prices"):
        worlds(catalog={**catalog, "99": 55})
