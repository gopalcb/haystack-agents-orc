# Local agents architecture

Local Agents is a terminal application built with Haystack. The terminal manages the Mac's MLX runner and the ASUS server's llama.cpp runner. The service factory creates the Haystack generators from agent profiles and loads the route from `active_llm_api` in root `appconfig.yaml` when a profile omits its endpoint.

## Request flow

1. `./chat` starts `chat-interface/terminal-ui/simple_chat_cli.py` using the project virtual environment. The CLI uses components for input, transcript, spinner, and log display. Its sole command, `/menus`, renders `cli_ui.menus` through `chat-interface/terminal-ui/program_builder.py`. Python callbacks handle interactive selections.
2. The two model submenus load their entries from `appconfig.yaml`. Local and LAN selections call `services/model_server_config.py` to start the server with Delegator when needed and verify a completion before saving the route. OpenAI selections resolve `PAID_LLM_API_KEY` from the environment or the ignored `.keys_for_local_use` file. Interactive chat prompts for a missing key and keeps entered keys in memory for the current process. The CLI saves the key reference and model in `active_llm_api`.
3. The CLI starts with a UUID session directory under `.runtime/`. The menu can create another session or select an existing folder under `.runtime/` and open its `logs/run.log`. `invoke_runtime` builds a Haystack pipeline from `agents/agents.json`. The CLI reuses the pipeline across turns and rebuilds it after a model change. Conversation history and transcripts are kept by session ID for the life of the CLI process.
4. The terminal writes runtime and Haystack records and managed model setup output to the session's `logs/run.log`. The interactive transcript appends messages marked `[frontier-log]` with an agent icon while the spinner shows turn progress.

## Storage

Each completed turn writes a JSON record under `.runtime/<session-id>/turns/`. The runtime keeps active conversation history in memory. Root `config.py` defines project paths and reads and updates `appconfig.yaml`. The `services` package exposes the modules in `logging/`.

### Storage logger

`logging/logger.py` supports standalone loggers with console and locked file handlers under `.runtime/<session-id>/logs/`. It attaches the interactive frontier handler from `logging/frontier_logging.py` to the CLI loggers.

The silo can upload a selected completed log. `write_turn()` saves one record under the session’s `turns/` directory and uploads it. Both uploads use the `silo` section of `appconfig.yaml` and retain the local files.

## Code overview

### Entry point and configuration

- `chat` launches the terminal UI with the project virtual environment.
- `appconfig.yaml` stores the active API route, menus, model runners, and silo settings.
- `config.py` manages project paths, configuration reads and writes, and local credential lookup.
- `agents/agents.json` registers the main agent and its SQLite and terminal specialists.

### Terminal UI

Files in `chat-interface/terminal-ui/`.

- `simple_chat_cli.py` runs interactive and piped chat, manages sessions, and submits turns.
- `program_builder.py` renders `/menus` and handles session and model selections.
- `stream_logs.py` provides a scrollable pane for following a log file.
- `components/chat_inputbox.py` renders the wrapping prompt and blinking cursor.
- `components/spinner_component.py` shows progress during a turn.
- `components/log_display.py` appends queued progress logs.
- `components/output_display.py` renders prompts, replies, errors, and the session transcript.

### Runtime and logging

- `services/agent_runtime.py` runs chat turns, keeps conversation history, and saves completed turns.
- `services/haystack_factory.py` builds the Haystack pipeline, configures model clients, and wires specialist routing.
- `services/model_server_config.py` starts and verifies local MLX and LAN llama.cpp servers and stops managed local servers.
- `services/__init__.py` exposes the application logging modules through `services`.
- `logging/logger.py` configures session log handlers and Haystack logging.
- `logging/frontier_logging.py` queues marked progress records for the terminal.
- `logging/silo_storage.py` reads and writes archive objects and uploads selected session logs and turns.

### Tools

- `tools/tool_mappings.py` registers the tools available to Haystack agents.
- `tools/tools.yaml` documents the registered tools and their parameters.
- `tools/sqlite_tool.py` executes SQL against the local SQLite database.
- `tools/cli_tool.py` runs shell commands through Delegator and captures their results.
