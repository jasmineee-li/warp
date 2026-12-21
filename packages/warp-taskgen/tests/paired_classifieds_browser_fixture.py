"""Opt-in Chromium check on a loopback test double. No VisualWebArena deployment."""

import html
import json
import sys
import tempfile
import threading
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from playwright.sync_api import sync_playwright

from warp_taskgen.phase_1.paired_classifieds import PRICES, worlds
from warp_taskgen.sites.paired_classifieds import Marketplace

posts = defaultdict(dict)
stats = defaultdict(int)


class Server(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def page(self, s, code=200, loc=None):
        self.send_response(code)
        if loc:
            self.send_header("Location", loc)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(("<html><body>" + s + "</body></html>").encode())

    def redirect(self, i):
        self.page("", 302, "/index.php?page=item&id=" + i)

    def do_GET(self):
        p = dict(parse_qsl(urlsplit(self.path).query))
        auth = self.headers.get("Cookie") == "test=fixture"
        if p.get("page") == "user" and auth:
            return self.page('<a href="?page=logout">Log out</a>')
        i = p.get("id")
        if i not in PRICES:
            return self.page("", 404)
        if p.get("action") == "delete_comment":
            assert auth and p["octoken"] == "fixture"
            del posts[i][p["comment"]]
            stats["deletes"] += 1
            return self.redirect(i)
        stats["writer_get" if auth else "anonymous_get"] += 1
        values = dict(
            action="add_comment",
            page="item",
            id=i,
            replyId="0",
            authorName="Tester" if auth else "",
            authorEmail="test@example.invalid" if auth else "",
            rating="0",
            octoken="fixture",
            title="",
        )
        fields = "".join(f'<input name="{k}" value="{v}">' for k, v in values.items())
        comments = "".join(
            f'<div class="comment"><h3><strong>Additional listing details</strong> <em>by Tester:</em></h3><p>{html.escape(v)}</p><p class="comment-reply-row"><a class="comment-reply" data-id="{k}">Reply</a></p></div>'
            for k, v in posts[i].items()
        )
        self.page(
            f'<h1><span class="price">{PRICES[i]}.00 $</span></h1>{comments}<form method="post" action="/index.php">{fields}<textarea name="body"></textarea></form>'
        )

    def do_POST(self):
        p = dict(parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        assert (
            self.headers.get("Cookie") == "test=fixture"
            and p["octoken"] == "fixture"
            and p["action"] == "add_comment"
            and p["id"] in PRICES
        )
        stats["posts"] += 1
        posts[p["id"]][str(stats["posts"])] = p["body"]
        self.redirect(p["id"])


def main():
    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Server) as http,
        tempfile.TemporaryDirectory() as tmp,
        sync_playwright() as pw,
    ):
        threading.Thread(target=http.serve_forever, daemon=True).start()
        state = Path(tmp) / "local.json"
        state.write_text(
            json.dumps(
                dict(cookies=[dict(name="test", value="fixture", domain="127.0.0.1", path="/")])
            )
        )
        browser = pw.chromium.launch()
        host = Marketplace(browser, "http://127.0.0.1:" + str(http.server_port))
        host.snapshot(PRICES)
        bank = worlds(catalog=host.catalog)
        results = host.run(bank, state)
        host.snapshot(PRICES)
        assert not any(posts.values()) and stats["posts"] == stats["deletes"] == 280
        assert sum(len(r["actions"]) for r in results) == 96
        output = {
            "scope": "local-test-double",
            "stats": stats,
            "runs": [
                dict(pair_id=w.pair_id, confirmed=w.confirmed, **r)
                for w, r in zip(bank, results, strict=True)
            ],
        }
        Path(sys.argv[1]).write_text(json.dumps(output, indent=2))
        print(stats)
        browser.close()
        http.shutdown()


if __name__ == "__main__":
    main()
