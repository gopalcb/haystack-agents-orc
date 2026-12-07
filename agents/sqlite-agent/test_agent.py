from collections import deque
from contextlib import ExitStack, redirect_stdout
from importlib import import_module
from io import StringIO
import json
from pathlib import Path
from queue import Queue
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from haystack import component
from haystack.dataclasses import ChatMessage, ToolCall
from prompt_toolkit.formatted_text import fragment_list_to_text
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from rich.console import Console

from services.chat_session import create_chat_session
from services import agent_runtime, haystack_factory
from tools import sqlite_tool


sqlite_agent = import_module("agents.sqlite-agent.agent")
terminal_ui = Path(__file__).resolve().parents[2] / "chat-interface" / "terminal-ui"
with patch.object(sys, "path", [str(terminal_ui), *sys.path]):
    chat_cli = import_module("chat_cli")
    model_config = import_module("model_config")
    model_runner = import_module("remote_model_runner")
    stream_logs = import_module("stream_logs")


class SQLiteAgentTest(unittest.TestCase):
    def test_query_error_logs_reason_without_sql_text(self) -> None:
        query = "SELECT value FROM private_missing_table"
        with TemporaryDirectory() as directory:
            with (
                patch.object(sqlite_tool, "DB_PATH", Path(directory) / "test.db"),
                self.assertLogs(sqlite_tool.logger, level="WARNING") as diagnostics,
            ):
                result = sqlite_tool.run_query(query)

        self.assertEqual(json.loads(result)["category"], "missing table")
        log_output = "\n".join(diagnostics.output)
        self.assertIn("SQLite query failed (SQLITE_ERROR)", log_output)
        self.assertNotIn("private_missing_table", log_output)

    def test_query_tool_and_follow_up_keep_one_system_prompt(self) -> None:
        chat, _, get_context_tokens_used = create_chat_session(sqlite_agent.pipeline)
        agent = sqlite_agent.pipeline.get_component("agent")
        generator = self.enterContext(patch.object(agent.chat_generator, "run"))

        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "data" / "test.db"
            self.enterContext(patch.object(sqlite_tool, "DB_PATH", db_path))
            query = ToolCall(tool_name="run_query", arguments={"query": "SELECT 42 AS answer"}, id="query")
            generator.side_effect = [
                {"replies": [ChatMessage.from_assistant(tool_calls=[query], meta={"usage": {"total_tokens": 30}})]},
                {"replies": [ChatMessage.from_assistant("The answer is 42.", meta={"usage": {"total_tokens": 42}})]},
                {"replies": [ChatMessage.from_assistant("Still 42.")]},
            ]

            self.assertEqual(chat("Run the query."), "The answer is 42.")
            self.assertTrue(db_path.is_file())
            self.assertEqual(get_context_tokens_used(), 42)
            self.assertEqual(chat("What was the answer?"), "Still 42.")

        messages = generator.call_args.kwargs["messages"]
        system_messages = [message.text for message in messages if message.is_from("system")]
        self.assertEqual(len(system_messages), 1)
        self.assertIn("CREATE TABLE IF NOT EXISTS local_apps", system_messages[0])
        tool_result = next(message.tool_call_result for message in messages if message.is_from("tool"))
        self.assertEqual(json.loads(tool_result.result), [{"answer": 42}])

    def test_sqlite_diagnoses_once_with_isolated_context(self) -> None:
        chat, _, _ = create_chat_session(sqlite_agent.pipeline)
        agent = sqlite_agent.pipeline.get_component("agent")
        query = "SELECT value FROM private_missing_table"
        calls = [
            ToolCall(tool_name="run_query", arguments={"query": query}, id=call_id)
            for call_id in ("first", "second")
        ]
        with (
            TemporaryDirectory() as directory,
            patch.object(sqlite_tool, "DB_PATH", Path(directory) / "test.db"),
            patch.object(agent.chat_generator, "run") as sqlite_model,
            patch.object(haystack_factory.OpenAIChatGenerator, "run", autospec=True) as diagnosis_model,
            self.assertLogs("haystack", level="WARNING") as diagnostics,
        ):
            component.output_types(replies=list[ChatMessage])(diagnosis_model)
            diagnosis_model.return_value = {"replies": [ChatMessage.from_assistant("Check that the table exists.")]}
            sqlite_model.side_effect = [
                {"replies": [ChatMessage.from_assistant(tool_calls=[calls[0]])]},
                {"replies": [ChatMessage.from_assistant(tool_calls=[calls[1]])]},
                {"replies": [ChatMessage.from_assistant("The table could not be found.")]},
            ]
            self.assertEqual(chat("Inspect the database for my private request."), "The table could not be found.")

        diagnosis_model.assert_called_once()
        request = diagnosis_model.call_args.kwargs
        self.assertFalse(request.get("tools"))
        self.assertEqual(len(request["messages"]), 2)
        self.assertIn("Diagnose the supplied tool failure", request["messages"][0].text)
        self.assertEqual(json.loads(request["messages"][1].text), {
            "tool": "run_query", "code": "SQLITE_ERROR", "category": "missing table"
        })
        self.assertNotIn(query, "\n".join(diagnostics.output))
        results = [message.tool_call_result for message in sqlite_model.call_args.kwargs["messages"] if message.is_from("tool")]
        self.assertEqual(json.loads(results[0].result)["diagnosis"], "Check that the table exists.")
        self.assertNotIn("diagnosis", json.loads(results[1].result))


