# Local agents architecture

The SQLite agent is a terminal application built with Haystack. It sends requests to a local MLX server at `http://127.0.0.1:8080/v1` and uses `Qwen3.5-4B-MLX-4bit` by default.

## Request flow

1. `sqlite-agents/chat_cli.py` handles terminal input, output, and slash commands. It keeps one set of session functions for the running CLI and uses `services/local_model_runner.py` to ensure MLX is ready before a chat turn.
2. `sqlite-agents/agent.py` declares the model, context file, tools, and connection from `turn.messages` to `agent.messages`. Add components and connections here.
3. `services/haystack_factory.py` constructs the Haystack pipeline and agent. `ChatTurn` combines the new message with history. `create_chat_session` in `services/chat_session.py` provides functions for running turns, resetting history, and reading token usage.
4. `tools/sqlite_tool.py` provides `run_query`. `system-context/sqlite-ops-instructions.md` supplies the agent's SQLite instructions. The shared `reset_conversation` tool ends the current turn and signals the session to clear its history.

## Runtime files

| Path | Purpose |
| --- | --- |
| `data/data.db` | SQLite database used by `run_query`, including the `local_apps` table. |
| `data/multi_agent_system.db` | Shared record store used by `services/sqlite_database.py` and the factory's `run_turn()` helper. |
| `logs/` | Per-run logs from `services/logger.py`. Use `/logs` to see recent entries and the file path. |

`services/sqlite_paths.py` resolves `data/` relative to the repository. The database code creates it as needed. If an older checkout has databases outside `data/`, stop their writers and move the databases into `data/` before starting the app.

## Run and verify

Install `requirements.txt` using Python 3.13 or newer. On the first chat, the CLI reuses a healthy MLX server or starts the configured model on port 8080. The CLI routes managed server output to its run log and stops the server it started on exit.

```sh
python sqlite-agents/chat_cli.py
python -m unittest discover -s sqlite-agents -v
```

The SQLite agent tests use scripted model replies and a temporary database. The model lifecycle test in `tests/` requires local model files and a working MLX runtime.
