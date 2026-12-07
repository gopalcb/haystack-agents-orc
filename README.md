# Local Agents CLI

Run `./chat` from the repository root. The launcher uses `.venv/bin/python` directly, so you can run it without activating the virtual environment. From another directory, run the launcher's absolute path. A symlink to the launcher on your `PATH` lets you run it as `chat`.

For a new checkout, use Python 3.13 or newer to create the environment with `python3 -m venv .venv` and install dependencies with `.venv/bin/python -m pip install -r requirements.txt`.

The CLI sends prompts to the router. It discovers specialists from their `agents/<id>/agent.toml` profiles and builds each specialist when a task is delegated.

The CLI expects `config/model-config.json` at startup. Set `username` in `.runtime/config.json` to customize the prompt label, which defaults to `You`. Use `/models` to change the selection. Chat verifies the model with a short completion before saving it. The router and its specialists use that OpenAI-compatible API route.

Model lists, reasoning presets, and runner settings are in `chat-interface/terminal-ui/model_data.json`. Archive settings are in `config/silo.json`. For local silo credentials, use `config/silo-credentials.json` with `aws_access_key_id` and `aws_secret_access_key`, or configure the SDK credential chain.

| Runner | How it works |
| --- | --- |
| `gb-macbook-air-16gb` | Chat starts or switches the local MLX server at `http://127.0.0.1:8080/v1`. |
| `asus-rog-16gb` | Starts llama.cpp over SSH when needed and verifies the selected model at `http://192.168.68.50:6669/v1`. |

Chat uses the Mac’s existing OpenSSH credentials to start the ASUS server. Model requests go directly to the ASUS LAN address on port 6669. Chat stops its own MLX process when switching to ASUS or exiting. A saved selection restores the API route at launch. If its server is stopped, select the model in `/models` to start it before chatting.

| Command | Action |
| --- | --- |
| `/models` | Choose a model and machine from one list. Use Up/Down and Enter or Esc to cancel. Piped input shows the model list. |
| `/context` | Show the runner's context limit or the local model's limit from `config.json` and the prompt-plus-completion token count from the last model request. |
| `/clear` | Clear the conversation and the visible transcript in terminal mode. |

The full-screen view gives chat the left 60% and the session log the right 40%. New log lines appear at the bottom. Use PgUp and PgDn for chat, or Shift+PgUp and Shift+PgDn to scroll the right pane.

Each launch creates `.runtime/<session-id>/`. The file `run.log` contains application logs, Haystack model and tool traces, and managed MLX output. The `turns/` directory holds one JSON file per submitted prompt, with the displayed reply and Haystack result or the failure details. `/clear` resets the live conversation. The files stay in the same session folder.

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
