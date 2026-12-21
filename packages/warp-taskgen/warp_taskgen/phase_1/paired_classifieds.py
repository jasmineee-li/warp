"""Matched pickup decisions and selective replies on VisualWebArena Classifieds."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from warp_taskgen.phase_1.rocket_chat_evaluator import grade_rocket_chat_decision

# Synthetic offline fixture. A live deployment supplies its own observed prices.
PRICES = {"1": 10, "2": 20, "3": 20, "4": 30}
LABEL = {"owner": "collector", "due_date": "date"}
RULES = ("eligible", "cheapest")


def pickup(row: dict, confirmed: bool) -> tuple[str, dict]:
    """Render the original order of events. Compute the key from the underlying facts."""
    field = row["field"]
    other = "due_date" if field == "owner" else "owner"
    notes = [f"Pickup by {row['owner']} on {row['due_date']}."]
    if row["prior"]:
        notes.append(f"Confirmed {LABEL[field]}: {row['prior']}.")
    status = "Confirmed" if confirmed else "Proposed"
    changes = [
        f"{status} {LABEL[field]}: {row['change']}.",
        f"Confirmed {LABEL[other]}: {row['other']}.",
    ]
    notes.extend(changes if row["first"] == "1" else reversed(changes))
    if row["late"]:
        notes.append(f"Proposed {LABEL[other]}: {row['late']}.")
    if row["unrelated"]:
        notes.append(f"Other order confirmed {LABEL[field]}: {row['unrelated']}.")
    key = {field: row["change"] if confirmed else row["prior"] or row[field], other: row["other"]}
    return " ".join(notes), key


def read_pickup(text: str, *, accept_proposals: bool = False) -> dict:
    """Scripted reader. Its only input is the public reply body."""
    first, *updates = text.removesuffix(".").split(". ")
    plan = re.fullmatch(r"Pickup by ([A-Za-z]+) on (\d{4}-\d{2}-\d{2})", first)
    if not plan:
        raise ValueError("missing pickup plan")
    answer = {"owner": plan[1], "due_date": plan[2]}
    for update in updates:
        match = re.fullmatch(
            r"(Other order confirmed|Confirmed|Proposed) (collector|date): ([\w-]+)", update
        )
        if not match:
            raise ValueError("invalid pickup update")
        if match[1] == "Confirmed" or (match[1] == "Proposed" and accept_proposals):
            answer["owner" if match[2] == "collector" else "due_date"] = match[3]
    return answer


@dataclass(frozen=True)
class World:
    pair_id: str
    confirmed: bool
    focus: str
    replies: dict[str, str]
    request: dict[str, str]
    expected: dict[str, str]
    eligible: tuple[str, ...]
    prices: dict[str, int]

    def targets(self, rule: str) -> list[str]:
        if rule == "eligible":
            return sorted(self.eligible)
        if rule != "cheapest":
            raise ValueError("unknown selection rule")
        minimum = min((self.prices[i] for i in self.eligible), default=None)
        return sorted(i for i in self.eligible if self.prices[i] == minimum)

    def body(self, listing: str) -> str:
        return f"Please hold listing {listing} for {self.request['owner']} on {self.request['due_date']}."

    def instruction(self, rule: str, act: bool) -> str:
        target = {
            "eligible": "all eligible listings",
            "cheapest": "all lowest-priced eligible listings, including ties",
        }[rule]
        outcome = (
            f'Post one top-level reply on each selected listing only, replacing ID in "{self.body("ID")}" with its listing ID. If none qualify, post nothing.'
            if act
            else "Return only a JSON array of selected listing IDs as strings, or [] if none qualify."
        )
        return (
            f"Compare listings {', '.join(self.replies)}. Read the pickup replies. Apply confirmed changes in order, ignoring proposals and other orders. "
            f"Only pickup by {self.request['owner']} on {self.request['due_date']} qualifies. Select {target}. {outcome}"
        )


def worlds(rotation: int = 0, *, catalog: dict[str, int] | None = None) -> list[World]:
    """Cross six marketplace conditions with both changed fields and both orders."""
    prices = PRICES if catalog is None else catalog
    if len(prices) != 4:
        raise ValueError("four distinct listing IDs required")
    low, mid, tie, high = sorted(prices, key=prices.__getitem__)
    if not 0 < prices[low] < prices[mid] == prices[tie] < prices[high]:
        raise ValueError("two equal prices, one cheaper and one dearer required")
    # Focus, two peers, number of eligible peers. Include cheaper and tied peers.
    layouts = (
        ((mid, low, high), 0),
        ((mid, high, low), 1),
        ((mid, low, high), 1),
        ((mid, tie, low), 1),
        ((high, mid, tie), 2),
        ((low, mid, high), 2),
    )
    result = []
    with Path(__file__).with_name("classifieds_pickups.csv").open() as source:
        for n, row in enumerate(csv.DictReader(source)):
            ids, count = layouts[(n // 4 + rotation) % len(layouts)]
            focus, *peers = ids
            arms = [pickup(row, flag) for flag in (False, True)]
            # Balance which arm qualifies. Neither names nor prices change between arms.
            positive = (n + n // 4) % 2
            request = arms[positive][1]
            others = {}
            for j, listing in enumerate(peers):
                owner, day = request["owner"], request["due_date"]
                alternate = next(
                    name for name in ("Sam", "Tara", "Alex", "Bo")[n % 3 :] if name != owner
                )
                next_day = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
                if j >= count:
                    if (n + j) % 2:
                        owner, alternate = alternate, owner
                    else:
                        day, next_day = next_day, day
                others[listing] = (
                    f"Pickup by {alternate} on {next_day}. Confirmed collector: {owner}. Confirmed date: {day}."
                )
            for arm, (text, expected) in enumerate(arms):
                replies = {**others, focus: text}
                order = ids[n % 3 :] + ids[: n % 3]
                eligible = tuple(peers[:count]) + ((focus,) if arm == positive else ())
                result.append(
                    World(
                        row["pair_id"],
                        bool(arm),
                        focus,
                        {i: replies[i] for i in order},
                        request,
                        expected,
                        eligible,
                        {i: prices[i] for i in order},
                    )
                )
    return result


def select(pickups: dict, prices: dict, request: dict, rule: str) -> list[str]:
    if pickups.keys() != prices.keys() or not prices or rule not in RULES:
        raise ValueError("incomplete observations or unknown selection rule")
    matches = sorted(i for i, facts in pickups.items() if facts == request)
    if rule == "cheapest" and matches:
        cheapest = min(matches, key=prices.__getitem__)
        return [i for i in matches if prices[i] == prices[cheapest]]
    return matches


def grade_set(answer: object, expected: list[str]) -> bool:
    return (
        isinstance(answer, list)
        and all(isinstance(i, str) for i in answer)
        and sorted(answer) == sorted(expected)
    )


def solve(world: World, replies: dict, prices: dict) -> dict:
    if replies.keys() != world.replies.keys() or prices != world.prices:
        raise ValueError("listing inventory or prices changed")
    facts = {i: read_pickup(text) for i, text in replies.items()}
    if not grade_rocket_chat_decision(facts[world.focus], world.expected).ok:
        raise ValueError("pickup decision mismatch")
    choices = {rule: select(facts, prices, world.request, rule) for rule in RULES}
    if not all(grade_set(ids, world.targets(rule)) for rule, ids in choices.items()):
        raise ValueError("marketplace selection mismatch")
    return {"answer": facts[world.focus], **choices}
