# Code map

Files and defined symbols are listed by responsibility. For the overall request flow, see [ARCHITECTURE.md](ARCHITECTURE.md).

## Project files

| File | Purpose |
| --- | --- |
| `.gitignore` | Excludes Python artifacts, virtual environments, logs, SQLite runtime files, the ASUS SSH socket, generated model configuration, crawl output, generated articles, and Chrome captures. |
| `.python-version` | Selects Python 3.13 for local tooling. |
| `pyproject.toml` | Declares project metadata and the build configuration. |
| `requirements.txt` | Lists CLI, Haystack, SQLite, logging, search, crawler, Playwright, and platform-specific MLX dependencies. |
| `chat` | Starts the terminal UI with the project virtual environment from any working directory. |
| `README.md` | Explains how to use the terminal CLI and standalone web tools. |
| `TODO.md` | Holds the maintainer's backlog. |
| `ARCHITECTURE.md` | Describes request flow, storage, and runtime setup. |
| `AGENTS.md` | Tells coding agents how to use and maintain the project guides. |
| `CODING-RULES.md` | Records standing project coding decisions and user preferences. |
| `CODE-MAP.md` | Indexes repository files and symbols for navigation and reuse. |
| `docs/asus-model-runner-plan.md` | Plans SSH inventory, forwarding, verified activation, and checks for the ASUS runner. |
| `docs/sqlite-agent-pipeline-plan.md` | Records the original pipeline work plan and verification commands. |
| `agents/sqlite-agent/agent.toml` | Registers the SQLite specialist, database tools, and error advisor. |
| `agents/sqlite-agent/sqlite-ops-instructions.md` | Supplies the SQLite system prompt, table rules, and error handling guidance. |
| `agents/router-agent/agent.toml` | Configures the chat router's prompt and excludes it from specialist routing. |
| `agents/router-agent/router-agent-instructions.md` | Tells the router how to delegate, relay results, and reset chat. |
| `agents/github-agent/agent.toml` | Registers the GitHub specialist and its command tool. |
| `agents/github-agent/github-instructions.md` | Supplies pull and push instructions, repo path requirements, and confirmation. |
| `agents/logs-cleanup-agent/agent.toml` | Configures the standalone log cleanup specialist. |
| `agents/logs-cleanup-agent/logs-cleanup-instructions.md` | Holds the log cleanup instructions. |
| `agents/error-resolution-agent/agent.toml` | Configures the private, tool-free error advisor. |
| `agents/error-resolution-agent/instructions.md` | Asks for a short diagnosis and recommended next step from failure metadata. |
| `agents/web-search-agent/agent.toml` | Configures the private reference-search agent. |
| `agents/web-search-agent/instructions.md` | Guides search query generation and primary-source ranking. |
| `agents/tech-article-writer-agent/agent.toml` | Exposes the article workflow and selects Qwen 9B. |
| `agents/tech-article-writer-agent/instructions.md` | Specifies Markdown article structure, source grounding, and inline citations. |
| `agents/playwright-agent/agent.toml` | Registers the Chrome page capture workflow. |
| `agents/playwright-agent/README.md` | Documents Chrome and vision model setup, saved files, and the standalone command. |
| `agents/screenshot-review-agent/agent.toml` | Configures the private, tool-free screenshot reviewer and its one-step limit. |
| `agents/screenshot-review-agent/instructions.md` | Directs the reviewer to describe visible screenshot content. |

## Services

### `services/chat_session.py`

- `chat_user_messages` holds user-authored messages during a turn.
- `create_chat_session` binds a pipeline and returns three functions that share private session state.
  - `create_chat_session.run_chat` runs the pipeline and handles replies, direct browser results, in-memory history, token usage, and reset requests.
  - `create_chat_session.chat` optionally archives successful and failed turns. `create_chat_session.chat.collect_activity` gathers tool and model events for the archive.
  - `create_chat_session.reset` clears live history and token usage and starts a new archive session ID.
  - `create_chat_session.get_context_tokens_used` reads the latest token total.

### `services/haystack_factory.py`

Builds Haystack pipelines, agents, and generators. `active_model` carries the terminal selection through one turn.

