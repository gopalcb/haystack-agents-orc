from collections.abc import Callable
from contextvars import ContextVar
from datetime import UTC, datetime
import logging
import sqlite3
from uuid import uuid4

from haystack import Pipeline
from haystack.core.errors import PipelineRuntimeError
from haystack.dataclasses import ChatMessage
from openai import APIError

from .chat_activity import ActivityEvent, ModelUsage, observe_activity
from .haystack_factory import RESET_RESPONSE, reset_conversation_tool
from .sqlite_database import save_chat_turn


logger = logging.getLogger(f"haystack.{__name__}")

type ChatSessionFunctions = tuple[Callable[[str], str], Callable[[], None], Callable[[], int | None]]
chat_user_messages: ContextVar[tuple[str, ...]] = ContextVar("chat_user_messages", default=())


def create_chat_session(pipeline: Pipeline, persist: bool = False) -> ChatSessionFunctions:
    """Return chat, reset, and context functions with optional local archiving."""
    history: list[ChatMessage] = []
    context_tokens_used: int | None = None
    session_id = uuid4().hex
    logger.debug("Created chat session")

    def reset() -> None:
        nonlocal history, context_tokens_used, session_id

        history = []
        context_tokens_used = None
        session_id = uuid4().hex
        logger.info("Conversation history cleared")

    def get_context_tokens_used() -> int | None:
        return context_tokens_used

    def run_chat(message: str, archive: dict[str, str | int | None] | None = None) -> str:
        nonlocal history, context_tokens_used

        turn_history = history
        logger.info("Chat turn started with %d history message(s)", len(turn_history))
        user_messages = [entry.text for entry in turn_history if entry.is_from("user") and entry.text]
        token = chat_user_messages.set((*user_messages, message))
        try:
            result = pipeline.run(data={"turn": {"message": message, "history": turn_history}})["agent"]

        except PipelineRuntimeError as error:
            cause = error.__cause__
            if isinstance(cause, APIError):
                logger.error("Model request failed during chat turn (%s)", type(cause).__name__)
                raise cause

            logger.exception("Chat pipeline failed")
            raise

        finally:
            chat_user_messages.reset(token)

        exit_reason = result.get("exit_reason")
        if archive is not None:
            archive["exit_reason"] = exit_reason

        if exit_reason == reset_conversation_tool.name:
            if turn_history is history:
                reset()

            return RESET_RESPONSE

        browser_reply = None
        if exit_reason == "playwright_agent":
            for entry in reversed(result["messages"]):
                browser_result = entry.tool_call_result
                if browser_result is not None and browser_result.origin.tool_name == exit_reason:
                    browser_reply = browser_result.result
                    break

        if turn_history is history:
            # The Agent adds its system prompt at the start of each run.
            history = []
            for entry in result["messages"]:
                if not entry.is_from("system"):
                    history.append(entry)

            # Only the latest model reply measures the current context window.
            usage = {}
            for entry in reversed(history):
                if entry.is_from("assistant"):
                    usage = entry.meta.get("usage") or {}
                    break

            context_tokens_used = ModelUsage.from_metadata(usage).total
            if browser_reply:
                history.append(ChatMessage.from_assistant(browser_reply))

        if exit_reason == "max_agent_steps":
            logger.warning("Chat turn reached the maximum number of agent steps")

            return "Agent stopped after reaching maximum retry attempts."

        logger.info("Chat turn finished (%s, tools=%s)", exit_reason, result.get("tool_call_counts", {}))

        return browser_reply or result["last_message"].text or "Done."

    def chat(message: str) -> str:
        if not persist:
            return run_chat(message)

        turn_session = session_id
        archive: dict[str, str | int | None] = {
            "session_id": turn_session,
            "started_at": datetime.now(UTC).isoformat(),
            "user_message": message,
            "assistant_reply": None,
            "exit_reason": None,
            "error_type": None,
        }
        events: list[ActivityEvent] = []

        def collect_activity(event: ActivityEvent) -> None:
            if event.kind in {"tool_start", "tool_done", "model_done"}:
                events.append(event)

        try:
            with observe_activity(collect_activity):
                reply = run_chat(message, archive)

            archive["assistant_reply"] = reply

            return reply

        except BaseException as error:
            archive["error_type"] = type(error).__name__
            logger.debug("Archiving a failed chat turn (%s)", archive["error_type"])
            raise

        finally:
            archive["finished_at"] = datetime.now(UTC).isoformat()
            if turn_session == session_id and archive["error_type"] is None:
                archive["context_tokens"] = context_tokens_used
            else:
                archive["context_tokens"] = None
            try:
                save_chat_turn(archive, events)

            except (OSError, sqlite3.Error):
                logger.exception("Could not save the chat turn to the shared SQLite store")

    return chat, reset, get_context_tokens_used
