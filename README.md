# Agent Expert System

A Codex expert workflow with reviewed file-based memory and dispatch to existing expert chats. The examples use placeholder chat IDs and fictional reports.

## Reviewed memory

Run with Python 3.10 or later from the repository root.

```sh
python3 expert_memory.py gpu-communication submit sample-triage \
  --report examples/report.md --lesson 'Check assignments before profiling workers.'
sha256sum experts/gpu-communication/memory/candidates/sample-triage.json
python3 expert_memory.py gpu-communication approve sample-triage \
  --candidate-sha256 REVIEWED_DIGEST --review-note 'Reviewed the synthetic example.'
python3 expert_memory.py gpu-communication restore
```

The review binds the candidate and source report to their hashes. Restored lessons provide context for future investigations. Put each expert's working handoff in its own memory directory.

## Project dispatch

Install `requirements.txt` in a virtual environment. Copy `manager/chat-registry.example.json` to `manager/chat-registry.json` and replace the workspace and chat IDs with values from your project. This integration uses the private Unix socket of a running Codex App Server on the same host and account. It requires the App Server thread and item pagination methods.

Register the stdio server in your trusted Codex project using absolute paths.

```toml
[mcp_servers.agent_dispatch]
command = "/absolute/path/to/.venv/bin/python"
args = ["-B", "/absolute/path/to/expert-system-oss/manager/dispatch_mcp.py"]
```

Project chats with access to this server can dispatch to the registered experts. Use `dispatch_to_expert` with a task UUID, `get_expert_task` to read the exact reply, and `list_expert_tasks` to view recent tasks. Reuse the same UUID when retrying. The SQLite ledger is stored in `~/.local/state/agent-expert-dispatch`.

[MIT License](LICENSE)