- `agent_directory` resolves an agent ID to its own directory. `load_system_context` reads that agent's Markdown instructions and removes leading frontmatter.
- `get_model_context_window` reads the runner's configured limit or the token limit in local model metadata.
- `serialize_result` converts Haystack turn output to JSON for the legacy turn log.
- `model_generation` translates the chosen thinking mode into MLX template settings. `model_endpoint` resolves the API model ID and base URL. `build_chat_generator` uses that route and applies the active reasoning settings.
- `show_model_prompt` publishes model input to the active terminal observer before generation.
- `log_pending_tool_calls` records tool names before execution without logging their arguments.
- `log_tool_failures` records failed tool names without logging result contents.
- `create_agent` configures an agent with its generator, system prompt, tools, and exit conditions.
- `create_agent_as_tool` wraps an agent for use as another agent's tool.
- `load_agent_profile` reads an agent's TOML profile. `create_registered_agent` builds a specialist from its context and assigned tools. `PROFILE_TOOLS` names the tools profiles can use.
- `ErrorDiagnosisHook` attaches optional advice to a SQLite failure. `ErrorDiagnosisHook.__init__` sets the advisor ID. `ErrorDiagnosisHook._diagnose` runs the tool-free advisor on a small metadata payload. `ErrorDiagnosisHook.run` updates the failed result once per parent run. `ErrorDiagnosisHook.run_async` handles asynchronous runs. `ErrorDiagnosisHook.to_dict` and `ErrorDiagnosisHook.from_dict` serialize the hook settings.
- `RegisteredAgent` defers specialist creation. `RegisteredAgent.__init__` stores the profile. `RegisteredAgent._task` validates the delegated message. `RegisteredAgent.run` and `RegisteredAgent.run_async` dispatch to the specialist or its configured workflow.
- `load_registered_agent_tools` discovers routable TOML profiles and exposes their tools alongside the shared reset tool.
- `run_turn` runs an agent directly, tracks per-session messages, and stores the turn in SQLite.
- `create_pipeline` adds named components and connects their sockets.
- `ChatTurn` is the pipeline input component. `ChatTurn.run` appends the user message to the supplied history.
- `request_conversation_reset` publishes the reset response through `reset_conversation_tool`.

### `services/chat_activity.py`

- `ModelUsage` holds model-reported token counts. `ModelUsage.from_metadata` normalizes them and derives the total when both parts are present.
- `ActivityEvent` carries model, tool, timing, usage, and parent-call information. `observe_activity` adds a turn-local callback that follows execution across worker threads. `_publish_activity` sends each event to all observers for the turn.
- `publish_model_prompt` sends the current agent and messages to the observer. `set_tool_outcome` records a short outcome on the active tool span.
- `_ModelUsageSpan` wraps the model span. `_ModelUsageSpan.__init__` initializes usage. `_ModelUsageSpan.set_tag` delegates logging tags. `_ModelUsageSpan.set_content_tag` extracts numeric usage from the model reply without enabling content tracing.
- `ActivityTracer` extends Haystack's logging tracer. `ActivityTracer.trace` times tool calls and publishes model completion and usage while preserving standard logging.

### `services/local_model_runner.py`

- `ensure_model_server` reuses a healthy endpoint or launches the configured model.
- `activate_model` switches the managed server when needed and probes a completion from the selected model.
- `run_model` starts or reuses the local MLX server and respects explicit replacement requests.
- `stop_model` stops the managed server process and clears its state.
- `_wait_until_ready` polls the server's health endpoint until it is ready, exits, or times out.
- `_server_is_healthy` probes the local MLX health endpoint.

### `services/model_settings.py`

- `ModelRunner` describes a model host and SSH target. `ModelRunner.api_base_url` builds its OpenAI API base, using Mac loopback for an SSH runner.
- `ModelConfig` holds the active runner, model, reasoning mode, and discovered models. `ModelConfig.api_model` returns the exact served model ID.
- `save_config` persists runner metadata and the selected model to SQLite and exports the active API route. `load_config` reads the generated route or signals that setup is needed.

### `services/logger.py`

- `setup_logger` creates console and per-run file handlers. `LOG_PATH` points to the project-root log directory by default.
- `silence_noisy_loggers` lowers HTTP client logging verbosity.
- `attach_haystack_logging` routes Haystack logs to the application's handlers and installs the activity tracer or a supplied tracer.
- `QueueLogHandler` buffers formatted records for readers. `QueueLogHandler.__init__` initializes history and subscriber state. `QueueLogHandler.emit` publishes a record. `QueueLogHandler.subscribe` returns a history snapshot and live queue. `QueueLogHandler.recent` reads recent records. `QueueLogHandler.unsubscribe` detaches a queue.
- `attach_stream_handler` registers a formatted queue handler on a logger.
- `_background_job` emits sample worker logs. `start_background_job` starts that worker, and `stop_background_job` signals it to stop.
- `stream_logs` returns a Flask server-sent event response. `stream_logs.event_stream` sends history, live records, and keepalives and removes its subscription on close.

