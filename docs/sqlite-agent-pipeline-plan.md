# SQLite agent pipeline plan

## Service review

- `services/haystack_factory.py` already builds Haystack agents and pipelines and loads Markdown instructions. Its legacy session helper imports a database module that does not exist, which blocks reuse of the factory. The context loader also depends on the current working directory and joins individual characters with its section separator.
- `chat-interface/terminal-ui/remote_model_runner.py` manages the MLX server on port 8080. The SQLite agent already connects to that endpoint and can continue using a separately started server.
- `services/sqlite_database.py` stores records in `data/multi_agent_system.db`. The query tool executes SQL against `data/data.db`.
- `services/logger.py` configures logging for the shared service and its SSE stream. The Haystack factory already configures tracing for the agent pipeline.

## Work

1. Make the factory importable, register `Qwen3.5-4B-MLX-4bit`, and load context files from the agent's directory under `agents/`.
2. Use the factory to build a Haystack pipeline with the SQLite agent configured with `sqlite-ops-instructions.md`. Register `run_query` and `reset_conversation` as tools and add guidance for when to reset.
3. Keep `agents/sqlite-agent/agent.py` focused on wiring `turn.messages` to `agent.messages` and registering the SQLite query and reset tools. Let `create_chat_session` in `services/chat_session.py` provide the functions that handle turns, history, resets, and token usage for the CLI.
4. Verify pipeline wiring, context loading, SQLite queries, conversation reset, and the existing CLI entry point. Exercise the MLX endpoint if the runtime is available.

## Verification commands

Run from the repository root with the dependencies in `requirements.txt` installed.

```sh
.venv/bin/python -m unittest discover -s agents/sqlite-agent -v
```

The interactive CLI also needs `prompt-toolkit` and `rich`. It starts or reuses the local MLX server on port 8080 when you send the first chat message.

```sh
./chat
```
