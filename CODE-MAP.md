# Code map

## Simplified chat CLI

### `chat-interface/terminal-ui/simple_chat_cli.py`

- `run_interactive` assembles the terminal components and coordinates prompts, commands, and model turns.
  - `reply` rebuilds the pipeline after a model change, invokes the runtime, records the running model, and sends the result to the output display.
  - `set_busy` toggles the spinner and redraws the UI.
  - `update_command` replaces transient command content and requests a redraw.
  - `switch_session` switches the active session ID, transcript, and log path.
  - `submit` routes menu input and starts turns for prompts.
  - `exit_chat` exits on Ctrl+C or Ctrl+D with an empty prompt.
- `run_piped` lists `/menus`, submits prompts from standard input, and records the running model after a reply.
- `main` opens the session log and selects the interactive or piped mode. Its `switch_log` callback replaces the file handler when the active session changes.

### Components in `chat-interface/terminal-ui/components/`

- `chat_inputbox.py` constructs the padded, wrapping prompt. `ChatInputBox.__init__` configures its buffer, focused input window, and frame. `_PromptContent.get_height_for_line` measures wraps and counts the caret cell when scrolling. `_PromptControl.create_content` hides the native cursor and uses its nested `draw_line` to render the blinking amber caret without changing input text.
- `spinner_component.py` defines `SpinnerComponent`. Its `__init__` builds the conditional spinner row, `_working_status` renders the current frame, and `animate` schedules redraws while active.
- `log_display.py` defines `drain_frontier_logs` to append queued progress messages in order.
- `output_display.py` defines `format_error` to render exceptions and the session log path. `OutputDisplay.__init__` builds the transcript window and cache, `_render` formats the transcript and active command, `_content` supplies the rendered text, and `_cursor` anchors the scroll position.
- In `OutputDisplay`, `follow_latest` resets the viewport to its tail, `append` adds an entry, `show` appends and follows it, `show_prompt` formats submitted input, and `finish_turn` appends a result and divider. `switch_session` restores that session's in-memory transcript. `update_command` replaces transient content and refreshes the view, and `print_transcript` prints the active transcript on exit. `bind` registers Page Up and Page Down through its nested `scroll_transcript` callback.

## Configuration and entry points

- `chat` launches the simplified terminal UI with the project's virtual environment.
- `config.py` defines project paths. `load_model_config` reads the saved runner, `load_silo_config` reads archive settings, and `save_json` writes a JSON record.
- Root `config.json` optionally sets the terminal username. Root `model-config.json` stores the active runner and API model. Root `silo.json` configures the archive endpoint, bucket, prefixes, and credentials.
- `model-runner-machine-map.json` records a machine and model inventory. `chat-interface/terminal-ui/terminal_program_map.yaml` supplies the `cli_ui.menus` layout, model and runner definitions, and model status.
- `agents/agents.json` defines the main agent and its registered specialists. `tools/tools.yaml` documents the registered Python tools `run_query` and `run_cli` as lists of named parameters.

## Terminal helpers

- `chat-interface/terminal-ui/program_builder.py` defines `get_root_options` to read `cli_ui.menus`, `get_menu_panel` to render choices, `show_menus` to print the root menu, and `list_sessions` to list immediate runtime directories.
- Its `bind_menus` derives the session root from the initial log path, wires keyboard controls, and returns `menu_visible` and `handle_input` for the CLI. `show_choices` shows a selectable panel, `show_error` reports a menu error, and `open_menu` resets to the root choices. `activate_session` switches sessions, and `submit_session_name` validates and creates a directory. `activate_model` schedules `activate_selection` on the active application to verify and apply the model. The nested `move`, `choose`, and `cancel` callbacks navigate, dispatch, and dismiss menu choices.

- `chat-interface/terminal-ui/terminal_program_map.py` defines `load_program_map` to read the YAML, `get_model_menu` to find a model picker, `update_model_state` to record an observation, and `_save_program_map` to atomically publish status changes.
- `chat-interface/terminal-ui/model_config.py` defines model picker helpers. `_model_config` builds a flat route, `save_model_config` saves the route, `load_models` reads the YAML model menu, and `activate_config` verifies and saves a selection.
- The model config module defines `ModelPicker`. Its `__init__` initializes state, `apply_config` sets the active route, `open` loads choices, `panel` renders choices, `_is_active` matches the current route, and `bind` registers keyboard actions. The nested `move`, `choose`, and `cancel` callbacks navigate, activate, and close the picker.
- `chat-interface/terminal-ui/remote_model_runner.py` manages runners. `request_json` probes an API, `run_ssh` runs the configured ASUS command, `run_selected_model_if_not_running` starts the remote runner when needed, and `verify_model_running` checks a completion. `ensure_model_server` checks local health, `activate_model` switches and verifies local models, `run_model` manages process startup, `stop_model` shuts down the managed process, `_wait_until_ready` polls startup, and `_server_is_healthy` checks the local endpoint.
- `chat-interface/terminal-ui/stream_logs.py` provides log-pane utilities. `_read_lines` reads complete lines and `follow_log_panel` launches its nested `follow` worker. `LogScrollbar.create_margin` renders the scrollbar when needed. `create_log_panel` assembles the pane using nested `log_content`, `scroll`, and `title` callbacks for its content, scroll controls, and title.

## Services, storage, and tools

- `services/__init__.py` makes modules under `logging/` importable through `services`.
- `services/agent_runtime.py` defines `SessionRecord` for stored messages and `RuntimeWrapper` for the CLI's active session. `SessionRuntime.__init__` sets up session storage, `run_turn` invokes the pipeline and updates history, `get_history` returns a copy, and `clear_session` discards one session. `invoke_runtime` initializes the pipeline on demand and returns the reply in the wrapper.
- `services/haystack_factory.py` defines `AgentProfile` for generator settings. `ChatTurn.run` combines history and new input. `RegisteredAgent.__init__` stores a specialist profile, `_task` validates the delegated message, and `run` and `run_async` dispatch the specialist.
- In the factory, `load_agent_profiles` reads the registry, `load_markdown_files` combines directory instructions, `load_agent_context` loads documents and skills, and `build_context` combines instructions. `build_agent_tools` maps shared and specialist tools, and `load_agent_tools` builds a list of specialist tools. `create_chat_generator` resolves the model endpoint and model ID, `create_agent` attaches the supplied tools, `create_pipeline` connects supplied components, and `main_agent_pipeline` builds the main routing pipeline.
- `logging/logger.py` configures loggers. `silence_noisy_loggers` lowers client log levels, `attach_haystack_logging` shares handlers and configures tracing, `setup_logger` opens a standalone log, and `attach_cli_frontier_handler` subscribes the interactive CLI to progress records.
- `logging/frontier_logging.py` queues CLI progress. `extract_frontier_message` strips the progress marker. `CliFrontierHandler.__init__` stores the application reference, and `emit` queues a marked message and requests a redraw.
- `logging/silo_storage.py` manages archive objects. `DataPayload` describes upload inputs, `_s3_client` caches the client, and `_normalize_prefix` canonicalizes partitions. `create_bucket` ensures a bucket exists, `create_partition` writes its prefix marker, `save_data` uploads a file or JSON, `list_buckets` lists bucket names, and `read_data` reads objects under a prefix. `upload_log_file_silo_bucket` and `upload_turn_file_silo_bucket` upload one file to its configured prefix. `write_turn` saves and uploads one turn.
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
