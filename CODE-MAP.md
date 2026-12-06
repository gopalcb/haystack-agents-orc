# Code map

Files and defined symbols are listed by responsibility. For the overall request flow, see [ARCHITECTURE.md](ARCHITECTURE.md).

## Project files

| File | Purpose |
| --- | --- |
| `.gitignore` | Excludes Python artifacts, virtual environments, logs, and SQLite runtime files. |
| `.python-version` | Selects Python 3.13 for local tooling. |
| `pyproject.toml` | Declares project metadata and the build configuration. |
| `requirements.txt` | Lists CLI, Haystack, SQLite, logging, and platform-specific MLX dependencies. |
| `README.md` | Explains how to launch and use the terminal CLI. |
| `ARCHITECTURE.md` | Describes request flow, storage, and runtime setup. |
| `AGENTS.md` | Tells coding agents how to use and maintain the project guides. |
| `CODING-RULES.md` | Records standing project coding decisions and user preferences. |
| `CODE-MAP.md` | Indexes repository files and symbols for navigation and reuse. |
| `docs/sqlite-agent-pipeline-plan.md` | Records the original pipeline work plan and verification commands. |
| `system-context/sqlite-ops-instructions.md` | Supplies the SQLite agent's system prompt and table rules. |

## Services

### `services/chat_session.py`

- `create_chat_session` binds a pipeline and returns three functions that share private session state.
  - `create_chat_session.chat` runs a turn and handles replies, history, token usage, and reset requests.
  - `create_chat_session.reset` clears history and token usage.
  - `create_chat_session.get_context_tokens_used` reads the latest token total.

### `services/haystack_factory.py`

Builds Haystack pipelines, agents, and generators. `MODELS` is the registry for local generator configuration.

- `load_system_context` reads Markdown instructions and removes leading frontmatter.
- `get_model_context_window` reads the token limit from a local model's configuration.
- `serialize_result` converts Haystack turn output to JSON for the legacy turn log.
- `build_chat_generator` creates an OpenAI-compatible chat generator for a registered model.
- `create_agent` configures an agent with its generator, system prompt, tools, and exit conditions.
- `create_agent_as_tool` wraps an agent for use as another agent's tool.
- `run_turn` runs an agent directly, tracks per-session messages, and stores the turn in SQLite.
- `create_pipeline` adds named components and connects their sockets.
- `ChatTurn` is the pipeline input component. `ChatTurn.run` appends the user message to the supplied history.
- `request_conversation_reset` publishes the reset response through `reset_conversation_tool`.

### `services/local_model_runner.py`

- `ensure_model_server` reuses a healthy endpoint or launches the configured model.
- `run_model` starts or reuses the local MLX server and respects explicit replacement requests.
- `stop_model` stops the managed server process and clears its state.
- `_wait_until_ready` polls the server's health endpoint until it is ready, exits, or times out.
- `_server_is_healthy` probes the local MLX health endpoint.

### `services/logger.py`

- `setup_logger` creates console and per-run file handlers.
- `silence_noisy_loggers` lowers HTTP client logging verbosity.
- `attach_haystack_logging` routes Haystack logs to the application's handlers and configures tracing.
- `QueueLogHandler` buffers formatted records for readers. `QueueLogHandler.__init__` initializes history and subscriber state. `QueueLogHandler.emit` publishes a record. `QueueLogHandler.subscribe` returns a history snapshot and live queue. `QueueLogHandler.recent` reads recent records. `QueueLogHandler.unsubscribe` detaches a queue.
- `attach_stream_handler` registers a formatted queue handler on a logger.
- `_background_job` emits sample worker logs. `start_background_job` starts that worker, and `stop_background_job` signals it to stop.
- `stream_logs` returns a Flask server-sent event response. `stream_logs.event_stream` sends history, live records, and keepalives and removes its subscription on close.

### `services/sqlite_database.py` and `services/sqlite_paths.py`

- `services/sqlite_database.py` opens the shared record store. `upsert` assigns missing row IDs and writes records by primary key. `get_records_by_column` retrieves rows that match supplied values.
- `services/sqlite_paths.py` defines the repository-relative `DATA_DIR` shared by SQLite consumers.

## SQLite agent and tools

- `sqlite-agents/agent.py` declares the model, prompt, tools, pipeline components, and connections.
- `tools/sqlite_tool.py` exposes `run_query`, which executes one SQL statement against the agent database and returns rows, a write result, or an error.

### `sqlite-agents/chat_cli.py`

- `get_session` retrieves the CLI's cached session functions. `chat` forwards a prompt to the turn function.
- `run_command` handles local slash commands. `response_panel` renders a model reply as Markdown in a terminal panel.
- `chat_response` ensures MLX is running and formats replies or connection errors for both terminal modes.
- `run_interactive` builds the full-screen application and defines the helpers below.
  - `run_interactive.render_transcript` renders and caches formatted transcript rows.
  - `run_interactive.transcript_cursor` uses the rendered transcript at the current width to position the view at its scroll anchor.
  - `run_interactive.reply` runs a model turn in a worker thread, shows its result, and follows it to the bottom.
  - `run_interactive.submit` routes submitted text to quit, local command, or chat handling. `run_interactive.status` renders the keyboard help or busy indicator.
  - `run_interactive.exit_chat` closes the terminal application. `run_interactive.scroll_transcript` handles page navigation.
- `run_inline` reads prompts and displays replies without the full-screen UI. `main` configures logging, chooses the terminal mode, and cleans up any server started by the CLI.

## Tests

- `sqlite-agents/test_agent.py` covers the configured pipeline and CLI with scripted model replies. `SQLiteAgentTest` groups these checks. `SQLiteAgentTest.setUp` resets the session and mocks the generator.
  - `SQLiteAgentTest.test_query_tool_and_follow_up_keep_one_system_prompt` checks SQLite tool output, context usage, and prompt handling on follow-up.
  - `SQLiteAgentTest.test_cli_reset_tool_clears_history_and_ends_the_turn` checks model-requested reset through the CLI.
  - `SQLiteAgentTest.test_slash_commands_are_local_and_clear_model_history` checks local command output and confirms `/clear` removes prior messages.
  - `SQLiteAgentTest.test_startup_failure_keeps_the_cli_ready_for_a_new_request` checks startup diagnostics and recovery on the next prompt.
- `LocalModelStartupTest` checks server startup without running MLX. `LocalModelStartupTest.test_reuse_healthy_server_or_start_the_missing_one` verifies reuse and launch paths.
- `tests/test_local_model_runner.py` checks a live MLX server. `_complete` verifies the server can generate a completion. `test_model_lifecycle` checks model startup, replacement, reuse, and shutdown. `load_tests` registers the lifecycle check with `unittest`.
