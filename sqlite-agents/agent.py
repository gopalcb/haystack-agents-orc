from contextlib import closing
import json
import sqlite3
from typing import Annotated

from haystack.core.errors import PipelineRuntimeError
from haystack.dataclasses import ChatMessage
from haystack.tools import tool
from openai import APIError

from services.haystack_factory import create_agent, create_pipeline


DB_PATH = "data.db"
MODEL_KEY = "Qwen3.5-4B-MLX-4bit"
CONTEXT_FILENAME = "sqlite-ops-instructions.md"

chat_history: list[ChatMessage] = []
context_tokens_used: int | None = None


def run_query(query: Annotated[str, "Valid SQLite SQL query to execute."]) -> str:
    """Execute a SQLite query on data.db and return rows or an error message."""
    try:
        with closing(sqlite3.connect(DB_PATH)) as conn, conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(query)

            if cursor.description:
                rows = [dict(row) for row in cursor.fetchall()]
                return json.dumps(rows, indent=2, default=str)

            return f"Success ({cursor.rowcount} rows affected)"
    except sqlite3.Error as error:
        return f"Error: {error}"


def reset_conversation() -> None:
    """Clear conversation history when the user asks to start a new conversation."""
    global chat_history, context_tokens_used
    chat_history = []
    context_tokens_used = None


agent = create_agent(
    model_key=MODEL_KEY,
    context_filenames=[CONTEXT_FILENAME],
    tool_list=[tool(run_query), tool(reset_conversation)],
    exit_conditions=["text", "reset_conversation"],
)
pipeline = create_pipeline(components={"agent": agent}, connections=[])


def chat(message: str) -> str:
    """Run a chat turn through the pipeline and keep its conversation history."""
    global context_tokens_used
    history = chat_history
    messages = [*history, ChatMessage.from_user(message)]
    try:
        result = pipeline.run(data={"agent": {"messages": messages}})["agent"]
    except PipelineRuntimeError as error:
        if isinstance(error.__cause__, APIError):
            raise error.__cause__
        raise

    if result.get("exit_reason") == "reset_conversation":
        return "Conversation reset."

    # Keep a reset that happened during the turn. The Agent adds its system prompt on every run.
    if history is chat_history:
        history[:] = [message for message in result["messages"] if not message.is_from("system")]
        last_reply = next((message for message in reversed(history) if message.is_from("assistant")), None)
        usage = (last_reply.meta.get("usage") or {}) if last_reply else {}
        total = usage.get("total_tokens")
        prompt = usage.get("prompt_tokens")
        completion = usage.get("completion_tokens")
        if total is None and isinstance(prompt, int) and isinstance(completion, int):
            total = prompt + completion
        context_tokens_used = total

    if result.get("exit_reason") == "max_agent_steps":
        return "Agent stopped after reaching maximum retry attempts."

    return result["last_message"].text or "Done."
