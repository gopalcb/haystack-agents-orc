from collections import deque
from contextlib import redirect_stdout
from importlib import import_module
from io import StringIO
import json
from pathlib import Path
from queue import Queue
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from haystack import tracing
from haystack.dataclasses import ChatMessage, ToolCall
from prompt_toolkit.formatted_text import fragment_list_to_text
from rich.console import Console
from rich.panel import Panel

from services.chat_activity import ActivityEvent, ActivityTracer, observe_activity
from services.chat_session import create_chat_session
from services import local_model_runner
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

        self.assertTrue(result.startswith("Error:"))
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


class RouterAgentTest(unittest.TestCase):
    def setUp(self) -> None:
        _, reset, _ = chat_cli.get_session()
        reset()
        self.addCleanup(reset)
        self.router_agent = chat_cli.get_router_agent()
        router = self.router_agent.pipeline.get_component("agent")
        self.generator = self.enterContext(patch.object(router.chat_generator, "run"))
        self.ensure_model_server = self.enterContext(patch.object(local_model_runner, "ensure_model_server"))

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
            {"replies": [ChatMessage.from_assistant(tool_calls=[delegate])]},
            {"replies": [ChatMessage.from_assistant("The answer is 42.")]},
            {"replies": [ChatMessage.from_assistant("Still 42.")]},
        ]
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            with (
                patch.object(sqlite_tool, "DB_PATH", db_path),
                patch("services.haystack_factory.OpenAIChatGenerator.run") as generator,
                patch.object(tracing.tracer, "actual_tracer", ActivityTracer()),
                observe_activity(activity.append),
                self.assertLogs("haystack", level="INFO") as turn_logs,
            ):
                generator.side_effect = [
                    {"replies": [ChatMessage.from_assistant(tool_calls=[query])]},
                    {"replies": [ChatMessage.from_assistant("SQLite returned 42.")]},
                ]
                self.assertEqual(chat_cli.chat(prompt), "The answer is 42.")
                self.assertTrue(db_path.is_file())
                self.assertEqual(chat_cli.chat("What was the answer?"), "Still 42.")

        self.assertEqual(generator.call_count, 2)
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
        specialist_prompt = next(event for event in activity if event.kind == "model" and event.name == "sqlite_agent")
        self.assertEqual(specialist_prompt.messages[-1].text, prompt)
        sqlite_events = [event for event in activity if event.name == "run_query"]
        self.assertEqual([event.kind for event in sqlite_events], ["tool_start", "tool_done"])
        self.assertIs(sqlite_events[0].key, sqlite_events[1].key)
        self.assertEqual(sqlite_events[1].detail, "1 row")
        self.assertGreater(sqlite_events[1].elapsed, 0)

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

    def test_startup_failure_keeps_the_cli_ready_for_a_new_request(self) -> None:
        self.ensure_model_server.side_effect = [OSError("Port is unavailable"), None]
        self.generator.return_value = {"replies": [ChatMessage.from_assistant("Ready")]}

        with self.assertLogs(chat_cli.logger, level="ERROR") as logs:
            failure = chat_cli.chat_response("First request")

        self.assertIn(local_model_runner.BASE_URL, failure.plain)
        self.assertIn("Port is unavailable", failure.plain)
        self.assertIn("See /logs", failure.plain)
        self.assertIn("MLX startup failed", logs.output[0])
        self.generator.assert_not_called()

        self.assertIsInstance(chat_cli.chat_response("Second request"), Panel)
        self.assertEqual(self.ensure_model_server.call_args.args, (self.router_agent.MODEL_KEY,))
        self.generator.assert_called_once()


class LocalModelStartupTest(unittest.TestCase):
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
