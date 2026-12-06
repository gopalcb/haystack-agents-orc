# Coding rules

- Keep `sqlite-agents/agent.py` declarative. Pass components, tools, and connections to `services/haystack_factory.py`. Use functions in `services/chat_session.py` for pipeline execution, history, resets, and token tracking.
- Put agent tools in `tools/` and register them in the agent's tool list. Keep `run_query` in `tools/sqlite_tool.py` and CLI rendering and slash commands in `sqlite-agents/chat_cli.py`.
- Use `services/sqlite_paths.py` to resolve SQLite files under the repository's `data/` directory. Keep runtime databases out of Git.
- Prefer the smallest correct change. Reuse existing code and preserve caller behavior unless the request changes it. Verify through normal entry points. Use temporary databases and scripted model replies for offline agent tests.
- Use explicit loops for filtering and searching. Call existing functions directly. Use nested functions for enclosing state or local callbacks. Comment on decisions a reader would otherwise have to infer.
- Use blank lines between logical steps, before `except`, and before a `return` that follows other work in its block. Keep return-only functions and branches compact.
- Separate setup from the conditional that uses it. Keep `if`/`elif`/`else` clauses together and leave a blank line before the next statement at the same indentation.
- Log caught errors before re-raising them.
