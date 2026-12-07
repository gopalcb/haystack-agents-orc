# Code map

## Simplified chat CLI

### `chat-interface/chat-cli/chat_cli.py`

- `format_error` formats a failed turn and includes the path to its session log.
- `run_interactive` pins the prompt box and transcript to the bottom of the terminal.
  - `render_transcript` renders the conversation at the current terminal width.
  - `transcript_cursor` anchors the transcript at the latest line or the current scroll position.
  - `animate` refreshes the screen while a turn is running.
  - `reply` calls the shared runtime and displays its result or error.
  - `submit` appends a nonblank prompt and starts its turn.
  - `working_status` renders the spinner above the prompt box.
  - `exit_chat` exits on Ctrl+C or Ctrl+D with an empty prompt.
  - `scroll_transcript` pages through earlier and later turns.
- `run_piped` reads prompts from standard input and prints replies.
- `main` opens the session log and selects the interactive or piped mode.
