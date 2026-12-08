# Local Agents CLI

Run `./chat` from the repository root. The launcher uses `.venv/bin/python` directly, so you can run it without activating the virtual environment. From another directory, run the launcher's absolute path. A symlink to the launcher on your `PATH` lets you run it as `chat`.

For a new checkout, use Python 3.13 or newer to create the environment with `python3 -m venv .venv` and install dependencies with `.venv/bin/python -m pip install -r requirements.txt`.

Both terminal modes send prompts through `services/agent_runtime.py:invoke_runtime`. The service builds the Haystack pipeline on the first prompt and keeps conversation history for the terminal session.

Root `appconfig.yaml` stores the active API route, terminal menus, model runners, and silo settings. Open `/menus` and choose **Configure or switch local/LAN models** to start or switch a runner. The CLI checks for an existing server and waits five seconds after launching a new one before saving the route.

Choose **Configure or switch OpenAI models** to select a hosted model. Set `PAID_LLM_API_KEY` in the ignored `.keys_for_local_use` file or the environment. Interactive chat prompts for a missing key and remembers it for the current process.

| Runner | How it works |
| --- | --- |
| `gb-macbook-air-16gb` | Chat starts or switches the local MLX server at `http://127.0.0.1:8080/v1`. |
| `asus-rog-16gb` | Starts llama.cpp over SSH when needed at `http://192.168.68.50:6669/v1`. |

Chat uses the Mac’s existing OpenSSH credentials to start the ASUS server. The picker checks the ASUS server directly at the LAN address on port 6669. Model servers have their own lifecycle. A saved selection restores the picker state at launch.

Use `/menus` to create a session, switch to an existing session, or configure a model. Use Up and Down to move, Enter to select, and Esc to go back or close the menu. Piped input prints the available menus. Press Ctrl+C or Ctrl+D on an empty prompt to exit.

The interactive view places the input below the transcript and shows progress while the model responds. Use PgUp and PgDn to scroll the transcript.

Each session uses `.runtime/<session-id>/logs/run.log` for runtime records and Haystack logs. Completed turns are saved as JSON under `.runtime/<session-id>/turns/`. The CLI keeps active conversation history and transcripts in memory.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the pipeline, tools, and database layout.

The installed Qwen 3.5 4B and 9B chat templates support Thinking Off and On. The Phi-4 Mini Instruct and Qwen2.5 Coder 14B Instruct checkpoints offer Default. [Qwen 3.5 4B](https://huggingface.co/Qwen/Qwen3.5-4B) · [Qwen 3.5 9B](https://huggingface.co/Qwen/Qwen3.5-9B) · [Phi-4 Mini Instruct](https://huggingface.co/microsoft/Phi-4-mini-instruct) · [Qwen2.5 Coder 14B Instruct](https://huggingface.co/Qwen/Qwen2.5-Coder-14B-Instruct)

## Add a specialist profile

Add a profile with an `id` and a routing `description` to `agents/agents.json`. Use `directory` if the folder under `agents/` differs from the profile ID. Put agent instructions in Markdown files under that folder's `documents/` or `skills/` directory. Profiles default to the active model route and 15 agent steps. Restart the CLI after changing profiles.
