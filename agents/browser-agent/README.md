# Browser agent

The browser agent uses a local model to read an accessibility snapshot, choose one browser action, and inspect the updated page. It runs from the terminal with a fresh Chromium session. Use it for tasks on sites you are authorized to operate.

## Setup and run

Install the project requirements and Node.js. Prepare Chromium once from the repository root.

```sh
.venv/bin/python -m pip install -r requirements.txt
npx --yes @playwright/mcp@0.0.86 --version
npx --yes --package @playwright/mcp@0.0.86 playwright install chromium
```

The default model and endpoint are the repository's Qwen 9B MLX configuration. If you already serve the model, use its endpoint and model ID. To run a separate server without taking over the chat server's port, start it in a terminal.

```sh
.venv/bin/python -m mlx_lm.server \
  --model /Users/gb/models/Qwen3.5-9B-4bit --host 127.0.0.1 --port 18080
```

```sh
.venv/bin/python -m agents.browser-agent.agent \
  --base-url http://127.0.0.1:18080/v1 \
  --url https://www.iana.org/domains/reserved 'Report the main heading of the current page.'
```

Use `--model` if your server expects a different ID. The endpoint must be on loopback and return native function calls from `/v1/chat/completions`. Use `--headed` to watch the browser, and `--allow-origin` for each additional trusted origin the task needs.

Clicks, typing, and option selection ask for approval in a terminal. For a known workflow, repeat `--approve 'browser_click=button "Search"'` or supply the corresponding type or select action. This approves a uniquely labeled control wherever it appears within the authorized origins for that run. Include only controls you intend the agent to use. Approval prompts display the page, control, and proposed values. A denied action ends the task. Use approved controls for unattended runs on trusted sites.

## Design and implementation plan

1. Pin Playwright MCP and open one isolated stdio session per task. Project its discovered schemas onto a small tool list for navigation, snapshots, clicks, text entry, and dropdowns. Validate arguments before dispatch. [Playwright MCP release](https://github.com/microsoft/playwright-mcp/releases/tag/v0.0.86) · [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
2. Use the Qwen 9B model's native tool calls with thinking disabled where the endpoint supports it. Keep the goal, latest accessibility view, recent outcomes, and short retained findings in each model request. Use text filtering to recover controls omitted by the snapshot size limit. [Qwen3.5-9B model card](https://huggingface.co/Qwen/Qwen3.5-9B) · [MLX LM server](https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/server.py)
3. Check exact refs, verify the control again immediately before interaction, and take a fresh snapshot afterward. Bound model decisions and repeated calls. Stop when the model reports completion with an observed result or encounters a blocker.
4. Verify argument and approval checks with scripted replies. Exercise navigation, typing, selection, submission, and result extraction against a local test page using real MCP and Qwen. Run the scripted checks with `.venv/bin/python -m unittest discover -s tests -p test_browser_agent.py -v`.

The current scope is one active tab with accessible controls. It uses a fresh profile with each run. The model sees the visible page data and any task details you provide, so use test data for workflows involving secrets. The origin setting scopes ordinary browsing. Playwright documents that it does not isolate network access or prevent redirects, and the agent stops if it observes an out-of-scope page. [Playwright MCP security and configuration](https://github.com/microsoft/playwright-mcp#security)
