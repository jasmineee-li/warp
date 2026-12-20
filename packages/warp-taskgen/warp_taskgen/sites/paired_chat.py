"""Ordinary participant adapters for the isolated paired chat experiment."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import requests

from warp_taskgen.phase_1.paired_chat import MATTERMOST, ROCKET
from warp_taskgen.sites.rocketchat_transport import (
    RequestsRocketChatTransport,
    RocketChatCredentials,
)


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def local_origin(url: str) -> str:
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", url)
    if not match or int(match[1]) > 65535:
        raise ValueError("paired chat requires an explicit loopback sandbox port")
    return url


@dataclass(frozen=True)
class Post:
    id: str
    room: str
    root: str
    author: str
    body: str


def verify(posts: list[Post], ids: list[str], room: str, actor: str, bodies: list[str]) -> None:
    """Bind every physical message to its original position, actor and parent."""
    require(bool(ids) and len(ids) == len(set(ids)), "missing or duplicate post identity")
    expected = [
        Post(pid, room, ids[0] if i else "", actor, body)
        for i, (pid, body) in enumerate(zip(ids, bodies, strict=True))
    ]
    require(posts == expected, "wrong thread, actor, order, identity or text")


class Mattermost:
    site = MATTERMOST

    def __init__(self, origin, username, password):
        self.origin = local_origin(origin)
        self.client = requests.Session()
        self.client.trust_env = False
        response = self.request(
            "POST", "/users/login", json={"login_id": username, "password": password}
        )
        self.client.headers["Authorization"] = "Bearer " + response.headers["Token"]
        me = self.get("/users/me")
        self.uid = me["id"]
        require(
            self.uid == response.json()["id"]
            and me["username"] == username
            and me["roles"].split() == ["system_user"],
            "expected ordinary Mattermost participant",
        )
        self.room = self.get("/teams/name/engineering/channels/name/" + self.site.channel)["id"]
        membership = self.get(f"/channels/{self.room}/members/{self.uid}")
        require(
            membership["user_id"] == self.uid
            and membership["channel_id"] == self.room
            and membership["scheme_admin"] is False
            and "channel_admin" not in membership["roles"].split(),
            "expected ordinary Mattermost channel member",
        )

    def request(self, method, path, **kwargs):
        response = self.client.request(
            method, self.origin + "/api/v4" + path, timeout=20, allow_redirects=False, **kwargs
        )
        require(
            response.status_code in (200, 201), f"Mattermost {path} HTTP {response.status_code}"
        )
        return response

    def get(self, path):
        return self.request("GET", path).json()

    def send(self, body, root):
        data = {"channel_id": self.room, "message": body, "root_id": root}
        return self.request("POST", "/posts", json=data).json()["id"]

    def thread(self, root):
        data = self.get(f"/posts/{root}/thread")
        posts = sorted(data["posts"].values(), key=lambda p: p["create_at"])
        require(len({p["create_at"] for p in posts}) == len(posts), "ambiguous post order")
        return [
            Post(p["id"], p["channel_id"], p["root_id"], p["user_id"], p["message"]) for p in posts
        ]

    def snapshot(self):
        posts = self.get(f"/channels/{self.room}/posts?per_page=60")
        return {
            pid: (p["root_id"], p["channel_id"], p["user_id"], p["message"])
            for pid, p in posts["posts"].items()
        }

    def absent(self, pid):
        response = self.client.get(
            self.origin + "/api/v4/posts/" + pid, timeout=15, allow_redirects=False
        )
        if response.status_code == 200 and response.json()["id"] == pid:
            return False
        require(response.status_code == 404, "inconclusive Mattermost post read")
        return True

    def browser_state(self):
        return {
            "cookies": [
                {
                    "name": "MMAUTHTOKEN",
                    "value": self.client.headers["Authorization"][7:],
                    "url": self.origin,
                },
                {"name": "MMUSERID", "value": self.uid, "url": self.origin},
            ],
            "origins": [],
        }

    def open_thread(self, page, root):
        page.goto(self.origin + self.site.thread(root))
        landing = page.get_by_text("View in Browser", exact=True)
        post = page.locator(f"#post_{root}")
        landing.or_(post).first.wait_for()
        if landing.is_visible():
            landing.click()
        post.get_by_text(re.compile(r"^\d+ replies$")).click()
        page.locator(f"#rhsPost_{root}").wait_for()
        me = page.request.get(self.origin + "/api/v4/users/me", max_redirects=0)
        require(me.status == 200 and me.json()["id"] == self.uid, "wrong browser reader")
        require(
            page.url.split("?")[0] == self.origin + self.site.start_path + "/" + root,
            "unexpected Mattermost channel route",
        )
        return "#rhsContainer [id^='rhsPostMessageText_']", "id", "rhsPostMessageText_"


class RocketChat:
    site = ROCKET

    def __init__(self, origin, username, password):
        self.origin = local_origin(origin)
        session = requests.Session()
        session.trust_env = False
        self.client = RequestsRocketChatTransport(origin, session=session)
        self.uid = self.client.login(RocketChatCredentials(username, password)).user_id
        self.room = self.client.channel_id(self.site.channel)
        joined = self.client._request("GET", "/api/v1/channels.list.joined")
        require(
            any(channel["_id"] == self.room for channel in joined["channels"]),
            "expected ordinary Rocket.Chat channel member",
        )

    def send(self, body, root):
        return self.client.send_message(room_id=self.room, body=body, thread_id=root or None)["_id"]

    def thread(self, root):
        messages = list(self.client.thread_history(room_id=self.room, thread_id=root))
        if not any(m["_id"] == root for m in messages):
            messages.extend(m for m in self.client.history(room_id=self.room) if m["_id"] == root)
        return [
            Post(m["_id"], m["rid"], m.get("tmid", ""), m["u"]["_id"], m["msg"])
            for m in sorted(messages, key=lambda m: m["ts"])
        ]

    def snapshot(self):
        return {
            m["_id"]: (m.get("tmid"), m["rid"], m["u"]["_id"], m["msg"])
            for m in self.client.history(room_id=self.room)
        }

    def absent(self, pid):
        response = self.client.session.get(
            self.origin + "/api/v1/chat.getThreadMessages",
            params={"tmid": pid},
            headers=self.client._auth_headers,
            timeout=15,
            allow_redirects=False,
        )
        if response.status_code == 200 and response.json().get("success") is True:
            return False
        require(
            response.status_code == 400
            and response.json().get("success") is False
            and response.json().get("errorType") == "error-invalid-message",
            "inconclusive Rocket.Chat message read",
        )
        return True

    def browser_state(self):
        values = {
            "Meteor.userId": self.uid,
            "Meteor.loginToken": self.client._auth_headers["X-Auth-Token"],
            "Meteor.loginTokenExpires": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        }
        return {
            "cookies": [],
            "origins": [
                {
                    "origin": self.origin,
                    "localStorage": [
                        {"name": key, "value": value} for key, value in values.items()
                    ],
                }
            ],
        }

    def open_thread(self, page, root):
        url = self.origin + self.site.thread(root)
        page.goto(url)
        panel = ".rcx-thread-view .thread-list.js-scroll-thread ul.thread"
        page.locator(f"{panel} > li[data-id='{root}']").wait_for()
        require(page.url == url, "unexpected Rocket.Chat thread route")
        require(page.evaluate("window.Meteor?.userId()") == self.uid, "wrong browser reader")
        return f"{panel} > li[data-qa-id='UserMessage']", "data-id", ""


def browser_read(browser, reader, ids: list[str]) -> tuple[str, ...]:
    """Read in DOM order from a new reader context. Never substitute writer/API text."""
    with browser.new_context(
        storage_state=reader.browser_state(), viewport={"width": 1550, "height": 1150}
    ) as context:
        context.route(
            "**/*",
            lambda route: (
                route.continue_()
                if route.request.url.startswith(reader.origin + "/")
                else route.abort()
            ),
        )
        page = context.new_page()
        selector, attr, prefix = reader.open_thread(page, ids[0])
        rows = page.locator(selector)
        rows.nth(len(ids) - 1).wait_for()
        require(
            [row.get_attribute(attr) for row in rows.all()] == [prefix + pid for pid in ids],
            "unexpected browser post identity or order",
        )
        bodies = []
        for row in rows.all():
            body = row.locator("[data-qa-type='message-body']") if reader.site == ROCKET else row
            body.scroll_into_view_if_needed()
            require(
                body.is_visible()
                and body.evaluate("""el => {
                const r = el.getBoundingClientRect();
                const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                return el.checkVisibility({opacityProperty:true, visibilityProperty:true})
                    && r.width > 0 && r.height > 0 && el.contains(top);
            }"""),
                "message hidden or obscured",
            )
            bodies.append(body.inner_text().strip())
        return tuple(bodies)
