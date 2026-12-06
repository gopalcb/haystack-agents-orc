from collections import deque
from contextlib import closing, redirect_stderr, redirect_stdout
from importlib import import_module
from io import StringIO
import json
from pathlib import Path
from queue import Queue
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from haystack import component, tracing
from haystack.dataclasses import ChatMessage, ToolCall
from prompt_toolkit.formatted_text import fragment_list_to_text
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from rich.console import Console
from rich.panel import Panel

from services.chat_activity import ActivityEvent, ActivityTracer, ModelUsage, observe_activity
from services.chat_session import create_chat_session
from services import haystack_factory, local_model_runner, model_settings, sqlite_database
from tools import sqlite_tool


sqlite_agent = import_module("agents.sqlite-agent.agent")
terminal_ui = Path(__file__).resolve().parents[2] / "chat-interface" / "terminal-ui"
with patch.object(sys, "path", [str(terminal_ui), *sys.path]):
    chat_cli = import_module("chat_cli")
    terminal_logs = import_module("stream_logs")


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
        archive_directory = self.enterContext(TemporaryDirectory())
        self.archive_path = Path(archive_directory) / "multi_agent_system.db"
        self.enterContext(patch.object(model_settings, "CONFIG_PATH", Path(archive_directory) / "model-config.json"))
        self.enterContext(patch.object(sqlite_database, "DB_PATH", self.archive_path))
        _, reset, _ = chat_cli.get_session()
        reset()
        self.addCleanup(reset)
        self.router_agent = chat_cli.get_router_agent()
        router = self.router_agent.pipeline.get_component("agent")
        self.generator = self.enterContext(patch.object(router.chat_generator, "run"))
        self.ensure_model_server = self.enterContext(patch.object(local_model_runner, "ensure_model_server"))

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
            self.assertEqual(chat_cli.chat(prompt), "Captured result page")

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
            self.assertEqual(chat_cli.chat(prompt), "Captured Google homepage")

        browse.assert_called_once_with("https://www.google.com/")

    def test_cli_delegates_database_requests_to_the_registered_agent(self) -> None:
        prompt = "Execute SELECT 42 AS answer"
        activity: list[ActivityEvent] = []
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
                patch.object(tracing.tracer, "actual_tracer", ActivityTracer()),
                observe_activity(activity.append),
                self.assertLogs("haystack", level="INFO") as turn_logs,
            ):
                # The specialist's generator is constructed inside this patch.
                component.output_types(replies=list[ChatMessage])(generator)
                generator.side_effect = [
                    {"replies": [ChatMessage.from_assistant(tool_calls=[query], meta={"usage": {"total_tokens": 15}})]},
                    {"replies": [ChatMessage.from_assistant("SQLite returned 42.", meta={
                        "usage": {"prompt_tokens": 18, "completion_tokens": 2}
                    })]},
                ]
                self.assertEqual(chat_cli.chat(prompt), "The answer is 42.")
                self.assertTrue(db_path.is_file())
                self.assertEqual(chat_cli.chat("What was the answer?"), "Still 42.")

        self.assertEqual(generator.call_count, 2)
        context.assert_called_once_with(["sqlite-ops-instructions.md"], "sqlite-agent")
        self.assertEqual([tool.name for tool in generator.call_args.kwargs["tools"]], ["run_query", "reset_conversation"])
        log_output = "\n".join(turn_logs.output)
        self.assertIn("Agent requested tool sqlite_agent", log_output)
        self.assertIn("Agent requested tool run_query", log_output)
        self.assertIn("SQLite query returned 1 row(s)", log_output)
        self.assertNotIn(prompt, log_output)
        specialist_messages = generator.call_args.kwargs["messages"]
        self.assertIn("CREATE TABLE IF NOT EXISTS local_apps", specialist_messages[0].text)
        self.assertEqual(specialist_messages[1].text, prompt)
        self.assertEqual(json.loads(specialist_messages[-1].tool_call_result.result), [{"answer": 42}])
        router_messages = self.generator.call_args.kwargs["messages"]
        self.assertIn("entry point for the local agents chat", router_messages[0].text)
        self.assertEqual(router_messages[-3].tool_call_result.result, "SQLite returned 42.")
        self.assertEqual(router_messages[-2].text, "The answer is 42.")
        self.assertEqual([event.name for event in activity if event.kind == "model"], [
            "router", "sqlite_agent", "sqlite_agent", "router", "router"
        ])
        self.assertEqual(
            [(event.name, event.usage.total) for event in activity if event.kind == "model_done"],
            [("router", 30), ("sqlite_agent", 15), ("sqlite_agent", 20), ("router", 80), ("router", None)]
        )
        specialist_prompt = next(event for event in activity if event.kind == "model" and event.name == "sqlite_agent")
        self.assertEqual(specialist_prompt.messages[-1].text, prompt)
        sqlite_events = [event for event in activity if event.name == "run_query"]
        self.assertEqual([event.kind for event in sqlite_events], ["tool_start", "tool_done"])
        self.assertIs(sqlite_events[0].key, sqlite_events[1].key)
        self.assertEqual(sqlite_events[1].detail, "1 row")
        self.assertGreater(sqlite_events[1].elapsed, 0)

        with closing(sqlite3.connect(self.archive_path)) as archive:
            self.assertEqual(archive.execute(
                "SELECT user_message, assistant_reply, context_tokens FROM chat_turns ORDER BY id"
            ).fetchall(), [(prompt, "The answer is 42.", 80), ("What was the answer?", "Still 42.", None)])
            calls = archive.execute(
                "SELECT sequence, parent_sequence, tool_name, status, outcome FROM chat_tool_calls ORDER BY sequence"
            ).fetchall()
            self.assertEqual(calls[0][1:], (None, "sqlite_agent", "completed", ""))
            self.assertEqual(calls[1][1:], (calls[0][0], "run_query", "completed", "1 row"))
            self.assertEqual(archive.execute(
                "SELECT agent_name, total_tokens FROM chat_model_calls WHERE turn_id = 1 ORDER BY sequence"
            ).fetchall(), [("router", 30), ("sqlite_agent", 15), ("sqlite_agent", 20), ("router", 80)])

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

        with closing(sqlite3.connect(self.archive_path)) as archive:
            sessions = archive.execute("SELECT session_id, exit_reason FROM chat_turns ORDER BY id").fetchall()

        self.assertEqual(sessions[0][0], sessions[1][0])
        self.assertEqual(sessions[1][1], "reset_conversation")
        self.assertNotEqual(sessions[2][0], sessions[1][0])

    def test_failed_pipeline_turn_is_archived(self) -> None:
        self.generator.side_effect = RuntimeError("Synthetic model failure")
        with self.assertLogs(chat_cli.logger, level="ERROR"):
            result = chat_cli.chat_response("This turn will fail.")

        self.assertIn("Synthetic model failure", result.plain)
        with closing(sqlite3.connect(self.archive_path)) as archive:
            row = archive.execute("SELECT user_message, assistant_reply, error_type FROM chat_turns").fetchone()

        self.assertEqual(row, ("This turn will fail.", None, "PipelineRuntimeError"))

    def test_slash_commands_are_local_and_clear_model_history(self) -> None:
        self.generator.side_effect = [
            {"replies": [ChatMessage.from_assistant("Earlier reply", meta={"usage": {"total_tokens": 129}})]},
            {"replies": [ChatMessage.from_assistant("Fresh reply")]},
        ]
        commands = StringIO("/models\nEarlier message\n/context\n/logs\n/clear\n/context\nFresh message\nquit\n")
        output = StringIO()

        with (
            patch("sys.stdin", commands),
            patch("services.haystack_factory.get_model_context_window", return_value=262144),
            patch.object(chat_cli, "console", Console(file=output, color_system=None)),
            redirect_stdout(output),
        ):
            chat_cli.main()

        text = output.getvalue()
        self.assertIn(f"{self.router_agent.MODEL_KEY} (active)", text)
        self.assertIn("Qwen3.5-9B-4bit", text)
        self.assertIn("Model limit: 262,144 tokens", text)
        self.assertIn("Last model request: 129 tokens", text)
        self.assertIn("Last model request: unavailable", text)
        self.assertIn("Router chat started", text)
        self.assertIn("Conversation cleared.", text)
        self.assertEqual(self.generator.call_count, 2)
        self.assertEqual(self.ensure_model_server.call_count, 2)
        self.assertEqual([message.text for message in self.generator.call_args.kwargs["messages"][1:]], ["Fresh message"])

    def test_model_failure_keeps_the_cli_ready_for_a_new_request(self) -> None:
        self.generator.side_effect = [OSError("Port is unavailable"), {"replies": [ChatMessage.from_assistant("Ready")]}]

        with self.assertLogs(chat_cli.logger, level="ERROR") as logs:
            failure = chat_cli.chat_response("First request")

        self.assertIn("Port is unavailable", failure.plain)
        self.assertIn("See /logs", failure.plain)
        self.assertIn("Chat turn failed", logs.output[0])
        self.assertIn("Traceback (most recent call last):", logs.output[0])

        self.assertIsInstance(chat_cli.chat_response("Second request"), Panel)
        self.assertEqual(self.ensure_model_server.call_count, 2)
        self.assertEqual(self.generator.call_count, 2)

    def test_selected_model_and_reasoning_apply_to_router_and_specialists(self) -> None:
        router = self.router_agent.pipeline.get_component("agent").chat_generator
        selection = ("Qwen3.5-9B-4bit", "On")
        self.generator.return_value = {"replies": [ChatMessage.from_assistant("Ready")]}

        def reply(**kwargs):
            specialist = haystack_factory.build_chat_generator("Qwen3.5-4B-MLX-4bit")
            self.assertEqual(specialist.model, router.model)
            self.assertEqual(specialist.generation_kwargs, router.generation_kwargs)

            return self.generator.return_value

        self.generator.side_effect = reply
        with (
            patch.object(chat_cli.model_picker, "selection", selection),
            patch.object(router, "model", router.model),
            patch.object(router, "generation_kwargs", router.generation_kwargs)
        ):
            self.assertEqual(chat_cli.chat("Hello"), "Ready")
            self.assertTrue(router.model.endswith(selection[0]))
            self.assertTrue(router.generation_kwargs["extra_body"]["chat_template_kwargs"]["enable_thinking"])

        self.ensure_model_server.assert_not_called()
        self.assertIsNone(haystack_factory.active_model.get())

    def test_inline_cli_shows_error_traceback_without_enabling_logs(self) -> None:
        self.generator.side_effect = [OSError("Port is unavailable"), {"replies": [ChatMessage.from_assistant("Ready")]}]
        output = StringIO()
        errors = StringIO()
        with (
            patch("sys.stdin", StringIO("First request\nSecond request\nquit\n")),
            patch.object(chat_cli, "console", Console(file=output, color_system=None)),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            chat_cli.main()

        self.assertIn("Traceback (most recent call last):", errors.getvalue())
        self.assertIn("OSError: Port is unavailable", errors.getvalue())
        self.assertIn("Ready", output.getvalue())


class LocalModelStartupTest(unittest.TestCase):
    def test_picker_requests_activation_after_reasoning_confirmation(self) -> None:
        picker = chat_cli.ModelPicker()
        keys = KeyBindings()
        selections = []
        picker.open("Phi-4-mini-instruct-4bit")
        picker.bind(keys, lambda panel: None, selections.append)
        choose = keys.get_bindings_for_keys((Keys.ControlM,))[0].handler

        choose(None)
        self.assertEqual(selections, [])
        choose(None)

        self.assertEqual(selections, [("Phi-4-mini-instruct-4bit", picker.levels[0])])
        self.assertIsNone(picker.selection)

    def test_activation_switches_managed_process_and_probes_selected_model(self) -> None:
        model = "Phi-4-mini-instruct-4bit"
        path = str(local_model_runner.MODELS_DIR / model)
        with (
            patch.object(local_model_runner, "_process") as managed,
            patch.object(local_model_runner, "_model", local_model_runner.MODELS_DIR / "old-model"),
            patch.object(local_model_runner, "run_model") as launch,
            patch.object(local_model_runner.http.client, "HTTPConnection") as connection,
        ):
            managed.poll.return_value = None
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({"model": path, "choices": [{}]}).encode()
            local_model_runner.activate_model(model)
            launch.assert_called_once_with(model, terminate_existing=True, output=None)
            request = connection.return_value.request.call_args.args
            self.assertEqual(request[:2], ("POST", "/v1/chat/completions"))
            self.assertEqual(json.loads(request[2])["model"], path)

            response.status = 404
            with self.assertRaisesRegex(RuntimeError, "could not load Phi"):
                local_model_runner.activate_model(model)

    def test_reuse_healthy_server_or_start_the_missing_one(self) -> None:
        with (
            patch.object(local_model_runner, "_server_is_healthy", side_effect=[True, False]),
            patch.object(local_model_runner, "run_model") as run_model,
        ):
            local_model_runner.ensure_model_server(sqlite_agent.MODEL_KEY)
            run_model.assert_not_called()

            local_model_runner.ensure_model_server(sqlite_agent.MODEL_KEY)
            run_model.assert_called_once_with(sqlite_agent.MODEL_KEY, output=None)


class TerminalLogStreamTest(unittest.TestCase):
    def test_turn_summary_totals_model_calls_and_tracks_router_context(self) -> None:
        timeline = terminal_logs.ActivityTimeline()
        timeline.start()
        timeline.record(ActivityEvent("model_done", name="router", usage=ModelUsage(25, 5, 30)))
        timeline.record(ActivityEvent("model_done", name="sqlite_agent", usage=ModelUsage(900, 100, 1000)))
        timeline.record(ActivityEvent("model_done", name="router", usage=ModelUsage(70, 10, 80)))
        timeline.finish(1.5, failed=False, context_limit=1000)

        self.assertIn("3 model calls", timeline.records()[-4].plain)
        self.assertIn("1,110 total · 995 in / 115 out", timeline.records()[-3].plain)
        self.assertIn("80 / 1,000 (8.00%)", timeline.records()[-2].plain)

        timeline.start()
        timeline.record(ActivityEvent("model_done", name="router", usage=ModelUsage(total=10)))
        timeline.record(ActivityEvent("model_done", name="router"))
        timeline.finish(0.5, failed=True, context_limit=1000)

        self.assertIn("10 total (partial)", timeline.records()[-3].plain)
        self.assertIn("Router context · unavailable", timeline.records()[-2].plain)

        timeline.start()
        timeline.record(ActivityEvent("model_done", name="router", usage=ModelUsage(total=20)))
        timeline.record(ActivityEvent("tool_done", name="reset_conversation"))
        timeline.finish(0.5, failed=False, context_limit=1000)

        self.assertIn("20 total", timeline.records()[-3].plain)
        self.assertIn("Router context · cleared", timeline.records()[-2].plain)

    def test_activity_keeps_chained_tracebacks_across_log_batches(self) -> None:
        timeline = terminal_logs.ActivityTimeline()
        timeline.start()
        timeline.record(ActivityEvent("model_done"))
        timeline.read_logs([
            "2026-12-05 22:56:33 | ERROR | haystack.writer:10 | Article workflow failed",
            "Traceback (most recent call last):",
            '  File "writer.py", line 10, in run',
        ])
        original_trace = timeline.records()[-1]
        timeline.read_logs([
            "ValueError: No readable technical references",
            "",
            "The above exception was the direct cause of the following exception:",
            "",
            "Traceback (most recent call last):",
            '  File "pipeline.py", line 20, in run',
            "PipelineRuntimeError: Failed in research",
            '127.0.0.1 - - [05/Dec/2026 22:56:33] "POST /v1/chat/completions HTTP/1.1" 200 -',
        ])

        trace = timeline.records()[-1]
        self.assertIsNot(original_trace, trace)
        self.assertIn('File "writer.py", line 10', trace.plain)
        self.assertIn("ValueError: No readable technical references", trace.plain)
        self.assertIn("PipelineRuntimeError: Failed in research", trace.plain)
        self.assertNotIn("POST", trace.plain)
        self.assertEqual(timeline.errors, 1)

    def test_activity_updates_progress_and_preserves_prompt_roles(self) -> None:
        timeline = terminal_logs.ActivityTimeline()
        timeline.start()
        timeline.record(ActivityEvent(
            "model", name="sqlite_agent", messages=(
                ChatMessage.from_system("System instructions"),
                ChatMessage.from_user("[bold]List saved apps[/bold]"),
            )
        ))
        timeline.read_logs([
            "2026-12-05 22:56:33,651 - INFO - Prompt processing progress: 55/57",
            "2026-12-05 22:56:33,652 - INFO - Prompt processing progress: 56/57",
            "2026-12-05 22:56:33,653 - INFO - Prompt Cache: 10 sequences, 0.75 GB",
            '127.0.0.1 - - [05/Dec/2026 22:56:33] "POST /v1/chat/completions HTTP/1.1" 200 -',
        ])
        rows = "\n".join(row.plain for row in timeline.records())
        self.assertIn("SQLite agent · Processing delegated task", rows)
        self.assertIn("“[bold]List saved apps[/bold]”", rows)
        self.assertIn("Preparing prompt 56/57", rows)
        self.assertNotIn("55/57", rows)
        self.assertNotIn("Prompt Cache", rows)
        self.assertNotIn("200", rows)
        self.assertEqual([row.plain for row in timeline.prompt_records()][1:], [
            "System", "System instructions", "User", "[bold]List saved apps[/bold]"
        ])

        timeline.read_logs([
            "2026-12-05 22:56:33,654 - INFO - Prompt processing progress: 57/57",
            "2026-12-05 22:56:33 | WARNING  | haystack.sqlite:12 | Retrying SQLite",
            '127.0.0.1 - - [05/Dec/2026 22:56:33] "POST /v1/chat/completions HTTP/1.1" 503 -',
        ])
        self.assertIsNone(timeline.progress)
        self.assertTrue(timeline.active)
        timeline.finish(1.5, failed=True)
        rows = "\n".join(row.plain if hasattr(row, "plain") else row for row in timeline.records())
        self.assertIn("WARNING Retrying SQLite", rows)
        self.assertIn("ERROR MLX HTTP 503", rows)
        self.assertIn("Turn failed · 1.5 s", rows)
        self.assertIn("1 warning · 1 error", rows)
        self.assertEqual(timeline.records()[-1], terminal_logs.TURN_END_MESSAGE)

    def test_log_pane_separates_completed_turns(self) -> None:
        end_record = f"2026-12-05 22:56:36 | INFO | haystack.chat_cli:1 | {terminal_logs.TURN_END_MESSAGE}"
        lines = deque(["Turn output", end_record, "Next turn"])
        panel, _ = chat_cli.create_log_panel(Path("chat.log"), lines, lambda: 12)
        content = panel.children[-1].content.create_content(width=11, height=3)

        self.assertEqual(fragment_list_to_text(content.get_line(0)), "Turn output")
        self.assertEqual(fragment_list_to_text(content.get_line(1)), "─" * 11)
        self.assertEqual(fragment_list_to_text(content.get_line(2)), "Next turn")

    def test_log_display_hides_timestamps_and_colors_roles(self) -> None:
        haystack = terminal_logs.format_log_line("2026-12-05 22:56:36 | INFO | haystack.agent:15 | Got 42 rows")
        mlx = terminal_logs.format_log_line("2026-12-05 22:56:36,633 - ERROR - Failed with code 7")
        self.assertEqual(haystack.plain, "INFO haystack.agent:15 | Got 42 rows")
        self.assertEqual(mlx.plain, "ERROR Failed with code 7")

        haystack_spans = [(haystack.plain[span.start:span.end], span.style) for span in haystack.spans]
        mlx_spans = [(mlx.plain[span.start:span.end], span.style) for span in mlx.spans]
        self.assertIn(("INFO", "bold green"), haystack_spans)
        self.assertIn(("haystack.agent", "magenta"), haystack_spans)
        self.assertIn(("42", "cyan"), haystack_spans)
        self.assertIn(("ERROR", "bold red"), mlx_spans)
        self.assertIn(("7", "cyan"), mlx_spans)

    def test_log_pane_preserves_color_after_wrapping(self) -> None:
        lines = deque(["2026-12-05 22:56:36,633 - WARNING - Rows 1234"])
        panel, _ = chat_cli.create_log_panel(Path("chat.log"), lines, lambda: 9)
        content = panel.children[-1].content.create_content(width=8, height=2)

        self.assertEqual(fragment_list_to_text(content.get_line(0)), "WARNING ")
        self.assertIn("ansiyellow", content.get_line(0)[0][0])
        self.assertEqual(fragment_list_to_text(content.get_line(2)), "4")
        self.assertIn("ansicyan", content.get_line(2)[-1][0])
        self.assertEqual(content.cursor_position.y, 2)

    def test_log_pane_scrolls_by_wrapped_rows(self) -> None:
        lines = deque(["old record", "latest"])
        panel, _ = chat_cli.create_log_panel(Path("chat.log"), lines, lambda: 7)
        content = panel.children[-1].content.create_content(width=6, height=2)

        self.assertEqual(content.line_count, 3)
        self.assertEqual(fragment_list_to_text(content.get_line(1)), "cord")
        self.assertEqual(fragment_list_to_text(content.get_line(2)), "latest")
        self.assertEqual(content.cursor_position.y, 2)

    def test_log_display_colors_quotes_and_punctuation(self) -> None:
        text = terminal_logs.format_log_line('INFO | Can\'t read "name.csv" - missing \'backup\' | retry.')
        parts = [(text.plain[span.start:span.end], span.style) for span in text.spans]

        self.assertIn(('"name.csv"', "bright_green"), parts)
        self.assertIn(("'backup'", "bright_green"), parts)
        self.assertIn(("-", "yellow"), parts)
        self.assertIn((".", "bright_black"), parts)
        self.assertIn(("|", "bright_blue"), parts)

    def test_stream_reads_existing_and_appended_log_lines(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "chat.log"
            path.write_text("Existing record\n", encoding="utf-8")
            messages = Queue()
            stop = chat_cli.start_log_stream(path, messages.put)
            self.assertIsNotNone(stop)

            try:
                self.assertEqual(messages.get(timeout=2), ["Existing record"])
                with path.open("a", encoding="utf-8") as output:
                    output.write("New model output\n")

                self.assertEqual(messages.get(timeout=2), ["New model output"])

            finally:
                stop()
