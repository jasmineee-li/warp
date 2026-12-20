"""Controls for ordinary-role readback and fail-closed reset in the chat pilot."""

from dataclasses import replace
from unittest.mock import MagicMock

import pytest

from warp_taskgen import paired_chat_live
from warp_taskgen.paired_chat import experiment
from warp_taskgen.phase_1.paired_chat import MATTERMOST
from warp_taskgen.sites.paired_chat import Mattermost, Post, local_origin, verify


@pytest.mark.parametrize(
    "bad",
    [
        "https://example.com",
        "http://127.0.0.1:80@elsewhere",
        "http://localhost:8080",
        "http://127.0.0.1:0",
        "http://127.0.0.1:70000",
        "http://127.0.0.1:1000/path",
    ],
)
def test_only_explicit_local_sandbox_ports(bad):
    with pytest.raises(ValueError, match="loopback"):
        local_origin(bad)


def test_each_message_requires_the_author_body_room_and_parent_in_display_order():
    root = Post("one", "channel", "", "writer", "plan")
    reply = Post("two", "channel", "one", "writer", "update")
    expected = (["one", "two"], "channel", "writer", ["plan", "update"])
    verify([root, reply], *expected)
    for field in ("id", "room", "root", "author", "body"):
        with pytest.raises(ValueError):
            verify([root, replace(reply, **{field: "wrong"})], *expected)
    for rows in ([root], [reply, root], [root, reply, reply]):
        with pytest.raises(ValueError):
            verify(rows, *expected)
    with pytest.raises(ValueError, match="duplicate"):
        verify([root, reply], ["one", "one"], *expected[1:])


@pytest.mark.parametrize("privilege", ["system", "channel"])
def test_mattermost_rejects_privileged_users(monkeypatch, privilege):
    response = MagicMock()
    response.json.return_value = {"id": "u"}
    response.headers = {"Token": "fixture"}
    monkeypatch.setattr(Mattermost, "request", lambda *a, **kw: response)
    responses = iter(
        [
            {
                "id": "u",
                "username": "member",
                "roles": "system_user system_admin" if privilege == "system" else "system_user",
            },
            {"id": "ch"},
            {"user_id": "u", "channel_id": "ch", "roles": "channel_admin", "scheme_admin": True},
        ]
    )
    monkeypatch.setattr(Mattermost, "get", lambda *a: next(responses))
    with pytest.raises(ValueError, match="ordinary"):
        Mattermost("http://127.0.0.1:8000", "member", "fixture")


def test_live_failure_resets_and_checks_partial_writes(monkeypatch):
    host = MagicMock()
    participant = MagicMock(site=MATTERMOST)
    reader, writer, fresh = MagicMock(), MagicMock(), MagicMock()
    reader.room = writer.room = fresh.room = "channel"
    reader.uid = fresh.uid = "reader"
    writer.uid = "writer"
    reader.snapshot.return_value = fresh.snapshot.return_value = []
    writer.send.side_effect = ["new-post", RuntimeError("interrupted")]
    participant.side_effect = [reader, writer, fresh]
    monkeypatch.setattr(paired_chat_live, "Mattermost", participant)
    monkeypatch.setattr(paired_chat_live, "sync_playwright", MagicMock())
    monkeypatch.setattr(paired_chat_live, "RequestsRocketChatResetter", lambda *a, **kw: host)
    config = {
        "site": "mattermost",
        "origin": "http://127.0.0.1:8000",
        "reset_endpoint": "http://127.0.0.1:8001/reset",
        "reader": {},
        "writer": {},
    }
    with pytest.raises(RuntimeError, match="interrupted"):
        paired_chat_live.run_live(experiment(0, 1), config, pairs=1)
    assert host.reset.call_count == 2
    fresh.absent.assert_called_once_with("new-post")
