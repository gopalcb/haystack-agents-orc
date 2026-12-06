# Code map

Files and defined symbols are listed by responsibility. For the overall request flow, see [ARCHITECTURE.md](ARCHITECTURE.md).

## Project files

| File | Purpose |
| --- | --- |
| `.gitignore` | Excludes Python artifacts, virtual environments, logs, SQLite runtime files, and crawl output. |
| `.python-version` | Selects Python 3.13 for local tooling. |
| `pyproject.toml` | Declares project metadata and the build configuration. |
| `requirements.txt` | Lists CLI, Haystack, SQLite, logging, crawler, and platform-specific MLX dependencies. |
| `chat` | Starts the terminal UI with the project virtual environment from any working directory. |
| `agent-registry.json` | Maps specialist IDs to their Python modules and routing descriptions. |
| `README.md` | Explains how to launch and use the terminal CLI and web crawler. |
| `ARCHITECTURE.md` | Describes request flow, storage, and runtime setup. |
| `AGENTS.md` | Tells coding agents how to use and maintain the project guides. |
| `CODING-RULES.md` | Records standing project coding decisions and user preferences. |
| `CODE-MAP.md` | Indexes repository files and symbols for navigation and reuse. |
| `docs/sqlite-agent-pipeline-plan.md` | Records the original pipeline work plan and verification commands. |
| `system-context/sqlite-ops-instructions.md` | Supplies the SQLite agent's system prompt and table rules. |
| `system-context/router-agent-instructions.md` | Tells the router when to delegate, how to relay specialist results, and when to reset chat. |
| `system-context/github-instructions.md` | Provides the GitHub specialist's pull and push instructions, repository path requirements, and push confirmation. |
| `system-context/logs-cleanup-instructions.md` | Placeholder for the log cleanup agent's instructions. |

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
- `show_model_prompt` publishes model input to the active terminal observer before generation.
- `log_pending_tool_calls` records tool names before execution without logging their arguments.
- `log_tool_failures` records failed tool names without logging result contents.
- `create_agent` configures an agent with its generator, system prompt, tools, and exit conditions.
- `create_agent_as_tool` wraps an agent for use as another agent's tool.
- `run_turn` runs an agent directly, tracks per-session messages, and stores the turn in SQLite.
- `create_pipeline` adds named components and connects their sockets.
- `ChatTurn` is the pipeline input component. `ChatTurn.run` appends the user message to the supplied history.
- `request_conversation_reset` publishes the reset response through `reset_conversation_tool`.

### `services/chat_activity.py`

- `ActivityEvent` carries model, tool, and timing information to the terminal. `observe_activity` binds a turn-local callback that follows execution across worker threads.
- `publish_model_prompt` sends the current agent and messages to the observer. `set_tool_outcome` records a short outcome on the active tool span.
- `ActivityTracer` extends Haystack's logging tracer. `ActivityTracer.trace` times tool calls and publishes model completion while preserving standard logging.

### `services/local_model_runner.py`

- `ensure_model_server` reuses a healthy endpoint or launches the configured model.
- `run_model` starts or reuses the local MLX server and respects explicit replacement requests.
- `stop_model` stops the managed server process and clears its state.
- `_wait_until_ready` polls the server's health endpoint until it is ready, exits, or times out.
- `_server_is_healthy` probes the local MLX health endpoint.

### `services/logger.py`

- `setup_logger` creates console and per-run file handlers. `LOG_PATH` points to the project-root log directory by default.
- `silence_noisy_loggers` lowers HTTP client logging verbosity.
- `attach_haystack_logging` routes Haystack logs to the application's handlers and installs the default or supplied tracer.
- `QueueLogHandler` buffers formatted records for readers. `QueueLogHandler.__init__` initializes history and subscriber state. `QueueLogHandler.emit` publishes a record. `QueueLogHandler.subscribe` returns a history snapshot and live queue. `QueueLogHandler.recent` reads recent records. `QueueLogHandler.unsubscribe` detaches a queue.
- `attach_stream_handler` registers a formatted queue handler on a logger.
- `_background_job` emits sample worker logs. `start_background_job` starts that worker, and `stop_background_job` signals it to stop.
- `stream_logs` returns a Flask server-sent event response. `stream_logs.event_stream` sends history, live records, and keepalives and removes its subscription on close.

