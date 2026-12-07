# Local agents architecture

Local Agents is a terminal application built with Haystack. The terminal configures either the Mac's MLX endpoint or the ASUS server's llama.cpp endpoint. A profile uses its own API URL and model ID when supplied. Profiles that omit the URL use the local MLX endpoint.

## Request flow

1. `./chat` starts `chat-interface/terminal-ui/chat_cli.py` using the project virtual environment. The full-screen UI places chat on the left and the live session log on the right in a 60/40 split. Both terminal modes dispatch commands through `command_handler.py`, including `/models` to reopen the picker. Both modes list models and their machines from `chat-interface/terminal-ui/model_data.json`. Selecting a model starts its server if needed. A short completion verifies the selection before it is saved. `model_config.py` uses the same flat dictionary for picker entries, the active model, and the selection it writes directly to `config/model-config.json`.
2. `chat-interface/terminal-ui/chat_cli.py` reads the prompt label from `.runtime/config.json` and creates a UUID directory under `.runtime/` on every launch. The CLI expects the runtime to initialize from that directory, apply the required `config/model-config.json`, and accept prompts. It also hands off new selections after `/models` verifies them.
3. `services/chat_session.py` keeps conversation history and calls Haystack's `Agent.run` with the next message. Haystack owns the model and tool loop. Clearing the conversation resets in-memory history and usage. Every submitted turn stays in the run's `turns/` directory, including turns where the model request fails.
4. The factory discovers `agents/*/agent.toml` and exposes an on-demand tool for each public profile. A specialist gets only its delegated user message. The factory builds the specialist from its own prompt and tool list or dispatches to the profile's configured workflow. SQLite and GitHub also expose standalone pipelines built from those profiles. `tools/tools.json` exports the current shared and routing tool schemas in OpenAI Chat Completions format.
5. The full-screen terminal tails the current log path supplied by the runtime. A worker thread reads existing and appended complete lines from one file cursor and hands them to the UI event loop. Managed MLX output goes to the same file.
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

## Storage

The terminal keeps runtime data locally for each launch. The turn files contain the submitted prompt, the Haystack result and displayed reply, or failure details. The `services` package also exposes standalone JSON configuration and silo helpers from `storage-and-analytics/`.

### Storage logger

`storage-and-analytics/logger.py` configures the `my_service` logger. `start_run_log()` opens or reuses a timestamped file under `storage-and-analytics/logs/` and adds console, file, and queue handlers. The file handler holds an exclusive lock so archive scans skip active logs. Haystack shares the handlers and uses its logging tracer. Content tracing is opt-in and defaults to off.

The queue handler retains up to 1,000 formatted records and sends new records to subscriber queues. The Flask SSE response sends that history, live records, and idle keepalives. The optional background job emits sample records. The terminal follower reads its supplied file directly. File appends such as managed MLX output reach the tail through the file itself.

`finish_run_log()` closes the active file handler and calls the silo to archive completed logs. The silo skips locked files and keeps the newest eligible file locally after upload.

## Runtime files

| Path | Purpose |
| --- | --- |
| `data/data.db` | SQLite database used by `run_query`, including the `local_apps` table. |
| `chat-interface/terminal-ui/model_data.json` | Static model catalog, reasoning presets, and local and ASUS runner settings. |
| `config/model-config.json` | Required runner metadata, model selection, and API route read at terminal startup. |
| `.runtime/config.json` | Optional local `username` for the terminal prompt label. |
| `config/silo.json` | S3-compatible endpoint, archive bucket, and log and turn prefixes. |
| `config/silo-credentials.json` | Optional local S3 credentials. The SDK uses its default credential chain when this file is absent. |
| `.runtime/<session-id>/run.log` | Raw application and Haystack logs, model and tool traces, and output from managed MLX. |
| `.runtime/<session-id>/turns/*.json` | One result or failure record per submitted turn. |
| `agents/web-search-agent/web-data/<session_data>/` | Markdown files from a single crawl, in a directory named with a UTC timestamp and a unique suffix. |
| `agents/tech-article-writer-agent/generated-articles/<article-folder>/article.md` | One generated technical article and its reference links. |
| `agents/playwright-agent/page-resources/<capture-id>/` | Rendered `page.html` and full-page `screenshot.png` from one Chrome capture. |

Existing SQLite model and chat archive databases remain available as historical data. The SQLite query tool continues to use `data/data.db`.

## Run and verify

Install `requirements.txt` in `.venv` using Python 3.13 or newer. The launcher uses that interpreter without activation. The terminal's `remote_model_runner.py` starts local MLX and remote llama.cpp during model selection. The CLI stops its own MLX server on exit. On ASUS, startup uses SSH when the direct LAN API is unavailable. The CLI and standalone agents send model requests to `http://192.168.68.50:6669/v1`. The selected GGUF loads on demand during the verification completion. Startup uses the endpoint stored in the saved selection.

```sh
./chat
.venv/bin/python -m unittest discover -s agents/sqlite-agent -v
.venv/bin/python -m unittest discover -s tests -p test_tech_article_writer.py -v
```

The router and SQLite agent tests use scripted model replies, a temporary query database, and temporary runtime folders. The model lifecycle test in `tests/` requires local model files and a working MLX runtime.
