# Local agents architecture

Local Agents is a terminal application built with Haystack. The router and SQLite specialist use `Qwen3.5-4B-MLX-4bit` on a local MLX server at `http://127.0.0.1:8080/v1`. The technical article writer requests `Qwen3.5-9B-4bit` from the same endpoint.

## Request flow

1. `./chat` starts `chat-interface/terminal-ui/chat_cli.py` using the project virtual environment. The full-screen UI places chat on the left and turn activity on the right in a 60/40 split. It uses `services/local_model_runner.py` to ensure MLX is ready before a chat turn.
2. `agents/router-agent/agent.py` wires the CLI's Haystack pipeline. The factory discovers `agents/*/agent.toml` and exposes a routing tool for each public profile. Agent IDs use hyphens and tool names use underscores. The router's instructions sit next to its profile.
3. `services/chat_session.py` owns the CLI conversation history and token usage. `ChatTurn` in `services/haystack_factory.py` passes the new message and history to the router. A specialist receives a delegated task with the relevant context supplied by the router. The router's `reset_conversation` tool ends the turn and clears the session.
4. Each delegation builds a fresh specialist from its profile, with context files confined to its own directory and tools drawn from the Python catalog. The specialist receives one delegated user message. Tool calls stay in that run and the router receives its final reply. SQLite and GitHub use the same profiles for their standalone pipelines.
5. `services/chat_activity.py` forwards model inputs and tool timing to the terminal during a turn. The `before_llm` hook supplies the messages and Haystack spans time each tool. Prompt details stay in terminal memory. `stream_logs.py` combines those events with progress, warnings, and chained tracebacks from the run file.
6. SQLite returns structured failures. The `after_tool` hook invokes the private error-resolution agent once per specialist run with the tool name, error code, and a fixed category. The parent receives the original failure and any advice. The advisor has no tools and makes one model call.

## Web crawler

`agents/web-search-agent/web_crawler.py` also runs standalone. It reads `target_urls` from its adjacent YAML file, fetches HTML over HTTP(S), and writes Markdown with each source URL.

## Technical article workflow

1. The router delegates article requests to the profile in `agents/tech-article-writer-agent/`. Its Haystack workflow runs research before drafting.
2. The private web search agent turns the brief into a query, fetches results through the optional `DDGSWebSearch` integration or DuckDuckGo HTML, and ranks the URLs. The writer workflow calls the existing crawler, skips inaccessible pages, and collects up to four distinct readable references.
3. Qwen 9B gets the brief and the crawled Markdown with source numbers. The writer checks the citations, appends the corresponding URLs, and saves one Markdown article per folder. The router gets the saved path or an error.

## Browser agent

`agents/browser-agent/agent.py` runs as a standalone terminal module so browser interaction approvals go directly to the operator. It reuses the agent profile and model configuration without exposing a browser tool to the chat router.

Each task starts an isolated Chromium session through a pinned Playwright MCP subprocess. The Python loop supplies Qwen 9B with the user task, latest accessibility view, and bounded progress notes. It validates one model decision at a time, checks observed origins, and obtains approval for clicks, typing, and dropdown selections. Fresh snapshots provide the evidence for subsequent decisions. The model endpoint is loopback-only, and the browser profile and output directory are temporary.

## Runtime files

| Path | Purpose |
| --- | --- |
| `data/data.db` | SQLite database used by `run_query`, including the `local_apps` table. |
| `data/multi_agent_system.db` | Shared record store used by `services/sqlite_database.py` and the factory's `run_turn()` helper. |
| `logs/` | Per-run logs from `services/logger.py`, resolved from the project root. The terminal's raw view includes output from an MLX subprocess started by the CLI. Reused servers retain their own output destination. |
| `agents/web-search-agent/web-data/<session_data>/` | Markdown files from a single crawl, in a directory named with a UTC timestamp and a unique suffix. |
| `agents/tech-article-writer-agent/generated-articles/<article-folder>/article.md` | One generated technical article and its reference links. |

`services/sqlite_paths.py` resolves `data/` relative to the repository. The database code creates it as needed. If an older checkout has databases outside `data/`, stop their writers and move the databases into `data/` before starting the app.

## Run and verify

Install `requirements.txt` in `.venv` using Python 3.13 or newer. The launcher uses that interpreter without activation. On the first chat, the CLI reuses a healthy MLX server or starts the configured model on port 8080. It routes managed server output to its run log and stops the server it started on exit.

```sh
./chat
.venv/bin/python -m unittest discover -s agents/sqlite-agent -v
.venv/bin/python -m unittest discover -s tests -p test_tech_article_writer.py -v
```

The router and SQLite agent tests use scripted model replies and a temporary database. The model lifecycle test in `tests/` requires local model files and a working MLX runtime.
