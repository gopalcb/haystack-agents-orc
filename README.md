# Local Agents CLI

Run `./chat` from the repository root. The launcher uses `.venv/bin/python` directly, so you can run it without activating the virtual environment. From another directory, run the launcher's absolute path. A symlink to the launcher on your `PATH` lets you run it as `chat`.

For a new checkout, use Python 3.13 or newer to create the environment with `python3 -m venv .venv` and install dependencies with `.venv/bin/python -m pip install -r requirements.txt`.

The CLI sends chat prompts to the router. It discovers SQLite and GitHub from their `agents/<id>/agent.toml` profiles and builds each specialist when a task is delegated.

The first chat starts the configured MLX model if port 8080 has no healthy MLX server. The CLI reuses a healthy server and stops a server it started when you quit. If startup fails, `/logs raw` shows the captured server output.

| Command | Action |
| --- | --- |
| `/models` | List the configured models and mark the active one. |
| `/context` | Show the model's context limit from `config.json` and the prompt-plus-completion token count from the last model request. |
| `/clear` | Clear the conversation and the visible transcript in terminal mode. |
| `/logs` | Show or hide the activity pane. In inline mode, toggle the compact log stream. |
| `/logs raw` | Toggle timestamped diagnostics, including MLX output captured from a server started by the CLI. |
| `/prompt` | Show the messages from the latest model request. Press F2 in full-screen mode to inspect them during a turn. |

The full-screen view gives chat the left 60% and activity the right 40%. New activity appears at the bottom. Use PgUp and PgDn for chat, or Shift+PgUp and Shift+PgDn to scroll the right pane. Hiding the right pane gives chat the full width.

The timeline shows the current prompt preview, one live MLX prompt progress row when counters are available, tool outcomes and timings, and warnings or errors. Errors include chained Python tracebacks in Activity, the saved run log, and inline stderr. `/prompt` shows the latest request's messages by role. The previews and prompt details stay in terminal memory. The raw view shows the current file as `../logs/<file>`.

Each submitted chat prompt starts below a divider. The `working...` spinner stays visible until a reply or error appears, and the right pane adds a divider after the turn's logs.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the pipeline, tools, and database layout.

## Add a specialist profile

Create `agents/<id>/agent.toml` with a routing `description`, a `context_files` list relative to that agent's directory, and a `tools` list of names from `PROFILE_TOOLS` in `services/haystack_factory.py`. The factory defaults to `Qwen3.5-4B-MLX-4bit` and 15 agent steps. Use `model_key` for another model your endpoint serves or `max_agent_steps` to change the limit. Restart the CLI after changing profiles.

Set `routable = false` for internal profiles. The SQLite profile uses `error_agent` to request one advisory diagnosis for a failed query. The advisor runs without tools and receives only failure metadata.

Set `workflow = true` for a profile that delegates to its local `agent.py` workflow instead of using the default tool loop. The technical article writer uses this to enforce research before drafting.

## Technical article writer

Install `requirements.txt` in `.venv` and ensure `Qwen3.5-9B-4bit` is available in the local model directory. Start `./chat` and enter a brief such as **Write a technical article about Python context managers for intermediate developers.**

The web search agent builds a query, ranks the results, and sends the URLs to the crawler. It uses the optional DDGS integration when available and falls back to DuckDuckGo's HTML search using the standard project dependencies. Search needs internet access. Qwen 9B drafts the article using the readable pages. The CLI reports the saved path under `agents/tech-article-writer-agent/generated-articles/<article-folder>/article.md`. Each article has its own folder and ends with links to its crawled references.

## Browser agent

The standalone browser agent uses Qwen 9B and Playwright MCP to read and interact with web pages. See the [browser agent setup and examples](agents/browser-agent/README.md).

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