### `services/sqlite_database.py` and `services/sqlite_paths.py`

- `services/sqlite_database.py` owns the shared record store. `_open_database` opens a per-operation connection. `save_chat_turn` writes one exchange, its nested tool calls, and its reported model usage in a transaction. `upsert` assigns missing row IDs and writes legacy records by primary key. `get_records_by_column` retrieves rows that match supplied values.
- `services/sqlite_paths.py` defines the repository-relative `DATA_DIR` shared by SQLite consumers.

## Agents and tools

- `agents/sqlite-agent/agent.py` wires the standalone SQLite pipeline. Its `build_agent` calls the factory with the same TOML profile used by the router.
- `agents/github-agent/agent.py` wires the standalone GitHub pipeline. Its `build_agent` calls the factory with the same TOML profile used by the router.
- `agents/router-agent/agent.py` wires the model, prompt, registered tools, and pipeline for the CLI's router, ending browser turns on the specialist's result.
- `agents/web-search-agent/agent.py` discovers technical references. `search_ddgs` lazily reads hits from the optional Haystack integration. `search_duckduckgo` extracts organic results from the HTML search page. `search_stack_exchange` retrieves answered Stack Overflow questions and honors API backoff. `search_candidates` falls back across providers and returns distinct hits. `find_reference_urls` accepts supplied URLs or generates a query and ranks the hits.
- `agents/web-search-agent/web_crawler.py` is reused by the article workflow and runs standalone. `load_target_urls` validates configured URLs. `_public_response` checks automated crawl destinations and redirects. `crawl_page` converts readable HTML to Markdown, and `main` saves pages into a crawl session directory.
- `agents/web-search-agent/target_urls.yaml` supplies the standalone crawler's page URLs.
- `agents/tech-article-writer-agent/agent.py` builds and runs the research-and-writing pipeline through `run_workflow`. `ResearchReferences` coordinates search and crawling through `ResearchReferences.run`. `WriteArticle` stores the model profile in `WriteArticle.__init__`, and `WriteArticle.run` drafts and saves the result. `save_article` validates citations and writes Markdown to a unique article directory.
- `agents/logs-cleanup-agent/agent.py` wires the standalone log cleanup pipeline. Its `build_agent` calls the factory with its private profile.
- `agents/browser-agent/agent.py` forwards the previous standalone module command to the Playwright agent.
- `agents/playwright-agent/browser.py` captures a page from an isolated Chrome session.
  - `is_web_url` checks that an address is HTTP(S) and has no credentials. `capture_page` navigates to it, closes Chrome after capture, and saves the HTML and full-page PNG to a unique folder.
- `agents/playwright-agent/agent.py` runs the capture and review workflow for chat and standalone use.
  - `urls_in` extracts URLs from chat text. `start_url_for` selects the user-supplied or delegated URL and defaults to the Google homepage.
  - `review_screenshot` sends the saved image to the private vision agent. `run_browser` runs capture and review in order and reports the saved paths even when review fails. `run_workflow` adapts the result for the router. `main` runs the standalone capture command.
- `tools/sqlite_tool.py` exposes `run_query`, which executes one SQL statement, returns rows, a write result, or a structured failure, and supplies an activity outcome. `get_latest_username` reads the most recently inserted nonblank username for terminal prompt labels.
- `tools/cli_tool.py` exposes `run_cli`, which executes an argv-based command with optional input, a working directory, and a timeout. It returns stdout, stderr, exit code, and an error message for the caller.

### `chat-interface/terminal-ui/chat_cli.py`

- `get_router_agent` imports and caches the router after the CLI configures logging. `get_session` retrieves the cached, persistent session functions for its pipeline. `chat` applies the current API route to the cached router generator and forwards the prompt.
- `run_command` handles local slash commands. `response_panel` renders a model reply as Markdown in a terminal panel.
- `chat_response` ensures the configured backend is reachable and formats replies or errors.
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
  - `run_interactive.update_model_panel` refreshes the picker at the bottom of the chat transcript.
  - `run_interactive.start_model_selection` starts activation in the background. `run_interactive.activate_selection` displays the readiness result and applies a verified selection. `run_interactive.start_runner_selection` opens a background connection check. `run_interactive.load_runner` discovers models and displays the list or connection error and reopens runner selection after a failure.
  - `run_interactive.exit_chat` closes the terminal application. `run_interactive.scroll_transcript` handles page navigation.
  - `run_interactive.scroll_log_pane` handles Shift+PgUp and Shift+PgDn for the right pane.