### `services/sqlite_database.py` and `services/sqlite_paths.py`

- `services/sqlite_database.py` opens the shared record store. `upsert` assigns missing row IDs and writes records by primary key. `get_records_by_column` retrieves rows that match supplied values.
- `services/sqlite_paths.py` defines the repository-relative `DATA_DIR` shared by SQLite consumers.

## Agents and tools

- `agents/sqlite-agent/agent.py` configures the SQLite specialist and standalone pipeline. `build_agent` creates a fresh specialist for either the standalone pipeline or the router's tool.
- `agents/github-agent/agent.py` configures the GitHub specialist and standalone pipeline. `build_agent` creates a fresh specialist with `run_cli` for either use.
- `agents/router-agent/agent.py` configures the model, prompt, tools, and pipeline for the CLI's router. `load_agent_tools` reads the registry, loads each specialist, and wraps it as a routing tool alongside the reset tool.
- `agents/web-search-agent/web_crawler.py` is a standalone crawler. `load_target_urls` validates configured page URLs, `crawl_page` converts a fetched HTML page to Markdown, and `main` saves pages into a crawl session directory.
- `agents/web-search-agent/target_urls.yaml` supplies the standalone crawler's page URLs.
- `agents/logs-cleanup-agent/agent.py` is a placeholder for the log cleanup agent.
- `tools/sqlite_tool.py` exposes `run_query`, which executes one SQL statement against the agent database, returns rows, a write result, or an error, and supplies a short activity outcome. `get_latest_username` reads the most recently inserted nonblank username for terminal prompt labels.
- `tools/cli_tool.py` exposes `run_cli`, which executes an argv-based command with optional input, a working directory, and a timeout. It returns stdout, stderr, exit code, and an error message for the caller.

### `chat-interface/terminal-ui/chat_cli.py`

- `get_router_agent` imports and caches the router after the CLI configures logging. `get_session` retrieves the cached session functions for its pipeline. `chat` forwards a prompt to the turn function.
- `run_command` handles local slash commands. `response_panel` renders a model reply as Markdown in a terminal panel.
- `chat_response` ensures MLX is running and formats replies or connection errors for both terminal modes.
- `run_interactive` builds the full-screen chat and log columns and defines the helpers below.
  - `run_interactive.chat_width` gives chat 60% of the split width or all columns when logs are hidden.
  - `run_interactive.render_transcript` renders and caches formatted transcript rows.
  - `run_interactive.transcript_cursor` uses the rendered transcript at the current width to position the view at its scroll anchor.
  - `run_interactive.animate_loader` redraws the `working...` spinner while a chat turn is active.
  - `run_interactive.dispatch_activity` queues worker events on the UI thread. `run_interactive.record_activity` drains available log records and updates the timeline.
  - `run_interactive.reply` observes a model turn in a worker thread, shows its result, and closes its activity summary.
  - `run_interactive.collect_logs` feeds raw lines to both views. `run_interactive.start_log_follow` starts file polling.
  - `run_interactive.log_view` supplies activity, raw, or prompt records. `run_interactive.select_log_mode` switches views and resets scrolling. `run_interactive.toggle_model_prompt` handles F2, including while a turn is running.
  - `run_interactive.submit` routes submitted text to quit, local command, or chat handling, and adds a divider and current username label to each chat prompt. `run_interactive.status` renders the keyboard help or busy indicator.
  - `run_interactive.exit_chat` closes the terminal application. `run_interactive.scroll_transcript` handles page navigation.
  - `run_interactive.scroll_log_pane` handles Shift+PgUp and Shift+PgDn for the right pane.
- `run_inline` labels input with the current username and provides replies, log streaming, and prompt inspection without the full-screen UI. Both modes fall back to `You`. `main` configures logging and tracing, chooses the terminal mode, and cleans up any server started by the CLI.

### `chat-interface/terminal-ui/stream_logs.py`

