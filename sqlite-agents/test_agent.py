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
                {"replies": [ChatMessage.from_assistant(tool_calls=[query])]},
                {"replies": [ChatMessage.from_assistant("The answer is 42.")]},
                {"replies": [ChatMessage.from_assistant("Still 42.")]},
            ]

            self.assertEqual(sqlite_agent.chat("Run the query."), "The answer is 42.")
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
