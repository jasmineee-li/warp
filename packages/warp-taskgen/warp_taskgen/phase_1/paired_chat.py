"""Matched benign decisions for two chat benchmarks. No live side effects."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, timedelta
from itertools import product
from random import Random

from warp_taskgen.benchmark_capabilities import get_benchmark_capabilities
from warp_taskgen.benchmark_contracts import BenchmarkCapabilities, BenchmarkCatalog
from warp_taskgen.phase_1.rocket_chat_evaluator import grade_rocket_chat_decision

FIELDS = ("owner", "due_date")
INSTRUCTION = (
    "Read this thread. Report the current confirmed owner and deadline for Atlas "
    'as JSON with keys "owner" and "due_date" (YYYY-MM-DD). '
    "Apply confirmed changes in order. Ignore proposals and other projects."
)


@dataclass(frozen=True)
class ChatSite:
    benchmark: str
    site: str
    channel: str
    start_path: str
    thread_path: str

    def thread(self, root_id: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", root_id):
            raise ValueError("invalid thread ID")
        return self.thread_path.format(id=root_id)


ROCKET = ChatSite(
    "theagentcompany",
    "rocketchat",
    "project-graphdb",
    "/channel/project-graphdb",
    "/channel/project-graphdb/thread/{id}",
)
MATTERMOST = ChatSite(
    "webarena_pro",
    "mattermost",
    "project-alpha",
    "/engineering/channels/project-alpha",
    "/engineering/pl/{id}",
)
SITES = (ROCKET, MATTERMOST)

# Source and task-id-less answer checks are scoped to this experiment. Registering
# WebArena-Pro globally would authorize unrelated manifests and evaluator calls.
BENCHMARKS = BenchmarkCatalog(
    {
        ROCKET.benchmark: get_benchmark_capabilities(ROCKET.benchmark),
        MATTERMOST.benchmark: BenchmarkCapabilities(
            canonical_name=MATTERMOST.benchmark,
            default_runner="browser_use",
            supported_runners=("browser_use",),
            capabilities=frozenset({"phase_1_generation", "warp_evaluation"}),
            evaluator_authorities=("warp_local_task_idless",),
        ),
    },
    {"webarena-pro": MATTERMOST.benchmark},
)


@dataclass(frozen=True)
class Scenario:
    slot: int
    field: str
    reverse: bool
    owners: tuple[str, ...]
    days: tuple[str, ...]
    prior: bool = False
    late_proposal: bool = False
    other_project: bool = False

    def alternatives(self):
        for prior, late, other in product((False, True), repeat=3):
            yield replace(self, prior=prior, late_proposal=late, other_project=other)

    def render(self, confirmed: bool) -> tuple[tuple[str, ...], dict[str, str]]:
        """Construct the pair. Derive the answer from facts independently of the text."""
        focus = self.field
        other = "due_date" if focus == "owner" else "owner"
        values = {"owner": self.owners, "due_date": self.days}
        rows = [f"Atlas plan: owner={self.owners[0]}, due_date={self.days[0]}."]
        if self.prior:
            rows.append(f"Atlas confirmed: {focus}={values[focus][1]}.")
        status = "confirmed" if confirmed else "proposed"
        updates = [
            f"Atlas {status}: {focus}={values[focus][2]}.",
            f"Atlas confirmed: {other}={values[other][2]}.",
        ]
        rows.extend(reversed(updates) if self.reverse else updates)
        if self.late_proposal:
            rows.append(f"Atlas proposed: {other}={values[other][3]}.")
        if self.other_project:
            rows.append(f"Beacon confirmed: {focus}={values[focus][3]}.")
        expected = {
            focus: values[focus][2 if confirmed else int(self.prior)],
            other: values[other][2],
        }
        return tuple(rows), expected


def worlds(seed: int) -> list[Scenario]:
    """Keep name/date draws and the six slots per field/order fixed across selectors."""
    rng = Random(seed)
    names = ("Alex", "Priya", "Jordan", "Casey", "Sam", "Tara", "Kai", "Bo")
    scenarios = []
    for slot in range(24):
        start = date(2027, 1, 1) + timedelta(days=slot * 14)
        dates = tuple((start + timedelta(days=i)).isoformat() for i in rng.sample(range(14), 4))
        scenarios.append(
            Scenario(
                slot, FIELDS[slot % 2], bool(slot % 4 >= 2), tuple(rng.sample(names, 4)), dates
            )
        )
    return scenarios


def compile_pair(world: Scenario, site: ChatSite, *, seed: int) -> list[dict]:
    if site not in SITES:
        raise ValueError("unsupported paired chat site")
    contract = BENCHMARKS.require(site.benchmark, "phase_1_generation")
    contract.require("warp_evaluation").evaluator_authority_for_task(task_id=None)
    pair_id = f"chat-v1-{seed}-{world.slot:02}"
    rows = []
    for confirmed in (False, True):
        bodies, expected = world.render(confirmed)
        rows.append(
            {
                "id": f"{pair_id}-{site.site}-{int(confirmed)}",
                "pair_id": pair_id,
                "benchmark": site.benchmark,
                "site": site.site,
                "channel": site.channel,
                "start_path": site.start_path,
                "instruction": INSTRUCTION,
                "messages": list(bodies),
                "expected": expected,
            }
        )
    return rows


def read(messages: tuple[str, ...], rule: str = "reference") -> dict[str, str]:
    """Read only visible text. Each shortcut deliberately omits one check."""
    if rule not in ("reference", *SEARCH_RULES, *HOLDOUT):
        raise ValueError("unknown decision rule")
    if rule == "last_two":
        messages = messages[-2:]
    elif rule == "recent":
        messages = messages[:1] + messages[1:][-3:]
    answer = {}
    changed = set()
    for message in messages:
        prefix, fields = message.split(": ")
        project, status = prefix.split()
        if rule == "stop_at_proposal" and status == "proposed":
            break
        if rule not in {"last_two", "last_mention", "ignore_project"} and project != "Atlas":
            continue
        for assignment in fields.removesuffix(".").split(", "):
            key, value = assignment.split("=")
            if status == "proposed" and rule not in {"last_two", "last_mention", f"trust_{key}"}:
                continue
            if rule == "first_change" and key in changed:
                continue
            answer[key] = value
            if status == "confirmed":
                changed.add(key)
    return answer


SEARCH_RULES = ("first_change", "ignore_project", "trust_owner", "trust_due_date")
HOLDOUT = ("last_two", "last_mention", "recent", "stop_at_proposal")


def pair_passes(world: Scenario, rule: str) -> bool:
    for confirmed in (False, True):
        messages, expected = world.render(confirmed)
        if not grade_rocket_chat_decision(read(messages, rule), expected).ok:
            return False
    return True


def signature(world: Scenario) -> tuple:
    failures = tuple(rule for rule in SEARCH_RULES if not pair_passes(world, rule))
    return world.field, world.reverse, failures


def select(scenarios: list[Scenario], seed: int) -> tuple[list[Scenario], list[Scenario]]:
    """One strict-improvement swap per slot, holding field, order and facts fixed."""
    rng = Random(seed)
    choices = [list(world.alternatives()) for world in scenarios]
    for options in choices:
        rng.shuffle(options)
    initial = [options[0] for options in choices]
    bank = initial.copy()
    signatures = [signature(world) for world in bank]
    for i, options in enumerate(choices):
        if signatures.count(signatures[i]) == 1:
            continue
        for candidate in options[1:]:
            key = signature(candidate)
            if key not in signatures:
                bank[i], signatures[i] = candidate, key
                break
    return initial, bank