- `setup_inline` runs the numbered setup prompts and shows verified endpoint or startup errors. `run_inline` labels input with the current username and provides replies, log streaming, and prompt inspection without the full-screen UI. Both modes fall back to `You`. `main` configures logging and tracing, enables inline error output, and stops the CLI-managed MLX server on exit.

### `chat-interface/terminal-ui/model_config.py`

- `discover_models` lists models on the selected runner. `activate_config` probes and saves the selected route, releasing the managed MLX process after switching to ASUS.
- `choose_inline` shows numbered options. `configure_inline` sequences the runner, model, and reasoning prompts.
- `reasoning_options` detects the thinking switch in local model templates. `ModelPicker` owns menu and selection state. `ModelPicker.__init__` initializes that state. `ModelPicker.apply_config` installs a verified selection. `ModelPicker.available_models` gets installed local models or the saved remote catalog. `ModelPicker.open` opens the model list. `ModelPicker.open_runners` opens the machine list. `ModelPicker.options` returns choices for the current step. `ModelPicker.panel` renders the menu. `ModelPicker.bind` registers keyboard controls.
  - `ModelPicker.bind.move` moves the highlighted choice. `ModelPicker.bind.choose` opens the reasoning menu or requests activation after confirmation. `ModelPicker.bind.cancel` closes the picker and preserves the active selection.

### `chat-interface/terminal-ui/remote_model_runner.py`

- `request_json` reads an API response and surfaces HTTP errors. `run_ssh` runs a command with the user's OpenSSH authentication.
- `discover_remote_models` inventories GGUF files without starting inference. `forward_is_running` checks the SSH control socket. `ensure_forward` opens or reuses the loopback forward to ASUS.
- `list_models` maps file names to the router's API model IDs. `ensure_remote_models` restores access to the model catalog, starting the router if needed. `activate_remote_model` verifies a completion and returns the exact served ID.

### `chat-interface/terminal-ui/stream_logs.py`

- `format_log_line` styles severity, Haystack sources, digits, quotes, and separators, and can preserve timestamps. `format_log_lines` combines styled records for inline output.
- `agent_label` formats an agent name for the pane. `format_prompt` styles model messages by role with literal text and tool details.
- `ActivityTimeline` manages live turn activity. `ActivityTimeline.__init__` initializes counters and display state. `ActivityTimeline.add_row` appends or updates a bounded row. `ActivityTimeline.start` opens a numbered turn. `ActivityTimeline.finish` shows the elapsed time, status, counts, and divider.
  - `ActivityTimeline._summarize_usage` displays total and split tokens across model calls and reports the last router context measurement.
  - `ActivityTimeline.record` applies model and tool events. `ActivityTimeline.read_logs` updates MLX progress and groups alerts and chained tracebacks. `ActivityTimeline.records` returns recent activity and the transient progress row.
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
  - `SQLiteAgentTest.test_sqlite_diagnoses_once_with_isolated_context` verifies that two failures trigger one tool-free diagnosis and that the advisor receives only metadata.
- `RouterAgentTest` covers the CLI's router session. `RouterAgentTest.setUp` resets the session and mocks the router generator and server startup.
  - `RouterAgentTest.test_registry_exposes_tools_before_building_specialists` checks that the router exposes only public profiles and defers prompt loading.
  - `RouterAgentTest.test_cli_routes_browser_tasks_with_the_original_url` verifies browser dispatch and exact URL preservation.
  - `RouterAgentTest.test_cli_opens_google_without_a_url` verifies that an open-Chrome request captures the Google homepage.
  - `RouterAgentTest.test_cli_delegates_database_requests_to_the_registered_agent` verifies delegation, follow-up history, private model previews, and the SQLite archive for nested calls.
  - `RouterAgentTest.test_cli_reset_tool_clears_history_and_ends_the_turn` checks that the reset is archived with the old turn history and the next prompt gets a new session ID.
  - `RouterAgentTest.test_failed_pipeline_turn_is_archived` checks that an exception preserves the attempted user message and failure type.
  - `RouterAgentTest.test_slash_commands_are_local_and_clear_model_history` checks local command output and confirms `/clear` removes prior messages.
  - `RouterAgentTest.test_model_failure_keeps_the_cli_ready_for_a_new_request` checks request diagnostics and recovery on the next prompt.
  - `RouterAgentTest.test_selected_model_and_reasoning_apply_to_router_and_specialists` checks model and reasoning propagation without probing MLX.
  - `RouterAgentTest.test_inline_cli_shows_error_traceback_without_enabling_logs` checks that inline startup errors print the traceback and leave the session usable.
