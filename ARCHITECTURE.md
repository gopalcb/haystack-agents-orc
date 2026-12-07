# Local agents architecture

Local Agents is a terminal application built with Haystack. The terminal manages the Mac's MLX runner and the ASUS server's llama.cpp runner. The service factory creates the Haystack generators from agent profiles and loads the route from root `model-config.json` when a profile omits its endpoint.

## Request flow

1. `./chat` starts `chat-interface/terminal-ui/simple_chat_cli.py` using the project virtual environment. The CLI uses components for input, transcript, spinner, and log display. Its sole command, `/menus`, renders `cli_ui.menus` through `chat-interface/terminal-ui/program_builder.py`. Python callbacks handle interactive selections.
2. The model submenu lists models and machines from the program map. The picker starts the selected server if needed and verifies a completion before saving the route to root `model-config.json`. The CLI records verified selections and observed running models in the YAML, clearing the running flag when it stops a managed MLX process.
3. The CLI starts with a UUID session directory under `.runtime/`. The menu can create another session or select an existing folder under `.runtime/` and open its `run.log`. `invoke_runtime` builds a Haystack pipeline from `agents/agents.json`. The CLI reuses the pipeline across turns and rebuilds it after a model change. Conversation history and transcripts are kept by session ID for the life of the CLI process.
4. The terminal writes runtime and Haystack records and managed model setup output to the session's `run.log`. The interactive transcript appends messages marked `[frontier-log]` with an agent icon while the spinner shows turn progress.

## Storage

The terminal keeps its session log locally. Conversation history lives in memory. Root `config.py` defines project paths and JSON helpers. The `services` package exposes the modules in `logging/`.

### Storage logger

`logging/logger.py` supports standalone loggers with console and locked file handlers under `.runtime/logs/`. It attaches the interactive frontier handler from `logging/frontier_logging.py` to the CLI loggers.

The silo can upload a selected completed log. `write_turn()` saves one record under `.runtime/turns/` and uploads that file. Both uploads use the prefixes in root `silo.json` and retain the local files.
