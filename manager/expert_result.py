"""Read one dispatched turn from a registered expert's original Codex chat."""
import argparse
from contextlib import contextmanager
from itertools import count
import json
import os
from pathlib import Path
import stat
import sys
import time
from uuid import UUID

from websockets.exceptions import WebSocketException
from websockets.sync.client import unix_connect


REGISTRY = Path(__file__).with_name("chat-registry.json")
SOCKET = Path.home() / ".codex/app-server-control/app-server-control.sock"


def request(connection, request_id, method, params):
    connection.send(json.dumps({"id": request_id, "method": method, "params": params}))
    deadline = time.monotonic() + 10
    while True:
        response = json.loads(connection.recv(timeout=max(0, deadline - time.monotonic())))
        if response.get("id") != request_id:
            continue
        if "error" in response:
            raise ValueError(response["error"]["message"])
        return response["result"]


def pages(connection, ids, method, params):
    cursor = None
    while True:
        page = request(connection, next(ids), method, {**params, "cursor": cursor})
        yield from page["data"]
        cursor = page.get("nextCursor")
        if cursor is None:
            return


@contextmanager
def session():
    socket_info = SOCKET.stat()
    if (
        not stat.S_ISSOCK(socket_info.st_mode)
        or socket_info.st_uid != os.getuid()
        or socket_info.st_mode & 0o077
    ):
        raise ValueError("Codex must use a private socket owned by the current user")
    with unix_connect(
        str(SOCKET), uri="ws://localhost/", compression=None,
        user_agent_header=None, open_timeout=5, close_timeout=1,
    ) as connection:
        request(connection, 1, "initialize", {
            "clientInfo": {"name": "agent-expert-result", "version": "1.0"},
        })
        connection.send('{"method":"initialized"}')
        yield connection


def result_for(expert_id, turn_id):
    registry = json.loads(REGISTRY.read_text())
    thread_id = registry["experts"].get(expert_id)
    if thread_id is None:
        raise ValueError("No registered expert with that role ID")
    with session() as connection:
        ids = count(2)
        thread = request(connection, next(ids), "thread/read", {
            "threadId": thread_id, "includeTurns": False,
        })["thread"]
        if thread["id"] != thread_id or thread["cwd"] != registry["workspace"]:
            raise ValueError("Expert chat identity or workspace differs from the registry")
        turns = pages(connection, ids, "thread/turns/list", {
            "threadId": thread_id, "limit": 10, "itemsView": "notLoaded",
        })
        turn = next((row for row in turns if row["id"] == turn_id), None)
        if turn is None:
            raise ValueError("That turn does not exist in the registered expert chat")
        reply = []
        if turn["status"] == "completed":
            items = pages(connection, ids, "thread/items/list", {
                "threadId": thread_id, "turnId": turn_id, "limit": 5,
            })
            reply = [row["item"]["text"] for row in items if row["item"]["type"] == "agentMessage"]
        return {
            "expert_id": expert_id, "thread_id": thread_id,
            "turn_id": turn_id, "status": turn["status"], "reply": reply,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("expert_id")
    parser.add_argument("turn_id", type=UUID)
    args = parser.parse_args()
    try:
        result = result_for(args.expert_id, str(args.turn_id))
    except (OSError, ValueError, KeyError, WebSocketException) as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
