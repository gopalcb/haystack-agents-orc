# Local agents architecture

Local Agents is a terminal application built with Haystack. The terminal configures either the Mac's MLX endpoint or the ASUS server's llama.cpp endpoint. The active API and model apply to the router and its specialists. The factory falls back to local MLX and the agent profile defaults before a selection exists.

## Request flow

1. `./chat` starts `chat-interface/terminal-ui/chat_cli.py` using the project virtual environment. The full-screen UI places chat on the left and turn activity on the right in a 60/40 split. When the exported config is missing, the terminal opens the runner picker. `/models` can reopen runner setup. The picker discovers models from the Mac's model directory or the ASUS machine's `~/models` directory over SSH. A short completion verifies the selection before it is saved. `services/model_settings.py` stores runner metadata and the active model in SQLite, then exports the API route to JSON.
2. `agents/router-agent/agent.py` wires the CLI's Haystack pipeline. The factory discovers `agents/*/agent.toml` and exposes a routing tool for each public profile. Agent IDs use hyphens and tool names use underscores. The router's instructions sit next to its profile.
3. `services/chat_session.py` owns the CLI conversation history and token usage. `ChatTurn` in `services/haystack_factory.py` passes the new message and history to the router. A specialist receives only its delegated task. At the end of each pipeline turn, the session archives the user message, reply or failure type, and observed tool and model activity in SQLite. Resetting starts a new session ID.
4. Each delegation builds a fresh specialist from its profile and loads context from its own directory. Specialists use the shared tool catalog or supply tools through a workflow. Each specialist receives one delegated user message, and the router receives its final reply. SQLite and GitHub use the same profiles for their standalone pipelines.
5. `services/chat_activity.py` forwards model inputs, reported token counts, and tool timing to the terminal during a turn. The `before_llm` hook supplies the messages and Haystack spans report completed model calls and time each tool. Prompt details stay in terminal memory. `stream_logs.py` combines those events with progress, warnings, and chained tracebacks, and summarizes the turn's usage across the router and specialists.
6. SQLite returns structured failures. The `after_tool` hook invokes the private error-resolution agent once per specialist run with the tool name, error code, and a fixed category. The parent receives the original failure and any advice. The advisor has no tools and makes one model call.

## Web crawler

`agents/web-search-agent/web_crawler.py` also runs standalone. It reads `target_urls` from its adjacent YAML file, fetches HTML over HTTP(S), and writes Markdown with each source URL.

## Technical article workflow

1. The router delegates article requests to the profile in `agents/tech-article-writer-agent/`. Its Haystack workflow runs research before drafting.
2. The private web search agent uses supplied reference URLs directly. Otherwise it turns the brief into a query, tries the optional `DDGSWebSearch` integration, DuckDuckGo HTML, and the public Stack Exchange API in order, then ranks the URLs. The writer workflow calls the existing crawler, skips inaccessible pages, and collects up to four distinct readable references.
3. The active model gets the brief and the crawled Markdown with source numbers. The writer checks the citations, appends the corresponding URLs, and saves one Markdown article per folder. The router gets the saved path or an error.

## Playwright agent

`./chat` routes page capture requests to `playwright_agent`. The workflow preserves user-supplied URLs. A request to open Chrome without a URL starts on the Google homepage.

`browser.py` uses Python Playwright to open an isolated Chrome session, load one page, and capture its rendered HTML and full scrollable screenshot. The workflow saves both files together and sends the PNG to the private, tool-free screenshot review agent in one Haystack model call. The reviewer uses the configured endpoint and needs an image-capable model. The router returns the saved paths and description directly.

## Runtime files

| Path | Purpose |
| --- | --- |
| `data/data.db` | SQLite database used by `run_query`, including the `local_apps` table. |
| `data/multi_agent_system.db` | Shared store. The CLI writes `chat_turns`, `chat_tool_calls`, and `chat_model_calls` through `services/sqlite_database.py`. The factory's direct `run_turn()` helper uses the legacy `chat_messages` table. |
| `data/models.db` | SQLite runner addresses, SSH target, and last verified model selection and API ID. |
| `model-config.json` | Generated OpenAI-compatible API URL and model ID read by the chat factory. |
| `logs/` | Per-run chat logs from `services/logger.py`, resolved from the project root, including output from the managed MLX server. |
| `agents/web-search-agent/web-data/<session_data>/` | Markdown files from a single crawl, in a directory named with a UTC timestamp and a unique suffix. |
| `agents/tech-article-writer-agent/generated-articles/<article-folder>/article.md` | One generated technical article and its reference links. |
| `agents/playwright-agent/page-resources/<capture-id>/` | Rendered `page.html` and full-page `screenshot.png` from one Chrome capture. |

`services/sqlite_paths.py` resolves `data/` relative to the repository. The database code creates it as needed. If an older checkout has databases outside `data/`, stop their writers and move the databases into `data/` before starting the app.

## Run and verify

Install `requirements.txt` in `.venv` using Python 3.13 or newer. The launcher uses that interpreter without activation. The CLI starts MLX when needed and stops its own server on exit. On the ASUS, the CLI opens a persistent SSH forward from Mac loopback port 16669 to the server's port 6669. It starts the remote router when the forwarded API is unavailable. The selected GGUF is loaded on demand during the verification completion. Subsequent chat turns restore the forward if it dropped. Standalone agents use the exported endpoint and rely on the running forward for ASUS.

```sh
./chat
.venv/bin/python -m unittest discover -s agents/sqlite-agent -v
.venv/bin/python -m unittest discover -s tests -p test_tech_article_writer.py -v
```

The router and SQLite agent tests use scripted model replies and a temporary database. The model lifecycle test in `tests/` requires local model files and a working MLX runtime.
