# Code map

Repository files and symbols are listed by responsibility. Test code is omitted. For the overall request flow, see [ARCHITECTURE.md](ARCHITECTURE.md).

## Project files

| File | Purpose |
| --- | --- |
| `.gitignore` | Excludes Python artifacts, virtual environments, session logs, SQLite runtime files, the ASUS SSH socket, local silo archives, generated model configuration, crawl output, generated articles, and Chrome captures. |
| `.python-version` | Selects Python 3.13 for local tooling. |
| `.vscode/settings.json` | Points VS Code at the project virtual environment and adds the terminal UI import directory for Python navigation. |
| `pyproject.toml` | Declares project metadata and the build configuration. |
| `requirements.txt` | Lists CLI, Haystack, S3, logging, search, crawler, Playwright, and platform-specific MLX dependencies. |
| `services/__init__.py` | Resolves repository paths and exposes the storage modules under `services`. |
| `chat-interface/terminal-ui/model_data.json` | Defines model machines, model IDs, reasoning presets, and runner startup settings. |
| `config/silo.json` | Defines the archive endpoint, bucket, and prefixes. |
| `chat` | Starts the terminal UI with the project virtual environment from any working directory. |
| `README.md` | Explains how to use the terminal CLI and standalone web tools. |
| `TODO.md` | Holds the maintainer's backlog. |
| `ARCHITECTURE.md` | Describes request flow, storage, and runtime setup. |
| `AGENTS.md` | Tells coding agents how to use and maintain the project guides. |
| `CODING-RULES.md` | Records standing project coding decisions and user preferences. |
| `CODE-MAP.md` | Indexes repository files and symbols for navigation and reuse. |
| `github-branching-policy.yaml` | Defines permitted GitHub branch and pull request operations. |
| `docs/asus-model-runner-plan.md` | Describes direct ASUS API access, model verification, persistence, and checks. |
| `docs/sqlite-agent-pipeline-plan.md` | Records the original pipeline work plan and verification commands. |
| `data/json-data/model-runner-machine-map.json` | Captures the runner records and active model selection from `data/models.db`. |
| `agents/sqlite-agent/agent.toml` | Registers the SQLite specialist, database tools, and error advisor. |
| `agents/sqlite-agent/sqlite-ops-instructions.md` | Supplies the SQLite system prompt, table rules, and error handling guidance. |
| `agents/router-agent/agent.toml` | Configures the chat router's prompt and excludes it from specialist routing. |
| `agents/router-agent/router-agent-instructions.md` | Tells the router how to delegate, relay results, and reset chat. |
| `agents/github-agent/agent.toml` | Registers the GitHub specialist and its command tool. |
| `agents/github-agent/github-instructions.md` | Supplies pull and push instructions, repo path requirements, and confirmation. |
| `agents/logs-cleanup-agent/agent.toml` | Configures the standalone log cleanup specialist. |
| `agents/logs-cleanup-agent/logs-cleanup-instructions.md` | Directs the cleanup agent to the shared silo log archive. |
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

### `services/agent_runtime.py`

- `initialize_runtime` configures the existing session log and native Haystack tracing, then builds and warms up the router. `initialize_runtime.close_logging` restores prior logging and tracing when the caller closes the session.
- `invoke_main_agent` submits one prompt to the existing runtime session.
- `AgentRuntime` binds the router, current model, and session log. `AgentRuntime.__init__` exposes the chat session’s run, reset, and context functions. `AgentRuntime.apply_model_config` applies a terminal model selection to the router's Haystack client.

### `services/execution_loop.py`

- `build_main_agent` builds the router from its profile and routing tools using the Haystack factory.

### `services/chat_session.py`

- `chat_user_messages` holds user-authored messages during a turn.
- `create_chat_session` binds a Haystack agent or standalone pipeline to a conversation.
  - `create_chat_session.run_chat` runs the model and tool loop and handles history, context usage, browser results, and reset requests.
  - `create_chat_session.chat` invokes the turn and writes successful and failed results to the session directory.
  - `create_chat_session.reset` clears live history and token usage.
  - `create_chat_session.get_context_tokens_used` reads the latest token total.

### `services/haystack_factory.py`

Builds Haystack pipelines, agents, and generators.