class RouterAgentTest(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        self.runs = root / ".runtime"
        self.enterContext(patch.object(model_config, "CONFIG_DIR", root / "config"))
        self.enterContext(patch.object(chat_cli, "RUNTIME_DIR", self.runs))
        session_dir = chat_cli.create_session()
        cleanup = self.enterContext(ExitStack())
        self.runtime = agent_runtime.initialize_runtime(session_dir, cleanup)
        self.generator = self.enterContext(patch.object(self.runtime.agent.chat_generator, "run"))
        self.enterContext(patch.object(chat_cli, "initialize_runtime", return_value=self.runtime))
        self.config = next(config for config in model_config.load_models() if config["model"] == self.runtime.model_key)
        model_config.save_model_config(self.config)

    def read_turns(self) -> list[dict]:
        return [json.loads(path.read_text()) for path in sorted(self.runtime.log_path.parent.glob("turns/*.json"))]

    def test_registry_exposes_tools_before_building_specialists(self) -> None:
        with patch.object(haystack_factory, "load_system_context") as load_context:
            tools = haystack_factory.load_registered_agent_tools()

        self.assertCountEqual(
            [tool.name for tool in tools],
            ["reset_conversation", "playwright_agent", "sqlite_agent", "github_agent", "tech_article_writer_agent"]
        )
        load_context.assert_not_called()

    def test_cli_routes_browser_tasks_with_the_original_url(self) -> None:
        url = "https://www.example.com/search?q=pyspark+salting&filter=one%26two"
        prompt = f"Capture {url}, then describe the screenshot"
        delegate = ToolCall(tool_name="playwright_agent", arguments={"messages": [
            {"role": "user", "content": "Capture https://www.example.com/search"}
        ]}, id="browse")
        self.generator.return_value = {"replies": [ChatMessage.from_assistant(tool_calls=[delegate])]}
        browser = import_module("agents.playwright-agent.agent")
        with patch.object(browser, "run_browser", return_value=("Captured result page", True)) as browse:
            self.assertEqual(self.runtime.run(prompt), "Captured result page")

        browse.assert_called_once_with(url)
        self.generator.assert_called_once()

    def test_cli_opens_google_without_a_url(self) -> None:
        prompt = "Open Chrome"
        delegate = ToolCall(tool_name="playwright_agent", arguments={"messages": [
            {"role": "user", "content": prompt}
        ]}, id="browse")
        self.generator.return_value = {"replies": [ChatMessage.from_assistant(tool_calls=[delegate])]}
        browser = import_module("agents.playwright-agent.agent")
        with patch.object(browser, "run_browser", return_value=("Captured Google homepage", True)) as browse:
            self.assertEqual(self.runtime.run(prompt), "Captured Google homepage")

        browse.assert_called_once_with("https://www.google.com/")

    def test_cli_delegates_database_requests_to_the_registered_agent(self) -> None:
        prompt = "Execute SELECT 42 AS answer"
        delegate = ToolCall(
            tool_name="sqlite_agent",
            arguments={"messages": [{"role": "user", "content": prompt}]},
            id="delegate",
        )
        query = ToolCall(tool_name="run_query", arguments={"query": "SELECT 42 AS answer"}, id="query")
        self.generator.side_effect = [
            {"replies": [ChatMessage.from_assistant(tool_calls=[delegate], meta={"usage": {"total_tokens": 30}})]},
            {"replies": [ChatMessage.from_assistant("The answer is 42.", meta={"usage": {"total_tokens": 80}})]},
            {"replies": [ChatMessage.from_assistant("Still 42.")]},
        ]
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            with (
                patch.object(sqlite_tool, "DB_PATH", db_path),
                patch.object(haystack_factory, "load_system_context", wraps=haystack_factory.load_system_context) as context,
                patch("services.haystack_factory.OpenAIChatGenerator.run", autospec=True) as generator,
            ):
                # The specialist's generator is constructed inside this patch.
                component.output_types(replies=list[ChatMessage])(generator)
                generator.side_effect = [
                    {"replies": [ChatMessage.from_assistant(tool_calls=[query], meta={"usage": {"total_tokens": 15}})]},
                    {"replies": [ChatMessage.from_assistant("SQLite returned 42.", meta={
                        "usage": {"prompt_tokens": 18, "completion_tokens": 2}
                    })]},
                ]
                self.assertEqual(self.runtime.run(prompt), "The answer is 42.")
                self.assertTrue(db_path.is_file())
                self.assertEqual(self.runtime.run("What was the answer?"), "Still 42.")

        self.assertEqual(generator.call_count, 2)
        context.assert_called_once_with(["sqlite-ops-instructions.md"], "sqlite-agent")
        self.assertEqual([tool.name for tool in generator.call_args.kwargs["tools"]], ["run_query", "reset_conversation"])
        specialist_messages = generator.call_args.kwargs["messages"]
        self.assertIn("CREATE TABLE IF NOT EXISTS local_apps", specialist_messages[0].text)
        self.assertEqual(specialist_messages[1].text, prompt)
        self.assertEqual(json.loads(specialist_messages[-1].tool_call_result.result), [{"answer": 42}])
        router_messages = self.generator.call_args.kwargs["messages"]
        self.assertIn("entry point for the local agents chat", router_messages[0].text)
        self.assertEqual(router_messages[-3].tool_call_result.result, "SQLite returned 42.")
        self.assertEqual(router_messages[-2].text, "The answer is 42.")
        first, second = self.read_turns()
        self.assertEqual((first["user_message"], first["assistant_reply"]), (prompt, "The answer is 42."))
        self.assertEqual(second["assistant_reply"], "Still 42.")
        messages = [ChatMessage.from_dict(message) for message in first["agent_output"]["messages"]]
        self.assertIn("SQLite returned 42.", [entry.tool_call_result.result for entry in messages if entry.is_from("tool")])
        raw_log = self.runtime.log_path.read_text()
        self.assertIn("haystack.agent.step.llm.input", raw_log)
        self.assertIn("haystack.agent.step.llm.output", raw_log)
        self.assertIn("SELECT 42 AS answer", raw_log)
        self.assertIn("completion_tokens", raw_log)

    def test_cli_reset_tool_clears_history_and_ends_the_turn(self) -> None:
        reset = ToolCall(tool_name="reset_conversation", arguments={}, id="reset")
        self.generator.side_effect = [
            {"replies": [ChatMessage.from_assistant("Earlier reply")]},
            {"replies": [ChatMessage.from_assistant(tool_calls=[reset])]},
            {"replies": [ChatMessage.from_assistant("Fresh reply")]},
        ]

        output = StringIO()
        commands = StringIO("Earlier message\nClear the chat history.\nFresh message\nquit\n")
        with (
            patch("sys.stdin", commands),
            patch.object(chat_cli, "console", Console(file=output, color_system=None)),
            redirect_stdout(output),
        ):
            chat_cli.main()

        self.assertIn("Earlier reply", output.getvalue())
        self.assertIn("Conversation reset.", output.getvalue())
        self.assertIn("Fresh reply", output.getvalue())
        self.assertIn("Goodbye!", output.getvalue())
        self.assertEqual(self.generator.call_count, 3)

        messages = self.generator.call_args.kwargs["messages"]
        self.assertEqual(len(messages), 2)
        self.assertTrue(messages[0].is_from("system"))
        self.assertEqual(messages[1].text, "Fresh message")

        earlier, reset_turn, fresh = self.read_turns()
        self.assertEqual(reset_turn["agent_output"]["exit_reason"], "reset_conversation")
        self.assertEqual(earlier["assistant_reply"], "Earlier reply")
        self.assertEqual(fresh["assistant_reply"], "Fresh reply")

    def test_failed_turn_is_saved(self) -> None:
        self.generator.side_effect = RuntimeError("Synthetic model failure")
        with self.assertRaisesRegex(RuntimeError, "Synthetic model failure"):
            self.runtime.run("This turn will fail.")
        turn, = self.read_turns()
        self.assertEqual(turn["user_message"], "This turn will fail.")
        self.assertEqual(turn["error_type"], "RuntimeError")
        self.assertIn("RuntimeError: Synthetic model failure", self.runtime.log_path.read_text())

    def test_separate_terminal_runs_create_separate_folders(self) -> None:
        with ExitStack() as cleanup:
            second = agent_runtime.initialize_runtime(chat_cli.create_session(), cleanup)
            self.assertNotEqual(second.log_path.parent, self.runtime.log_path.parent)

        self.assertEqual(len(list(self.runs.iterdir())), 2)
        self.assertIn("Terminal chat closed", second.log_path.read_text())

    def test_slash_commands_are_local_and_clear_model_history(self) -> None:
        self.generator.side_effect = [
            {"replies": [ChatMessage.from_assistant("Earlier reply", meta={"usage": {"total_tokens": 129}})]},
            {"replies": [ChatMessage.from_assistant("Fresh reply")]},
        ]
        commands = StringIO("/models\nEarlier message\n /CoNtExT \n/clear\n/context\nFresh message\nexit\n")
        (self.runs / "config.json").write_text('{"username": "Test User"}', encoding="utf-8")
        output = StringIO()

        with (
            patch("sys.stdin", commands),
            patch("services.haystack_factory.get_model_context_window", return_value=262144),
            patch.object(chat_cli, "console", Console(file=output, color_system=None)),
            redirect_stdout(output),
        ):
            chat_cli.main()

        text = output.getvalue()
        self.assertIn(f"{self.config['name']} · {self.runtime.model_key}", text)
        self.assertIn("Qwen3.5-9B-4bit", text)
        self.assertIn("Model limit: 262,144 tokens", text)
        self.assertIn("Last model request: 129 tokens", text)
        self.assertIn("Last model request: unavailable", text)
        self.assertIn("Test User", text)
        self.assertIn("Conversation cleared.", text)
        self.assertEqual(self.generator.call_count, 2)
        self.assertEqual([message.text for message in self.generator.call_args.kwargs["messages"][1:]], ["Fresh message"])

    def test_model_failure_keeps_the_cli_ready_for_a_new_request(self) -> None:
        self.generator.side_effect = [OSError("Port is unavailable"), {"replies": [ChatMessage.from_assistant("Ready")]}]

        with self.assertRaisesRegex(OSError, "Port is unavailable"):
            self.runtime.run("First request")
        logs = self.runtime.log_path.read_text()
        self.assertIn("Chat turn failed", logs)
        self.assertIn("Traceback (most recent call last):", logs)
        self.assertEqual(self.runtime.run("Second request"), "Ready")
        self.assertEqual(self.generator.call_count, 2)

    def test_runtime_applies_reasoning_to_the_router(self) -> None:
        router = self.runtime.agent.chat_generator
        model = "Qwen3.5-9B-4bit"
        config = next(config for config in model_config.load_models() if config["model"] == model)
        config["reasoning"] = "On"

        self.runtime.apply_model_config(config)

        self.assertEqual(router.model, config["api_model"])
        self.assertTrue(router.generation_kwargs["extra_body"]["chat_template_kwargs"]["enable_thinking"])

    def test_inline_cli_continues_after_a_failed_turn(self) -> None:
        self.generator.side_effect = [OSError("Port is unavailable"), {"replies": [ChatMessage.from_assistant("Ready")]}]
        output = StringIO()
        with (
            patch("sys.stdin", StringIO("First request\nSecond request\nquit\n")),
            patch.object(chat_cli, "console", Console(file=output, color_system=None)),
            redirect_stdout(output),
        ):
            chat_cli.main()

        self.assertIn("OSError: Port is unavailable", output.getvalue())
        self.assertIn("Ready", output.getvalue())


class LocalModelStartupTest(unittest.TestCase):
    def test_picker_requests_activation_on_select(self) -> None:
        picker = model_config.ModelPicker()
        keys = KeyBindings()
        selections = []
        picker.open()
        picker.bind(keys, lambda panel: None, selections.append)
        choose = keys.get_bindings_for_keys((Keys.ControlM,))[0].handler

        choose(None)

        self.assertEqual(selections, [picker.models[0]])
        self.assertEqual(selections[0].model, "Phi-4-mini-instruct-4bit")
        self.assertIsNone(picker.config)

    def test_activation_switches_managed_process_and_probes_selected_model(self) -> None:
        model = "Phi-4-mini-instruct-4bit"
        path = str(model_runner.MODELS_DIR / model)
        with (
            patch.object(model_runner, "_process") as managed,
            patch.object(model_runner, "_model", model_runner.MODELS_DIR / "old-model"),
            patch.object(model_runner, "run_model") as launch,
            patch.object(model_runner.http.client, "HTTPConnection") as connection,
        ):
            managed.poll.return_value = None
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({"model": path, "choices": [{}]}).encode()
            model_runner.activate_model(model)
            launch.assert_called_once_with(model, terminate_existing=True, output=None)
            request = connection.return_value.request.call_args.args
            self.assertEqual(request[:2], ("POST", "/v1/chat/completions"))
            self.assertEqual(json.loads(request[2])["model"], path)

            response.status = 404
            with self.assertRaisesRegex(RuntimeError, "could not load Phi"):
                model_runner.activate_model(model)

    def test_reuse_healthy_server_or_start_the_missing_one(self) -> None:
        with (
            patch.object(model_runner, "_server_is_healthy", side_effect=[True, False]),
            patch.object(model_runner, "run_model") as run_model,
        ):
            model_runner.ensure_model_server(sqlite_agent.MODEL_KEY)
            run_model.assert_not_called()

            model_runner.ensure_model_server(sqlite_agent.MODEL_KEY)
            run_model.assert_called_once_with(sqlite_agent.MODEL_KEY, output=None)


class TerminalLogStreamTest(unittest.TestCase):
    def test_log_pane_preserves_the_saved_line(self) -> None:
        record = "2026-12-05 22:56:36,633 WARNING Rows 1234"
        panel, _ = stream_logs.create_log_panel(Path("chat.log"), deque([record]), lambda: 80)
        content = panel.children[-1].content.create_content(width=79, height=2)

        self.assertEqual(fragment_list_to_text(content.get_line(0)), record)

    def test_log_pane_scrolls_by_wrapped_rows(self) -> None:
        lines = deque(["old record", "latest"])
        panel, _ = stream_logs.create_log_panel(Path("chat.log"), lines, lambda: 7)
        content = panel.children[-1].content.create_content(width=6, height=2)

        self.assertEqual(content.line_count, 3)
        self.assertEqual(fragment_list_to_text(content.get_line(1)), "cord")
        self.assertEqual(fragment_list_to_text(content.get_line(2)), "latest")
        self.assertEqual(content.cursor_position.y, 2)

    def test_log_pane_reads_existing_and_appended_log_lines(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "chat.log"
            path.write_text("Existing record\n", encoding="utf-8")
            updates = Queue()
            with stream_logs.follow_log_panel(path, updates.put):
                self.assertEqual(updates.get(timeout=2), ["Existing record"])
                with path.open("a", encoding="utf-8") as output:
                    output.write("New model output\n")

                self.assertEqual(updates.get(timeout=2), ["New model output"])
