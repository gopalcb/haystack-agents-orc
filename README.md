# SQLite agent CLI

Run `python sqlite-agents/chat_cli.py` from the repository root after installing `requirements.txt`. The first chat starts the configured MLX model if port 8080 has no healthy MLX server. The CLI reuses a healthy server and stops a server it started when you quit. If startup fails, `/logs` shows the log file containing the server output.

| Command | Action |
| --- | --- |
| `/models` | List the configured models and mark the active one. |
| `/context` | Show the model's context limit from `config.json` and the prompt-plus-completion token count from the last model request. |
| `/clear` | Clear the conversation and the visible transcript in terminal mode. |
| `/logs` | Show the latest 20 log entries and the path to the full log file. |

The full-screen view follows new replies. Use PgUp and PgDn to read earlier messages. To follow logs live, run `tail -f` with the file path shown by `/logs` in a second terminal.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the pipeline, tools, and database layout.