- `AgentProfile` defines agent identity, context, tools, model ID, optional API URL, generation settings, and timeout.
- `agent_directory` resolves an agent ID to its own directory. `load_system_context` reads that agent's Markdown instructions and removes leading frontmatter.
- `get_model_context_window` reads the runner's configured limit or the token limit in local model metadata.
- `build_chat_generator` uses the profile endpoint or `DEFAULT_API_BASE_URL` for profile calls. Model-key-only calls also support the configured runner.
- `create_agent` configures an agent with its generator, system prompt, tools, and exit conditions.
- `load_agent_profile` reads an agent's TOML profile. `create_registered_agent` builds a specialist from its context and assigned tools. `PROFILE_TOOLS` names the tools profiles can use.
- `ErrorDiagnosisHook` attaches optional advice to a SQLite failure. `ErrorDiagnosisHook.__init__` sets the advisor ID. `ErrorDiagnosisHook._diagnose` runs the tool-free advisor on a small metadata payload. `ErrorDiagnosisHook.run` updates the failed result once per parent run. `ErrorDiagnosisHook.run_async` handles asynchronous runs. `ErrorDiagnosisHook.to_dict` and `ErrorDiagnosisHook.from_dict` serialize the hook settings.
- `RegisteredAgent` defers specialist creation. `RegisteredAgent.__init__` stores the profile. `RegisteredAgent._task` validates the delegated message. `RegisteredAgent.run` and `RegisteredAgent.run_async` dispatch to the specialist or its configured workflow.
- `load_registered_agent_tools` discovers routable TOML profiles and exposes their tools alongside the shared reset tool.
- `create_pipeline` adds named components and connects their sockets.
- `ChatTurn` is the pipeline input component. `ChatTurn.run` appends the user message to the supplied history.
- `request_conversation_reset` publishes the reset response through `reset_conversation_tool`.

### `storage-and-analytics/json_data_handler.py`

- `read_config` reads a JSON object from `config/` or an absolute path.
- `save_config` publishes a JSON object atomically at the supplied path.

### `storage-and-analytics/logger.py`

- `setup_logger` creates a console handler and locks the run's file handler against archive cleanup.
- `silence_noisy_loggers` lowers HTTP client logging verbosity.
- `attach_haystack_logging` routes Haystack logs to the application's handlers and installs Haystack's logging tracer or a supplied tracer.
- `QueueLogHandler` buffers formatted records for readers. `QueueLogHandler.__init__` initializes history and subscriber state. `QueueLogHandler.emit` publishes a record. `QueueLogHandler.subscribe` returns a history snapshot and live queue. `QueueLogHandler.recent` reads recent records. `QueueLogHandler.unsubscribe` detaches a queue.
- `attach_stream_handler` registers a formatted queue handler on a logger.
- `start_run_log` opens the live run file on demand. `finish_run_log` closes and uploads it.
- `_background_job` emits sample worker logs. `start_background_job` starts that worker, and `stop_background_job` signals it to stop.
- `stream_logs` returns a Flask server-sent event response. `stream_logs.event_stream` sends history, live records, and keepalives and removes its subscription on close.

### `storage-and-analytics/silo_storage.py`

- `_s3_client` creates and caches the configured client on first use.
- `DataPayload` describes a file or JSON payload with an optional object key.
- `_normalize_prefix` removes surrounding whitespace and slashes and adds one trailing slash to nonempty prefixes.
- `create_bucket` checks for a bucket and creates it if missing.
- `create_partition` ensures a bucket exists and writes a marker for a nonempty prefix.
- `save_data` uploads a local file or JSON payload and returns its object key.
- `list_buckets` returns bucket names from the shared S3 client.
- `read_data` reads objects across listing pages, skips partition and directory markers, and returns decoded JSON or bytes by object key.

- `lock_directory` serializes archive scans and live log creation across processes.
- `_archive_files` uploads closed files and removes older local copies after each upload succeeds.
- `save_logs` uploads closed run logs. `save_turn_data` uploads turn files.
- `write_turn` atomically writes one turn as JSON, then attempts to archive it.

## Agents and tools

- `agents/sqlite-agent/agent.py` wires the standalone SQLite pipeline. Its `build_agent` calls the factory with the same TOML profile used by the router.
- `agents/github-agent/agent.py` wires the standalone GitHub pipeline. Its `build_agent` calls the factory with the same TOML profile used by the router.
- `agents/router-agent/agent.py` defines `build_agent`, which delegates router construction to the execution loop.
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
- `tools/tools.json` exports the current profile and public routing tools as OpenAI Chat Completions function schemas.
- `tools/sqlite_tool.py` exposes `run_query`, which executes one SQL statement, returns rows, a write result, or a structured failure. `get_latest_username` reads the most recently inserted nonblank username from SQLite.
- `tools/cli_tool.py` exposes `run_cli`, which executes an argv-based command with optional input, a working directory, and a timeout. It returns stdout, stderr, exit code, and an error message for the caller.

### `chat-interface/terminal-ui/command_handler.py`

