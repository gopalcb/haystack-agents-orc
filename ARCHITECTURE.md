# Local agents architecture

Local Agents is a terminal application built with Haystack. The router and SQLite specialist use `Qwen3.5-4B-MLX-4bit` on a local MLX server at `http://127.0.0.1:8080/v1`.

## Request flow

1. `./chat` starts `chat-interface/terminal-ui/chat_cli.py` using the project virtual environment. The full-screen UI places chat on the left and turn activity on the right in a 60/40 split. It uses `services/local_model_runner.py` to ensure MLX is ready before a chat turn.
2. `agents/router-agent/agent.py` builds the CLI's Haystack pipeline. It reads `agent-registry.json`, calls each registered module's `build_agent()`, and wraps the returned agent as a Haystack tool. Registry IDs use hyphens and tool names use underscores. `system-context/router-agent-instructions.md` tells the router when to delegate and how to relay specialist results.
3. `services/chat_session.py` owns the CLI conversation history and token usage. `ChatTurn` in `services/haystack_factory.py` passes the new message and history to the router. A specialist receives a delegated task with the relevant context supplied by the router. The router's `reset_conversation` tool ends the turn and clears the session.
4. The registered specialists return their final replies to the router. `agents/sqlite-agent/agent.py` handles local database requests using `run_query`. `agents/github-agent/agent.py` handles GitHub pull and push requests using `run_cli`. Each specialist loads its instructions from `system-context/`.
5. `services/chat_activity.py` forwards model inputs and tool timing to the terminal during a turn. The `before_llm` hook supplies the messages and Haystack spans time each tool. Prompt details stay in terminal memory. `stream_logs.py` combines those events with progress and warnings from the run file.

## Web crawler

`agents/web-search-agent/web_crawler.py` runs independently of the chat pipeline. It reads `target_urls` from its adjacent YAML file, fetches the listed HTML pages over HTTP(S), and writes each successful page as Markdown with its source URL.

## Runtime files

| Path | Purpose |
| --- | --- |
| `data/data.db` | SQLite database used by `run_query`, including the `local_apps` table. |
| `data/multi_agent_system.db` | Shared record store used by `services/sqlite_database.py` and the factory's `run_turn()` helper. |
| `logs/` | Per-run logs from `services/logger.py`, resolved from the project root. The terminal's raw view includes output from an MLX subprocess started by the CLI. Reused servers retain their own output destination. |
| `agents/web-search-agent/web-data/<session_data>/` | Markdown files from a single crawl, in a directory named with a UTC timestamp and a unique suffix. |

`services/sqlite_paths.py` resolves `data/` relative to the repository. The database code creates it as needed. If an older checkout has databases outside `data/`, stop their writers and move the databases into `data/` before starting the app.

## Run and verify

Install `requirements.txt` in `.venv` using Python 3.13 or newer. The launcher uses that interpreter without activation. On the first chat, the CLI reuses a healthy MLX server or starts the configured model on port 8080. It routes managed server output to its run log and stops the server it started on exit.

```sh
./chat
.venv/bin/python -m unittest discover -s agents/sqlite-agent -v
```

The router and SQLite agent tests use scripted model replies and a temporary database. The model lifecycle test in `tests/` requires local model files and a working MLX runtime.
