from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from haystack.dataclasses import ChatMessage, ToolCall
from rich.console import Console

import agent as sqlite_agent
import chat_cli


class SQLiteAgentTest(unittest.TestCase):
    def setUp(self) -> None:
        sqlite_agent.reset_conversation()
        self.addCleanup(sqlite_agent.reset_conversation)
        self.generator = self.enterContext(patch.object(sqlite_agent.agent.chat_generator, "run"))

    def test_query_tool_and_follow_up_keep_one_system_prompt(self) -> None:
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            self.enterContext(patch.object(sqlite_agent, "DB_PATH", db_path))
            query = ToolCall(tool_name="run_query", arguments={"query": "SELECT 42 AS answer"}, id="query")
            self.generator.side_effect = [
                {"replies": [ChatMessage.from_assistant(tool_calls=[query], meta={"usage": {"total_tokens": 30}})]},
                {"replies": [ChatMessage.from_assistant("The answer is 42.", meta={"usage": {"total_tokens": 42}})]},
                {"replies": [ChatMessage.from_assistant("Still 42.")]},
            ]

            self.assertEqual(sqlite_agent.chat("Run the query."), "The answer is 42.")
            self.assertEqual(sqlite_agent.context_tokens_used, 42)
            self.assertEqual(sqlite_agent.chat("What was the answer?"), "Still 42.")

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
        self.assertEqual([message.text for message in self.generator.call_args.kwargs["messages"][1:]], ["Fresh message"])