- `handle_command` normalizes input, dispatches local commands, and identifies prompts and quit requests.
- `context_summary` reports the selected model's context window and last request usage.
- `open_inline_models` shows the static catalog for piped input or runs model setup for a terminal prompt.
- `bind_model_picker` wires the full-screen picker to model activation. `bind_model_picker.start_selection` starts the task. `bind_model_picker.activate_selection` verifies the runner and reports its result.

### `chat-interface/terminal-ui/chat_cli.py`

- `run_interactive` builds the full-screen chat and log columns and defines the helpers below.
  - `run_interactive.chat_width` gives chat 60% of the split width.
  - `run_interactive.render_transcript` renders and caches formatted transcript rows.
  - `run_interactive.transcript_cursor` positions the transcript at its scroll anchor.
  - `run_interactive.animate_loader` redraws the spinner while a chat turn is active.
  - `run_interactive.display` appends chat content and follows the latest row. `run_interactive.clear_transcript` empties the transcript and its cache.
  - `run_interactive.set_busy` changes the input state and redraws the terminal.
  - `run_interactive.open_models` displays the picker. `run_interactive.update_model_panel` replaces or removes the displayed picker panel.
  - `run_interactive.reply` runs a turn in a worker and displays its result.
  - `run_interactive.submit` hands input to the command handler or queues it as a chat prompt. `run_interactive.status` shows keyboard help or the busy indicator.
  - `run_interactive.exit_chat` closes the terminal application. `run_interactive.scroll_transcript` handles page navigation.
  - `run_interactive.scroll_log_pane` handles Shift+PgUp and Shift+PgDn.
  - `run_interactive.append_log_lines` updates the pane's buffer and requests a redraw on the UI loop. `run_interactive.run_with_logs` runs the UI while the log follower is active.
- `run_inline` reads inputs and displays replies. `run_inline.clear_view` clears the display when attached to a terminal.
- `format_reply` renders model replies as Markdown or errors as red terminal text.
- `create_session` creates a UUID directory for one terminal launch.
- `main` reads the terminal username, opens the runtime, creates the picker from the required model configuration, selects a terminal mode, and stops the CLI-managed MLX server on exit.

### `chat-interface/terminal-ui/model_config.py`

- `_model_config` combines runner metadata, model selection, and API routes into one dictionary.
- `load_model_config` reads the saved model dictionary directly from `config/model-config.json`. `save_model_config` writes the selection to that file.
- `load_models` builds selectable entries from the static model catalog. `activate_config` starts the selected backend if needed, verifies the model, and saves its route.
- `configure_inline` shows the numbered catalog and reads one model selection.
- `ModelPicker` owns the full-screen model menu. `ModelPicker.__init__` initializes its state. `ModelPicker.apply_config` records the selection for display. `ModelPicker.open` loads the catalog and highlights the active model. `ModelPicker.panel` renders the list. `ModelPicker.bind` registers keyboard controls.
  - `ModelPicker.bind.move` moves the highlight. `ModelPicker.bind.choose` requests activation of the highlighted model. `ModelPicker.bind.cancel` closes the picker and keeps the active selection.
- `ModelPicker._is_active` compares the runner name and model with the current selection.

### `chat-interface/terminal-ui/remote_model_runner.py`

- `request_json` reads a direct API response and surfaces HTTP errors.
- `run_ssh` sends the server startup script using the user's OpenSSH credentials.
- `run_selected_model_if_not_running` checks the direct ASUS API, starts llama.cpp over SSH when needed, and confirms that the API is reachable.
- `verify_model_running` checks that the selected model returns a completion through the direct API.
- `ensure_model_server` reuses a healthy endpoint or launches the configured model.
- `activate_model` switches the managed server when needed and probes a completion from the selected model.
- `run_model` starts or reuses the local MLX server and respects explicit replacement requests.
- `stop_model` stops the managed server process and clears its state.
- `_wait_until_ready` polls the server's health endpoint until it is ready, exits, or times out.
- `_server_is_healthy` probes the local MLX health endpoint.

### `chat-interface/terminal-ui/stream_logs.py`

- `_read_lines` reads complete lines from the current run-log cursor and retains up to the pane's history limit.
- `follow_log_panel` manages the log reader thread. `follow_log_panel.follow` opens the log, polls for complete lines, and delivers batches.
- `LogScrollbar` is the right-pane scrollbar. `LogScrollbar.create_margin` draws it only when log rows overflow.
- `create_log_panel` builds the right pane. `create_log_panel.title` shows the scroll keys and log path. `create_log_panel.log_content` caches wrapped entries and anchors the visible rows. `create_log_panel.scroll` pages through the buffer.