- `format_log_line` styles severity, Haystack sources, digits, quotes, and separators, and can preserve timestamps. `format_log_lines` combines styled records for inline output.
- `agent_label` formats an agent name for the pane. `format_prompt` styles model messages by role with literal text and tool details.
- `ActivityTimeline` manages live turn activity. `ActivityTimeline.__init__` initializes counters and display state. `ActivityTimeline.add_row` appends or updates a bounded row. `ActivityTimeline.start` opens a numbered turn. `ActivityTimeline.finish` shows the elapsed time, status, counts, and divider.
  - `ActivityTimeline.record` applies model and tool events. `ActivityTimeline.read_logs` updates MLX progress and collects alerts. `ActivityTimeline.records` returns recent activity and the transient progress row.
  - `ActivityTimeline.clear_prompt` releases the model input snapshot. `ActivityTimeline.prompt_records` formats the latest request on demand.
- `_read_recent_lines` reads completed lines from the open run log and keeps the latest entries.
- `_follow_log` polls for appended lines and flushes the last batch on stop.
- `start_log_stream` shows recent entries, starts an inline follower, and returns `start_log_stream.stop` to stop it.
- `open_log_tail` opens the full-screen reader. `open_log_tail.read_updates` delivers new complete lines from a shared file cursor. `follow_log_panel` polls it and requests redraws.
- `LogScrollbar` is the right-pane scrollbar. `LogScrollbar.create_margin` draws it only when log rows overflow.
- `create_log_panel` builds the shared right pane. `create_log_panel.title` labels the chosen view and log path. `create_log_panel.log_content` caches wrapped entries and anchors the visible rows. `create_log_panel.scroll` pages through the buffer or resets the selected view.

## Tests

- `agents/sqlite-agent/test_agent.py` covers the router and SQLite pipelines and CLI with scripted model replies. `SQLiteAgentTest` covers the standalone specialist.
  - `SQLiteAgentTest.test_query_error_logs_reason_without_sql_text` checks that SQLite failure diagnostics omit SQL text.
  - `SQLiteAgentTest.test_query_tool_and_follow_up_keep_one_system_prompt` checks SQLite tool output, context usage, and prompt handling on follow-up.
- `RouterAgentTest` covers the CLI's router session. `RouterAgentTest.setUp` resets the session and mocks the router generator and server startup.
  - `RouterAgentTest.test_cli_delegates_database_requests_to_the_registered_agent` verifies delegation, follow-up history, private model previews, and per-call SQLite results and timing.
  - `RouterAgentTest.test_cli_reset_tool_clears_history_and_ends_the_turn` checks model-requested reset through the CLI.
  - `RouterAgentTest.test_slash_commands_are_local_and_clear_model_history` checks local command output and confirms `/clear` removes prior messages.
  - `RouterAgentTest.test_startup_failure_keeps_the_cli_ready_for_a_new_request` checks startup diagnostics and recovery on the next prompt.
- `LocalModelStartupTest` checks server startup without running MLX. `LocalModelStartupTest.test_reuse_healthy_server_or_start_the_missing_one` verifies reuse and launch paths.
- `TerminalLogStreamTest` checks terminal log following. `TerminalLogStreamTest.test_stream_reads_existing_and_appended_log_lines` verifies both initial history and new file writes. `TerminalLogStreamTest.test_log_pane_scrolls_by_wrapped_rows` checks the scroll anchor after wrapping.
  - `TerminalLogStreamTest.test_activity_updates_progress_and_preserves_prompt_roles` checks in-place MLX progress, safe prompt formatting, alerts, and turn summaries.
  - `TerminalLogStreamTest.test_log_pane_separates_completed_turns` verifies that the turn-end record renders as a divider.
  - `TerminalLogStreamTest.test_log_display_hides_timestamps_and_colors_roles` covers both log formats. `TerminalLogStreamTest.test_log_pane_preserves_color_after_wrapping` checks the styled pane rows. `TerminalLogStreamTest.test_log_display_colors_quotes_and_punctuation` checks quoted text and separators.
- `tests/test_local_model_runner.py` checks a live MLX server. `_complete` verifies the server can generate a completion. `test_model_lifecycle` checks model startup, replacement, reuse, and shutdown. `load_tests` registers the lifecycle check with `unittest`.
