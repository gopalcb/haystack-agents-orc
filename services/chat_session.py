from collections.abc import Callable
import logging

from haystack import Pipeline
from haystack.core.errors import PipelineRuntimeError
from haystack.dataclasses import ChatMessage
from openai import APIError

from .haystack_factory import RESET_RESPONSE, reset_conversation_tool


logger = logging.getLogger(f"haystack.{__name__}")

type ChatSessionFunctions = tuple[Callable[[str], str], Callable[[], None], Callable[[], int | None]]


def create_chat_session(pipeline: Pipeline) -> ChatSessionFunctions:
    """Return functions to chat, reset the session, and read its token usage."""
    history: list[ChatMessage] = []
    context_tokens_used: int | None = None
    logger.debug("Created chat session")

    def reset() -> None:
        nonlocal history, context_tokens_used

        history = []
        context_tokens_used = None
        logger.info("Conversation history cleared")

    def get_context_tokens_used() -> int | None:
        return context_tokens_used

    def chat(message: str) -> str:
        nonlocal history, context_tokens_used

        turn_history = history
        logger.info("Chat turn started with %d history message(s)", len(turn_history))
        try:
            result = pipeline.run(data={"turn": {"message": message, "history": turn_history}})["agent"]

        except PipelineRuntimeError as error:
            cause = error.__cause__
            if isinstance(cause, APIError):
                logger.error("Model request failed during chat turn (%s)", type(cause).__name__)
                raise cause

            logger.exception("Chat pipeline failed")
            raise

        exit_reason = result.get("exit_reason")
        if exit_reason == reset_conversation_tool.name:
            if turn_history is history:
                reset()

            return RESET_RESPONSE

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

            total = usage.get("total_tokens")
            prompt = usage.get("prompt_tokens")
            completion = usage.get("completion_tokens")

            if total is None and isinstance(prompt, int) and isinstance(completion, int):
                total = prompt + completion

            context_tokens_used = total

        if exit_reason == "max_agent_steps":
            logger.warning("Chat turn reached the maximum number of agent steps")

            return "Agent stopped after reaching maximum retry attempts."

        logger.info("Chat turn finished (%s, tools=%s)", exit_reason, result.get("tool_call_counts", {}))

        return result["last_message"].text or "Done."

    return chat, reset, get_context_tokens_used
