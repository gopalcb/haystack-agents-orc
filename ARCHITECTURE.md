# Local agents architecture

Local Agents is a terminal application built with Haystack. The terminal manages the Mac's MLX runner and the ASUS server's llama.cpp runner. The service factory creates the Haystack generators from agent profiles and loads the route from root `model-config.json` when a profile omits its endpoint.

## Request flow

1. `./chat` starts `chat-interface/terminal-ui/simple_chat_cli.py` using the project virtual environment. The interactive UI pins the prompt below the transcript and shows progress while a turn runs. Interactive and piped modes share `command_handler.py`.
2. `/models` lists models and machines from `chat-interface/terminal-ui/model_data.json`. In interactive mode, selecting a model starts its server if needed and verifies a completion before saving the route to root `model-config.json`. Ordinary prompts use the active runner.
3. The CLI creates a UUID session directory under `.runtime/`. It passes prompts to `invoke_runtime`, which builds a Haystack pipeline from `agents/agents.json`. The CLI reuses that pipeline across turns and rebuilds it after a model change. `SessionRuntime` keeps messages by session ID. `/clear` clears the session history and the visible transcript.
4. The terminal writes runtime and Haystack records and managed model setup output to the session's `run.log`. The interactive transcript appends messages marked `[frontier-log]` with an agent icon while the spinner shows turn progress.

## Storage

The terminal keeps its session log locally. Conversation history lives in memory. Root `config.py` defines project paths and JSON helpers. The `services` package exposes the modules in `logging/`.

### Storage logger

`logging/logger.py` supports standalone loggers with console and locked file handlers under `.runtime/logs/`. It attaches the interactive frontier handler from `logging/frontier_logging.py` to the CLI loggers.

The silo can upload a selected completed log. `write_turn()` saves one record under `.runtime/turns/` and uploads that file. Both uploads use the prefixes in root `silo.json` and retain the local files.
