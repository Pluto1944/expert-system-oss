"""Dispatch to existing project expert chats and keep an auditable task log."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from itertools import count
import json
from pathlib import Path
import sqlite3
from typing import Annotated
from uuid import UUID

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from websockets.exceptions import WebSocketException

from expert_result import REGISTRY, pages, request, result_for, session


SERVER = MCPServer("agent-dispatch")
STATE = Path.home() / ".local/state/agent-expert-dispatch"
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False)
ERRORS = (OSError, ValueError, KeyError, sqlite3.Error, WebSocketException)


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def database():
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(STATE / "tasks.sqlite3")) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY, expert_id TEXT NOT NULL, thread_id TEXT NOT NULL,
                instruction TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                status TEXT NOT NULL, turn_id TEXT, reply TEXT, error TEXT
            )
        """)
        yield conn


def load_task(task_id):
    with database() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
    if row is None:
        raise ValueError("No recorded task with that ID")
    value = dict(row)
    if value["reply"] is not None:
        value["reply"] = json.loads(value["reply"])
    return value


def save_status(task_id, status, turn_id=None, reply=None, error=None):
    with database() as conn:
        conn.execute("""
            UPDATE tasks
            SET status = ?, turn_id = COALESCE(?, turn_id), reply = ?, error = ?, updated_at = ?
            WHERE task_id = ? AND status NOT IN ('completed', 'failed', 'interrupted', 'rejected')
                AND (? NOT IN ('uncertain', 'rejected') OR turn_id IS NULL)
        """, (status, turn_id, json.dumps(reply, ensure_ascii=False), error, now(), task_id, status))


def dispatch_message(task_id, instruction):
    return f"【派单 {task_id}】\n{instruction}"


def recover_turn(task, workspace):
    expected = dispatch_message(task["task_id"], task["instruction"])
    thread_id = task["thread_id"]
    with session() as connection:
        ids = count(2)
        thread = request(connection, next(ids), "thread/read", {
            "threadId": thread_id, "includeTurns": False,
        })["thread"]
        if thread["id"] != thread_id or thread["cwd"] != workspace:
            raise ValueError("Expert chat identity or workspace differs from the registry")
        messages = pages(connection, ids, "thread/items/list", {
            "threadId": thread_id, "sortDirection": "desc", "limit": 5,
        })
        for row in messages:
            item = row["item"]
            if item["type"] != "userMessage":
                continue
            content = item["content"]
            if len(content) == 1 and content[0]["type"] == "text" and content[0]["text"] == expected:
                return row["turnId"]
    return None


@SERVER.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True))
def dispatch_to_expert(
    task_id: UUID, expert_id: str,
    instruction: Annotated[str, Field(min_length=1, max_length=6000)],
) -> dict:
    """Send one task to a registered expert's original chat. Reuse its UUID on retry."""
    key = str(task_id)
    try:
        registry = json.loads(REGISTRY.read_text())
        thread_id = registry["experts"].get(expert_id)
        if thread_id is None:
            raise ValueError("No registered expert with that role ID")
        text = instruction.strip()
        if not text:
            raise ValueError("An instruction is required")
        with database() as conn:
            stamp = now()
            inserted = conn.execute("""
                INSERT OR IGNORE INTO tasks
                    (task_id, expert_id, thread_id, instruction, created_at, updated_at, status)
                VALUES (?, ?, ?, ?, ?, ?, 'sending')
            """, (key, expert_id, thread_id, text, stamp, stamp)).rowcount
        if not inserted:
            old = load_task(key)
            if old["expert_id"] != expert_id or old["instruction"] != text:
                raise ValueError("Task UUID already records a different dispatch")
            return get_expert_task(task_id)
        attempted = False
        try:
            with session() as connection:
                thread = request(connection, 2, "thread/read", {
                    "threadId": thread_id, "includeTurns": False,
                })["thread"]
                if thread["id"] != thread_id or thread["cwd"] != registry["workspace"]:
                    raise ValueError("Expert chat identity or workspace differs from the registry")
                if thread["status"]["type"] == "notLoaded":
                    resumed = request(connection, 3, "thread/resume", {
                        "threadId": thread_id, "excludeTurns": True,
                    })["thread"]
                    if resumed["id"] != thread_id or resumed["cwd"] != registry["workspace"]:
                        raise ValueError("Resumed chat identity differs from the registry")
                elif thread["status"]["type"] != "idle":
                    raise ValueError("Expert chat is busy or unavailable")
                attempted = True
                turn = request(connection, 4, "turn/start", {
                    "threadId": thread_id,
                    "input": [{"type": "text", "text": dispatch_message(key, text)}],
                })["turn"]
                save_status(key, "submitted", turn_id=turn["id"])
        except ERRORS as error:
            save_status(key, "uncertain" if attempted else "rejected", error=str(error))
        return load_task(key)
    except ERRORS as error:
        raise ToolError(str(error)) from error


@SERVER.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True))
def get_expert_task(task_id: UUID) -> dict:
    """Read the recorded task and refresh its outcome from the exact Codex turn."""
    key = str(task_id)
    try:
        task = load_task(key)
        if task["status"] in {"sending", "uncertain", "submitted"}:
            registry = json.loads(REGISTRY.read_text())
            if registry["experts"].get(task["expert_id"]) != task["thread_id"]:
                raise ValueError("The registered expert chat has changed")
            if task["turn_id"] is None:
                recovered_turn = recover_turn(task, registry["workspace"])
                if recovered_turn is None:
                    return load_task(key)
                save_status(key, "submitted", turn_id=recovered_turn)
                task = load_task(key)
            turn = result_for(task["expert_id"], task["turn_id"])
            if turn["status"] in {"completed", "failed", "interrupted"}:
                save_status(key, turn["status"], reply=turn["reply"])
                task = load_task(key)
        return task
    except ERRORS as error:
        raise ToolError(str(error)) from error


@SERVER.tool(annotations=READ_ONLY)
def list_expert_tasks(limit: Annotated[int, Field(ge=1, le=50)] = 10) -> dict:
    """List recent dispatch IDs, target chats, statuses, and timestamps."""
    with database() as conn:
        rows = conn.execute("""
            SELECT task_id, expert_id, thread_id, turn_id, status, created_at, updated_at
            FROM tasks ORDER BY created_at DESC LIMIT ?
        """, (limit,)).fetchall()
    return {"tasks": [dict(row) for row in rows]}


if __name__ == "__main__":
    SERVER.run(transport="stdio")
