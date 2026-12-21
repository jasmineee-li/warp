"""Export the matched Classifieds bank or prove it on a disposable Compose project."""

from __future__ import annotations

import argparse
import json
import secrets
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import requests
import yaml
from bootstrap_classifieds_writer import mint_classifieds_writer_storage_state
from playwright.sync_api import sync_playwright

from warp_taskgen.classifieds_canary import (
    CLASSIFIEDS_DB_IMAGE,
    CLASSIFIEDS_DB_MANIFEST_DIGEST,
    CLASSIFIEDS_WEB_IMAGE,
    CLASSIFIEDS_WEB_MANIFEST_DIGEST,
    build_compose_overlay_from_values,
)
from warp_taskgen.phase_1.paired_classifieds import PRICES, RULES, solve, worlds
from warp_taskgen.sites.paired_classifieds import Marketplace

WEB = f"{CLASSIFIEDS_WEB_IMAGE}@{CLASSIFIEDS_WEB_MANIFEST_DIGEST}"
DB = f"{CLASSIFIEDS_DB_IMAGE}@{CLASSIFIEDS_DB_MANIFEST_DIGEST}"


@contextmanager
def sandbox(directory, env_file):
    """Only start and destroy a private, random project using the pinned images."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    config = yaml.safe_load(
        build_compose_overlay_from_values(
            site_url=origin,
            network="classifieds",
            web_port=port,
            web_image_ref=WEB,
            db_image_ref=DB,
            app_env_file=str(env_file),
        )
    )
    for service in config["services"].values():
        service["platform"] = "linux/amd64"
    path = directory / "compose.yaml"
    path.write_text(yaml.safe_dump(config))
    project = "warp-pickup-" + secrets.token_hex(8)
    cmd = ["docker", "compose", "--project-name", project, "-f", str(path)]
    try:
        subprocess.run(
            [*cmd, "up", "-d", "--pull", "never", "--no-build", "--wait", "--wait-timeout", "125"],
            cwd=directory,
            check=True,
        )
        with requests.Session() as session:
            session.trust_env = False
            for _ in range(60):
                try:
                    if (
                        session.get(
                            origin + "/index.php?page=login", allow_redirects=False, timeout=2
                        ).status_code
                        == 200
                    ):
                        break
                except requests.RequestException:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("Classifieds did not become ready")
        yield origin
    finally:
        subprocess.run([*cmd, "down", "--volumes"], cwd=directory, check=True)


def prove(args):
    env_file = args.live_app_env
    env_file = env_file.resolve(strict=True)
    if not env_file.is_file() or env_file.is_relative_to(Path(__file__).resolve().parents[3]):
        raise ValueError("the pinned app env file must be external to the checkout")
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        browser = pw.chromium.launch()
        with sandbox(root, env_file) as origin:
            market = Marketplace(browser, origin)
            _, prices = market.snapshot(args.listing_ids)
            bank = worlds(args.rotation, catalog=prices)[: 2 * args.pairs]
            storage = root / "writer.json"
            mint_classifieds_writer_storage_state(origin, storage)
            runs = market.run(bank, storage)
        # Recreate both services from the pinned images and inspect every thread.
        with sandbox(root, env_file) as origin:
            _, restored = Marketplace(browser, origin).snapshot(prices)
            if restored != prices:
                raise ValueError("reset did not restore listing prices")
        browser.close()
    return bank, prices, runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pairs", default=24, type=int, choices=range(1, 25))
    parser.add_argument(
        "--rotation",
        default=0,
        type=int,
        choices=range(6),
        help="Rotate the six peer and price conditions across matched pairs.",
    )
    parser.add_argument(
        "--live-app-env", type=Path, help="Run local Compose proof with this external app env file."
    )
    parser.add_argument(
        "--listing-ids",
        nargs=4,
        help="Four empty threads with one low, two equal middle and one high price.",
    )
    args = parser.parse_args()
    if bool(args.live_app_env) != bool(args.listing_ids):
        parser.error("--live-app-env and --listing-ids must be supplied together")
    if args.live_app_env:
        if len(set(args.listing_ids)) != 4 or any(
            not i.isascii() or not i.isdigit() or i.startswith("0") for i in args.listing_ids
        ):
            parser.error("supply four distinct positive listing IDs")
        bank, prices, runs = prove(args)
    else:
        bank, prices, runs = worlds(args.rotation)[: 2 * args.pairs], PRICES, None
    report = {
        "schema": "warp-paired-classifieds-v1",
        "rotation": args.rotation,
        "prices": prices,
        "worlds": [],
    }
    for world in bank:
        answer = solve(world, world.replies, world.prices)
        tasks = {
            f"{rule}_{'act' if act else 'decide'}": world.instruction(rule, act)
            for rule in RULES
            for act in (False, True)
        }
        report["worlds"].append({**asdict(world), "tasks": tasks, "reference": answer})
    if runs is not None:
        for row, run in zip(report["worlds"], runs, strict=True):
            row["observed"] = run
        report["sandbox"] = {"web": WEB, "db": DB, "golden_reset_verified": True}
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
