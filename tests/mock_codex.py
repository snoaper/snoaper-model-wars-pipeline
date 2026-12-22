#!/usr/bin/python3 -I
"""Codex app-server stand-in copied into test sandboxes, followed by each test's own response."""
import json
import os
import sys


def receive(method):
    msg = json.loads(sys.stdin.readline())
    assert msg["method"] == method, msg
    return msg


def reply(msg, **result):
    print(json.dumps({"id": msg["id"], "result": result}), flush=True)


def event(method, **params):
    print(json.dumps({"method": method, "params": {"threadId": "thread1", **params}}), flush=True)


def start(ephemeral=True):
    """The handshake. ephemeral=False: a team round, whose session files are kept."""
    if "--version" in sys.argv:
        print("codex-cli 0.0.0-test")
        sys.exit(0)
    assert sys.argv[1:] == ["app-server", "--stdio"]
    reply(receive("initialize"))
    receive("initialized")
    msg = receive("thread/start")
    assert msg["params"]["ephemeral"] is ephemeral and msg["params"]["cwd"] == os.getcwd()
    reply(msg, thread={"id": "thread1", "ephemeral": ephemeral})
    msg = receive("turn/start")
    assert msg["params"]["threadId"] == "thread1"
    reply(msg, turn={"id": "turn1", "status": "inProgress"})
    return msg["params"]["input"][0]["text"]


def finish(text, **usage):
    event("item/completed", item={"type": "agentMessage", "id": "answer", "text": text})
    event("thread/tokenUsage/updated", tokenUsage={"total": usage})
    event("turn/completed", turn={"id": "turn1", "status": "completed"})
    assert not sys.stdin.read()
