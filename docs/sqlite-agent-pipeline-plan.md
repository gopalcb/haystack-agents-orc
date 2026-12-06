# SQLite agent pipeline plan

## Service review

- `services/haystack_factory.py` already builds Haystack agents and pipelines and loads Markdown instructions. Its legacy session helper imports a database module that does not exist, which blocks reuse of the factory. The context loader also depends on the current working directory and joins individual characters with its section separator.
- `services/local_model_runner.py` manages the MLX server on port 8080. The SQLite agent already connects to that endpoint and can continue using a separately started server.
- `services/sqlite_database.py` stores records in `multi_agent_system.db`. The SQLite agent executes SQL against `data.db`, so its query tool will keep using that database.
- `services/logger.py` configures logging for the shared service and its SSE stream. The Haystack factory already configures tracing for the agent pipeline.

## Work

1. Make the factory importable, register `Qwen3.5-4B-MLX-4bit`, and load context files from the project's `system-context` directory.
2. Use the factory to build a Haystack pipeline with the SQLite agent configured with `sqlite-ops-instructions.md`. Register `run_query` and `reset_conversation` as tools and add guidance for when to reset.
3. Keep `chat(message)` and direct `reset_conversation()` available. Preserve history across ordinary turns and clear it when a reset occurs, including when the model invokes the tool during a turn.
4. Verify pipeline wiring, context loading, SQLite queries, conversation reset, and the existing CLI entry point. Exercise the MLX endpoint if the runtime is available.

## Verification commands

Run from the repository root with the dependencies in `requirements.txt` installed.

```sh
python -m unittest discover -s sqlite-agents -v
```

The interactive CLI also needs `prompt-toolkit` and `rich`. With the configured MLX server listening on port 8080, start it with the following command.

```sh
python sqlite-agents/chat_cli.py
```