- `LocalModelStartupTest` checks server startup without running MLX. `LocalModelStartupTest.test_reuse_healthy_server_or_start_the_missing_one` verifies reuse and launch paths.
  - `LocalModelStartupTest.test_picker_requests_activation_after_reasoning_confirmation` checks when the picker requests server startup.
  - `LocalModelStartupTest.test_activation_switches_managed_process_and_probes_selected_model` checks process replacement and response validation.
- `TerminalLogStreamTest` checks terminal log following. `TerminalLogStreamTest.test_stream_reads_existing_and_appended_log_lines` verifies both initial history and new file writes. `TerminalLogStreamTest.test_log_pane_scrolls_by_wrapped_rows` checks the scroll anchor after wrapping.
  - `TerminalLogStreamTest.test_activity_updates_progress_and_preserves_prompt_roles` checks in-place MLX progress, safe prompt formatting, alerts, and turn summaries.
  - `TerminalLogStreamTest.test_activity_keeps_chained_tracebacks_across_log_batches` checks that the error frames and causes stay together across polling intervals.
  - `TerminalLogStreamTest.test_turn_summary_totals_model_calls_and_tracks_router_context` covers nested usage, partial counts, and clearing the context.
  - `TerminalLogStreamTest.test_log_pane_separates_completed_turns` verifies that the turn-end record renders as a divider.
  - `TerminalLogStreamTest.test_log_display_hides_timestamps_and_colors_roles` covers both log formats. `TerminalLogStreamTest.test_log_pane_preserves_color_after_wrapping` checks the styled pane rows. `TerminalLogStreamTest.test_log_display_colors_quotes_and_punctuation` checks quoted text and separators.
- `tests/test_local_model_runner.py` checks a live MLX server. `_complete` verifies the server can generate a completion. `test_model_lifecycle` checks model startup, replacement, reuse, and shutdown. `load_tests` registers the lifecycle check with `unittest`.
- `tests/test_browser_agent.py` checks capture and image delegation with scripted browser and model calls.
  - `BrowserAgentTest.test_workflow_saves_full_page_and_sends_png_to_private_reviewer` checks Chrome cleanup, saved files, and image input to the reviewer.
  - `BrowserAgentTest.test_reports_saved_paths_when_review_fails` checks that capture paths are returned when review fails.
- `tests/test_tech_article_writer.py` contains `ArticleWriterTest`. `test_router_searches_crawls_and_saves_qwen_9b_article` checks the HTML fallback and full source-to-Markdown flow with DDGS absent and scripted responses. `test_each_article_has_its_own_directory_and_invalid_citations_leave_no_file` checks output isolation and citation validation. `test_workflow_reports_no_sources_without_saving_an_article` checks the failure message and traceback. `test_search_falls_back_when_the_model_returns_no_query` checks recovery from a truncated completion. `test_search_continues_on_stack_overflow_after_duckduckgo_challenge` checks provider failover. `test_supplied_sources_skip_search` checks explicit URL handling.

- `tests/test_model_config.py` contains `ModelConfigTest`. `setUp` creates isolated settings paths. `test_export_persists_remote_runner_and_routes_agents` checks persistence and generator routing. `test_legacy_active_model_table_is_upgraded_for_exact_model_id` checks SQLite migration. `test_chat_retargets_the_existing_router_client` checks a warm router's client URLs. `test_first_run_and_models_menu_open_runner_selection` checks both setup entry points. `test_failed_probe_keeps_existing_route` checks failed activation. `test_remote_inventory_works_without_starting_inference` checks SSH-only discovery. `test_remote_router_starts_when_forwarded_api_is_unavailable` checks remote startup. `test_forward_binds_loopback_and_targets_asus_port` checks tunnel arguments and reuse. `test_remote_activation_reuses_server_and_probes_actual_model_id` checks model ID resolution and activation.
