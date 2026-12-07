# Code map

## Simplified chat CLI

### `chat-interface/terminal-ui/simple_chat_cli.py`

- `format_error` formats a failed turn and includes the path to its session log.
- `run_interactive` pins the prompt box and transcript to the bottom of the terminal.
  - `render_transcript` renders the conversation at the current terminal width.
  - `transcript_cursor` anchors the transcript at the latest line or the current scroll position.
  - `animate` refreshes the screen while a turn is running.
  - `reply` rebuilds the pipeline after a model change, then calls the shared runtime and displays its result or error.
  - `show` appends a transcript entry and scrolls to the latest output.
  - `clear_view` resets the transcript and its render cache.
  - `set_busy` updates input and progress state.
  - `update_model_panel` refreshes the picker in the transcript area.
  - `open_models` opens the shared picker.
  - `submit` dispatches commands and starts turns for prompts.
  - `working_status` renders the spinner above the prompt box.
  - `exit_chat` exits on Ctrl+C or Ctrl+D with an empty prompt.
  - `scroll_transcript` pages through earlier and later turns.
- `run_piped` dispatches commands and submits prompts from standard input. Its `clear_view` clears an attached terminal.
- `main` opens the session log and selects the interactive or piped mode.

## Configuration and entry points

- `chat` launches the full terminal UI with the project's virtual environment.
- `config.py` defines project paths. `load_model_config` reads the saved runner, `load_silo_config` reads archive settings, and `save_json` writes a JSON record.
- Root `config.json` optionally sets the terminal username. Root `model-config.json` stores the active runner and API model. Root `silo.json` configures the archive endpoint, bucket, prefixes, and credentials.
- `model-runner-machine-map.json` records a machine and model inventory. `chat-interface/terminal-ui/model_data.json` supplies the terminal picker catalog and runner settings.
- `agents/agents.json` defines the main agent and its registered specialists. `tools/tools.yaml` documents the registered Python tools `run_query` and `run_cli` as lists of named parameters.

## Full terminal UI

### `chat-interface/terminal-ui/chat_cli.py`

- `submit_prompt` prepares the local runner when needed and invokes the session runtime.
- `run_interactive` hosts chat and log panes. Its `chat_width` measures the chat pane, `render_transcript` formats chat history, and `transcript_cursor` anchors the visible transcript.
- Within `run_interactive`, `animate_loader` refreshes the spinner, `display` appends output, `clear_transcript` resets the view, `set_busy` updates input state, and `open_models` shows the picker.
- Within `run_interactive`, `reply` runs a turn, `submit` dispatches input, `status` renders the busy indicator, and `update_model_panel` updates model setup feedback.
- Within `run_interactive`, `exit_chat` ends the session, `scroll_transcript` and `scroll_log_pane` bind scrolling, `append_log_lines` adds log batches, and `run_with_logs` runs the UI with its log follower.
- `run_inline` processes commands and prompts in a line-based loop. Its `clear_view` clears an attached terminal.
- `format_reply` renders the model response or error, `create_session` creates a UUID runtime directory, and `main` loads configuration, starts logging, and runs the terminal session.

### Terminal helpers

- `chat-interface/terminal-ui/command_handler.py` dispatches commands. `handle_command` handles commands or identifies a prompt, `context_summary` reports token use, and `open_inline_models` lists or activates a model. `bind_model_picker` wires asynchronous setup, with `activate_selection` applying and reporting the selection and `start_selection` scheduling setup.
- `chat-interface/terminal-ui/model_config.py` and `chat-interface/chat-cli/model_config.py` define model picker helpers. In each, `_model_config` builds a flat route, `get_context_window` reads the model limit, `save_model_config` saves the route, `load_models` reads the catalog, `activate_config` starts and verifies a selection, and `configure_inline` prompts for a numbered choice.
- Each model config module defines `ModelPicker`. Its `__init__` initializes state, `apply_config` sets the active route, `open` loads choices, `panel` renders choices, `_is_active` matches the current route, and `bind` registers keyboard actions. The nested `move`, `choose`, and `cancel` callbacks navigate, activate, and close the picker.
- `chat-interface/terminal-ui/remote_model_runner.py` manages runners. `request_json` probes an API, `run_ssh` runs the configured ASUS command, `run_selected_model_if_not_running` starts the remote runner when needed, and `verify_model_running` checks a completion. `ensure_model_server` checks local health, `activate_model` switches and verifies local models, `run_model` manages process startup, `stop_model` shuts down the managed process, `_wait_until_ready` polls startup, and `_server_is_healthy` checks the local endpoint.
- `chat-interface/terminal-ui/stream_logs.py` implements the log pane. `_read_lines` reads complete lines and `follow_log_panel` launches its nested `follow` worker. `LogScrollbar.create_margin` renders the scrollbar when needed. `create_log_panel` assembles the pane using nested `log_content`, `scroll`, and `title` callbacks for its content, scroll controls, and title.

## Services, storage, and tools

