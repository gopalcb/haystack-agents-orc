# Playwright agent

Install the project requirements and Google Chrome. The agent opens Chrome, loads one URL, and saves the rendered HTML and a full-page PNG. Each run gets its own folder under `agents/playwright-agent/page-resources/`. Chrome closes after capture.

Screenshot review uses the existing local endpoint at `http://127.0.0.1:8080/v1`. Run a vision-capable OpenAI-compatible server there, such as MLX-VLM serving a Qwen3.5 vision model. The standalone reviewer uses the project's default `Qwen3.5-4B-MLX-4bit` model. In chat, select a vision-capable model with `/models`. [MLX-VLM server setup](https://github.com/Blaizzy/mlx-vlm#server)

In `./chat`, ask **Capture https://example.com/ and describe the screenshot.** The reply includes the saved paths and the reviewer’s description. If review fails, the files are still available.

For standalone capture, run the command below. Add `--headless` to capture without showing the Chrome window.

```sh
.venv/bin/python -m agents.playwright-agent.agent --url https://example.com/
```
