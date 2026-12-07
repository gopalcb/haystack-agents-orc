# Local agents architecture

Local Agents is a terminal application built with Haystack. The terminal manages the Mac's MLX runner and the ASUS server's llama.cpp runner. The service factory creates the Haystack generators from agent profiles and uses the route in `config/model-config.json` when a profile omits its endpoint.

## Request flow

1. `./chat` starts `chat-interface/terminal-ui/chat_cli.py` using the project virtual environment. The full-screen UI places chat on the left and the live session log on the right in a 60/40 split. Both terminal modes dispatch commands through `command_handler.py`, including `/models` to reopen the picker. Both modes list models and their machines from `chat-interface/terminal-ui/model_data.json`. Selecting a model starts its server if needed. A short completion verifies the selection before it is saved. `model_config.py` uses the same flat dictionary for picker entries, the active model, and the selection it writes directly to `config/model-config.json`.
2. `chat-interface/terminal-ui/chat_cli.py` reads the prompt label from `.runtime/config.json` and creates a UUID directory under `.runtime/` on every launch. Both terminal modes check the saved local MLX runner and start it if needed before calling `services/agent_runtime.py:invoke_runtime` with the prompt and a `RuntimeWrapper` for that session. They carry the returned wrapper into the next turn and display its reply.
3. `invoke_runtime` creates the Haystack pipeline on the first prompt and reuses it across turns. The factory reads `agents/agents.json` when it builds the pipeline. It uses the `main-agent` profile for routing and loads specialist instructions from each profile's directory. `SessionRuntime` stores conversation messages by session ID. `/clear` clears that history and the visible transcript. The terminal picker manages server startup, verification, and the saved model selection.
4. The terminal owns `run.log` for the lifetime of the session. It captures runtime and Haystack log records and managed MLX output. A worker thread tails complete lines and hands them to the UI event loop.

The simplified CLI runs with `.venv/bin/python chat-interface/chat-cli/chat_cli.py`. It pins the prompt box to the bottom of the terminal and adds each turn above it, with a spinner while the model responds. It uses the same session runtime and saved model route, assumes the selected runner is already active, and writes its session log under `.runtime/`.

## Storage

The terminal keeps its session log locally. Conversation history lives in memory. The `services` package also exposes standalone JSON configuration and silo helpers from `storage-and-analytics/`.

### Storage logger

`storage-and-analytics/logger.py` configures the `my_service` logger. `start_run_log()` opens or reuses a timestamped file directly under `.runtime/` and adds console, file, and queue handlers. The file handler holds an exclusive lock so archive scans skip active logs. Haystack shares the handlers and uses its logging tracer. Content tracing is opt-in and defaults to off.

The queue handler retains up to 1,000 formatted records and sends new records to subscriber queues. The Flask SSE response sends that history, live records, and idle keepalives. The optional background job emits sample records. The terminal follower reads its supplied file directly. File appends such as managed MLX output reach the tail through the file itself.

`finish_run_log()` closes the active file handler and calls the silo to archive completed logs. The silo skips locked files and keeps the newest eligible file locally after upload.