- `services/__init__.py` makes modules under `storage-and-analytics/` importable through `services`.
- `services/agent_runtime.py` defines `SessionRecord` for stored messages and `RuntimeWrapper` for the CLI's active session. `SessionRuntime.__init__` sets up session storage, `run_turn` invokes the pipeline and updates history, `get_history` returns a copy, and `clear_session` discards one session. `invoke_runtime` initializes the pipeline on demand and returns the reply in the wrapper.
- `services/haystack_factory.py` defines `AgentProfile` for generator settings. `ChatTurn.run` combines history and new input. `RegisteredAgent.__init__` stores a specialist profile, `_task` validates the delegated message, and `run` and `run_async` dispatch the specialist.
- In the factory, `load_agent_profiles` reads the registry, `load_markdown_files` combines directory instructions, `load_agent_context` loads documents and skills, and `build_context` combines instructions. `build_agent_tools` maps shared and specialist tools, and `load_agent_tools` builds a list of specialist tools. `create_chat_generator` resolves the model endpoint and model ID, `create_agent` attaches the supplied tools, `create_pipeline` connects supplied components, and `main_agent_pipeline` builds the main routing pipeline.
- `storage-and-analytics/logger.py` manages standalone run logs. `setup_logger` opens the log and attaches handlers, `silence_noisy_loggers` reduces client log levels, and `attach_haystack_logging` shares handlers and configures tracing. `QueueLogHandler.__init__` initializes bounded history, `emit` stores and broadcasts records, `subscribe` opens a stream, `recent` reads history, and `unsubscribe` removes a stream.
- In the logger, `attach_stream_handler` adds the queue handler, `start_run_log` opens or reuses a log, and `finish_run_log` closes and uploads it. `_background_job` emits sample records, `start_background_job` and `stop_background_job` manage the worker, and `stream_logs` wraps its nested `event_stream` SSE generator.
- `storage-and-analytics/silo_storage.py` manages archive objects. `DataPayload` describes upload inputs, `_s3_client` caches the client, and `_normalize_prefix` canonicalizes partitions. `create_bucket` ensures a bucket exists, `create_partition` writes its prefix marker, `save_data` uploads a file or JSON, `list_buckets` lists bucket names, and `read_data` reads objects under a prefix. `upload_log_file_silo_bucket` and `upload_turn_file_silo_bucket` upload one file to its configured prefix. `write_turn` saves and uploads one turn.
- `tools/tool_mappings.py` maps tool names to Haystack tools. `tools/cli_tool.py` defines `run_cli` to run a command and collect its result. `tools/sqlite_tool.py` defines `run_query` to execute one SQLite statement.

## Agent modules and instructions

- `agents/browser-agent/agent.py` is a browser agent placeholder.
- `agents/github-agent/agent.py` and `agents/logs-cleanup-agent/agent.py` wire standalone pipelines, each through a local `build_agent`. Their respective `agent.toml`, `github-instructions.md`, and `logs-cleanup-instructions.md` files describe the profiles and workflows.
- `agents/playwright-agent/agent.py` defines `urls_in` to extract URLs, `start_url_for` to choose a target, `review_screenshot` to request a vision description, `run_browser` to capture and review the page, `run_workflow` to expose that flow to an agent, and `main` to run it from the CLI. Its `browser.py` defines `is_web_url` to check URL shape and `capture_page` to save HTML and a screenshot. Its `agent.toml` and `README.md` describe the profile and usage.
- `agents/tech-article-writer-agent/agent.py` defines `ResearchReferences.run` to collect sources and `WriteArticle.__init__` and `WriteArticle.run` to configure and invoke drafting. `save_article` validates and saves the draft, and `run_workflow` orchestrates both stages. Its `agent.toml` and `instructions.md` describe the writer.
- `agents/web-search-agent/agent.py` defines `search_ddgs`, `search_duckduckgo`, and `search_stack_exchange` for the search providers. `search_candidates` combines provider results, and `find_reference_urls` selects sources. Its `web_crawler.py` defines `load_target_urls`, `_public_response`, `crawl_page`, and `main` to load targets, fetch public pages, render Markdown, and save a crawl. Its `agent.toml`, `instructions.md`, and `target_urls.yaml` describe the profile and batch targets.
- `agents/error-resolution-agent/agent.toml` and `agents/error-resolution-agent/instructions.md` describe the error advisor. `agents/screenshot-review-agent/agent.toml` and `agents/screenshot-review-agent/instructions.md` describe the vision reviewer.
- `agents/sqlite-agent/documents/instructions.md` and `agents/terminal-agent/documents/instructions.md` describe the registered database and terminal specialists.

## Project files

- `AGENTS.md`, `CODING-RULES.md`, and `github-branching-policy.yaml` define workspace, code, and Git policies.
- `README.md`, `ARCHITECTURE.md`, `CODE-MAP.md`, and `TODO.md` document usage, system boundaries, code responsibilities, and pending work.
- `docs/asus-model-runner-plan.md` and `docs/sqlite-agent-pipeline-plan.md` describe the runner and SQLite designs.
- `pyproject.toml` and `requirements.txt` describe packaging and dependencies. `.gitignore` and `.vscode/settings.json` configure ignored paths and editor behavior.
