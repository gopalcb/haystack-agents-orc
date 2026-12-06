# Coding rules

- Keep agent entry points declarative. Put each profile and its instructions in `agents/<id>/` with settings in `agent.toml`. Build from the profile with `services/haystack_factory.py`. Send only the delegated task to a fresh specialist and keep conversation history in `services/chat_session.py`.
- Keep error agents private and tool-free. Pass only the tool name, error code, and a fixed category. Attempt diagnosis once per specialist run.
- Put shared tool implementations in `tools/`. Register profile tools in the factory's `PROFILE_TOOLS` catalog. Keep `run_query` in `tools/sqlite_tool.py` and terminal UI code in `chat-interface/terminal-ui/`. The root `chat` launcher uses the project's virtual environment directly.
- Keep Chrome capture in `agents/playwright-agent/browser.py`. Save the rendered HTML and full-page screenshot before passing the image to the private screenshot reviewer.
- Use `services/sqlite_paths.py` to resolve SQLite files under the repository's `data/` directory. Keep runtime databases out of Git.
- Use the project-root `logs/` directory for runtime logs, regardless of the working directory. Keep logs out of Git.
- Keep terminal log following in `chat-interface/terminal-ui/stream_logs.py`.
- Keep model setup and the `/models` picker in `chat-interface/terminal-ui/model_config.py`. Verify a completion before saving the active runner and model in `data/models.db` and exporting `model-config.json`. Apply the configured API, model, and supported reasoning settings to the router and specialists. List ASUS models over SSH before starting inference. Route ASUS API traffic through a loopback SSH forward. Stop only CLI-managed local MLX servers on exit.
- Show severity first in compact terminal logs. Use color for severity, Haystack sources, digits, quotes, and separators. Keep timestamps in the raw view and saved logs.
- Show caught turn failures with the exception message and chained traceback in the Activity pane and inline terminal. Format stack frames without local variables.
- Prefer the smallest correct change. Reuse existing code and preserve caller behavior unless the request changes it. Verify through normal entry points. Use temporary databases and scripted model replies for offline agent tests.
- Use explicit loops for filtering and searching. Call existing functions directly. Use nested functions for enclosing state or local callbacks. Comment on decisions a reader would otherwise have to infer.
- Omit standalone `*` separators and trailing commas in function parameter lists.
- Use blank lines between logical steps, before `except`, and before a `return` that follows other work in its block. Keep return-only functions and branches compact.
- Separate setup from the conditional that uses it. Keep `if`/`elif`/`else` clauses together and leave a blank line before the next statement at the same indentation.
- Log lifecycle events, tool activity, and actionable errors. Log caught errors before re-raising them. Keep prompts, SQL text, query results, and secrets out of diagnostic messages.
