from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from haystack.dataclasses import ChatMessage, ToolCall
from rich.console import Console
from rich.panel import Panel

import agent as sqlite_agent
import chat_cli
from services import local_model_runner
from tools import sqlite_tool


class SQLiteAgentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.chat, reset, self.get_context_tokens_used = chat_cli.get_session()
        reset()
        self.addCleanup(reset)
        agent = sqlite_agent.pipeline.get_component("agent")
        self.generator = self.enterContext(patch.object(agent.chat_generator, "run"))
        self.ensure_model_server = self.enterContext(patch.object(local_model_runner, "ensure_model_server"))

    def test_query_tool_and_follow_up_keep_one_system_prompt(self) -> None:
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "data" / "test.db"
            self.enterContext(patch.object(sqlite_tool, "DB_PATH", db_path))
            query = ToolCall(tool_name="run_query", arguments={"query": "SELECT 42 AS answer"}, id="query")
            self.generator.side_effect = [
                {"replies": [ChatMessage.from_assistant(tool_calls=[query], meta={"usage": {"total_tokens": 30}})]},
                {"replies": [ChatMessage.from_assistant("The answer is 42.", meta={"usage": {"total_tokens": 42}})]},
                {"replies": [ChatMessage.from_assistant("Still 42.")]},
            ]

            self.assertEqual(self.chat("Run the query."), "The answer is 42.")
            self.assertTrue(db_path.is_file())
            self.assertEqual(self.get_context_tokens_used(), 42)
            self.assertEqual(self.chat("What was the answer?"), "Still 42.")

        messages = self.generator.call_args.kwargs["messages"]
        system_messages = [message.text for message in messages if message.is_from("system")]
        self.assertEqual(len(system_messages), 1)
        self.assertIn("CREATE TABLE IF NOT EXISTS local_apps", system_messages[0])
        tool_result = next(message.tool_call_result for message in messages if message.is_from("tool"))
        self.assertEqual(json.loads(tool_result.result), [{"answer": 42}])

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
        self.assertIn(f"{sqlite_agent.MODEL_KEY} (active)", text)
        self.assertIn("Qwen3.5-9B-4bit", text)
        self.assertIn("Model limit: 262,144 tokens", text)
        self.assertIn("Last model request: 129 tokens", text)
        self.assertIn("Last model request: unavailable", text)
        self.assertIn("SQLite chat started", text)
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
        self.assertEqual(self.ensure_model_server.call_args.args, (sqlite_agent.MODEL_KEY,))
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
