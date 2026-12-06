# Local Agents CLI

Run `./chat` from the repository root. The launcher uses `.venv/bin/python` directly, so you can run it without activating the virtual environment. From another directory, run the launcher's absolute path. A symlink to the launcher on your `PATH` lets you run it as `chat`.

For a new checkout, use Python 3.13 or newer to create the environment with `python3 -m venv .venv` and install dependencies with `.venv/bin/python -m pip install -r requirements.txt`.

The CLI sends prompts to the router. It discovers specialists from their `agents/<id>/agent.toml` profiles and builds each specialist when a task is delegated.

On first interactive launch, choose a model runner machine and one of its available models. Chat verifies the model with a short completion before saving the selection in `data/models.db` and exporting it to `model-config.json`. The router and its specialists use the exported OpenAI-compatible API.

| Runner | How it works |
| --- | --- |
| `gb-macbook-air-16gb` | Chat discovers MLX models under `/Users/gb/models` and starts or switches its local server at `http://127.0.0.1:8080/v1`. |
| `asus-rog-16gb` | Chat lists GGUF files in `~/models` over SSH as `gb@192.168.68.50`. Selecting a model starts or reuses llama.cpp on port 6669 and verifies a completion through `http://127.0.0.1:16669/v1`. |

The ASUS connection uses the Mac’s OpenSSH and Keychain configuration. SSH access and TCP forwarding must be permitted. The forward listens on Mac loopback and stays available after chat exits. The remote router keeps one model loaded at a time and writes to `~/llama-6669.log`. Chat stops its own MLX process when switching to ASUS or exiting. An ASUS selection saved by the LAN-based version opens setup again so the new route can be verified. [llama.cpp router mode](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md#router-mode)

| Command | Action |
| --- | --- |
| `/models` | Choose a model, or select **Configure model runner machine** to reconfigure or refresh the list. Use Up/Down and Enter or Esc to cancel. Piped input shows the model list. |
| `/context` | Show the runner's context limit or the local model's limit from `config.json` and the prompt-plus-completion token count from the last model request. |
| `/clear` | Clear the conversation and the visible transcript in terminal mode. |
| `/logs` | Show or hide the activity pane. In inline mode, toggle the compact log stream. |
| `/logs raw` | Toggle timestamped chat diagnostics. |
| `/prompt` | Show the messages from the latest model request. Press F2 in full-screen mode to inspect them during a turn. |

The full-screen view gives chat the left 60% and activity the right 40%. New activity appears at the bottom. Use PgUp and PgDn for chat, or Shift+PgUp and Shift+PgDn to scroll the right pane. Hiding the right pane gives chat the full width.

The timeline shows the current prompt preview, one live MLX prompt progress row when counters are available, tool outcomes and timings, and warnings or errors. Each turn ends with model call counts, total and input/output tokens across the router and specialists, and the last router request's context usage against its configured limit. Missing usage is marked as partial or unavailable. Errors include chained Python tracebacks in Activity, the saved run log, and inline stderr. `/prompt` shows the latest request's messages by role. The previews and prompt details stay in terminal memory. The raw view shows the current file as `../logs/<file>`.

Each submitted chat prompt starts below a divider. The `working...` spinner stays visible until a reply or error appears, and the right pane adds a divider after the turn's logs.

Chat turns are archived locally in `data/multi_agent_system.db`. `chat_turns` holds the user message and displayed reply or failure type, `chat_tool_calls` holds invocation names, parent calls, outcomes, and timings, and `chat_model_calls` holds reported token usage. `/clear` starts a new conversation and keeps the archived turns. Each new CLI launch starts with an empty live conversation.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the pipeline, tools, and database layout.

The selection applies to the router and all delegated agents until you exit chat. The installed Qwen 3.5 4B and 9B chat templates support Thinking Off and On. The Phi-4 Mini Instruct and Qwen2.5 Coder 14B Instruct checkpoints offer Default. [Qwen 3.5 4B](https://huggingface.co/Qwen/Qwen3.5-4B) · [Qwen 3.5 9B](https://huggingface.co/Qwen/Qwen3.5-9B) · [Phi-4 Mini Instruct](https://huggingface.co/microsoft/Phi-4-mini-instruct) · [Qwen2.5 Coder 14B Instruct](https://huggingface.co/Qwen/Qwen2.5-Coder-14B-Instruct)

## Add a specialist profile

Create `agents/<id>/agent.toml` with a routing `description`, a `context_files` list relative to that agent's directory, and a `tools` list of names from `PROFILE_TOOLS` in `services/haystack_factory.py`. The factory defaults to `Qwen3.5-4B-MLX-4bit` and 15 agent steps. Use `model_key` for the profile's fallback model or `max_agent_steps` to change the limit. A saved runner selection supplies the active API and model. Restart the CLI after changing profiles.

Set `routable = false` for internal profiles. The SQLite profile uses `error_agent` to request one advisory diagnosis for a failed query. The advisor runs without tools and receives only failure metadata.

Set `workflow = true` for a profile that delegates to its local `agent.py` workflow instead of using the default tool loop. The technical article writer uses this to enforce research before drafting.

## Technical article writer

Start `./chat`, choose a model with `/models`, and enter a brief such as **Write a technical article about Python context managers for intermediate developers.**

The web search agent builds a query, ranks the results, and sends the URLs to the crawler. It tries the optional DDGS integration, DuckDuckGo HTML, and the public Stack Exchange API in order. Include source URLs in the brief to send them directly to the crawler. The active model drafts the article using the readable pages. The CLI reports the saved path under `agents/tech-article-writer-agent/generated-articles/<article-folder>/article.md`. Each article has its own folder and ends with links to its crawled references.

## Playwright agent

In `./chat`, ask **Capture https://example.com/ and describe the screenshot.** The Playwright agent opens Chrome and saves the rendered HTML and full-page PNG. A private vision agent describes the saved image. [Playwright agent setup and examples](agents/playwright-agent/README.md)

## Web crawler

Add page URLs to `agents/web-search-agent/target_urls.yaml` under `target_urls`.

```yaml
target_urls:
  - https://example.com/
```

Run the crawler from the repository root.

```sh
.venv/bin/python agents/web-search-agent/web_crawler.py
```

Each run with configured URLs creates a timestamped session under `agents/web-search-agent/web-data/`. The crawler saves one Markdown file per successful page, numbered by its position in the YAML list, and exits with status 1 if any page fails.
