from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
import uuid
import logging
from haystack import Pipeline
from haystack.dataclasses import ChatMessage
from config import RUNTIME_DIR, save_json
from .model_server_config import get_context_window

logger = logging.getLogger("[agent_runtime]")


@dataclass
class SessionRecord:
    session_id: str
    messages: list[ChatMessage] = field(default_factory=list)
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class RuntimeWrapper:
    session_id: str | None = None
    runtime: SessionRuntime | None = None
    message: str | None = None
    reply: str | None = None
    context_usage: str | None = None


class SessionRuntime:
    def __init__(self, pipeline: Pipeline) -> None:
        self.pipeline = pipeline
        self._sessions: dict[str, SessionRecord] = {}

    def run_turn(self, message: str, session_id: str) -> tuple[str, str]:
        session_dir = (RUNTIME_DIR / session_id).resolve()
        if session_dir == RUNTIME_DIR.resolve() or not session_dir.is_relative_to(RUNTIME_DIR.resolve()):
            raise ValueError(f"Invalid session ID: {session_id}")

        record = self._sessions.setdefault(session_id, SessionRecord(session_id=session_id))

        logger.info(f"Running turn for session_id: {session_id}")
        result = self.pipeline.run({
            "message_builder": {"message": message, "history": record.messages},
            "agent": {"session_id": session_id},
        })

        agent_out = result["agent"]
        messages = agent_out["messages"]
        reply = agent_out["last_message"].text or ""
        turn_id = uuid.uuid4().hex
        updated_at = datetime.now(timezone.utc).isoformat()

        save_json(session_dir / "turns" / f"{turn_id}.json", {
            "id": turn_id,
            "session_id": session_id,
            "timestamp": updated_at,
            "user_message": message,
            "reply": reply,
        })

        # Haystack prepends the configured system prompt on each turn.
        record.messages = messages[1:] if messages and messages[0].is_from("system") else messages
        record.updated_at = updated_at

        return session_id, reply

    def get_history(self, session_id: str) -> list[ChatMessage]:
        record = self._sessions.get(session_id)
        return list(record.messages) if record else []

    def clear_session(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)


def invoke_runtime(message: str, runtime_wrapper: RuntimeWrapper) -> RuntimeWrapper:
    try:
        logger.info("[frontier-log] ▪︎ Hit invoke_runtime")
        if not runtime_wrapper:
            logger.error("[frontier-log] ✘ ERROR: Missing RuntimeWrapper")
            raise ValueError("RuntimeWrapper must be provided")

        if runtime_wrapper.runtime is None:
            logger.info("[frontier-log] ▪︎ Loading main-agent workflow")
            from .agent_factory import main_agent_pipeline
            runtime_wrapper.runtime = SessionRuntime(main_agent_pipeline())

        session_id = runtime_wrapper.session_id or uuid.uuid4().hex
        logger.info("[frontier-log] ▪︎ Turn session: '%s'", session_id)

        session_id, reply = runtime_wrapper.runtime.run_turn(message, session_id)

        runtime_wrapper.session_id = session_id
        runtime_wrapper.message = message
        runtime_wrapper.reply = reply
        logger.info("[frontier-log] ✔︎ Workflow execution complete")

        history = runtime_wrapper.runtime.get_history(session_id)
        usage = (history[-1].meta.get("usage") or {}) if history else {}
        used = usage.get("total_tokens")
        limit = get_context_window()
        used = used if type(used) is int and used >= 0 else None
        limit = limit if type(limit) is int and limit > 0 else None
        summary = f"{used if used is not None else 'unknown'} / {limit or 'unknown'}"
        if used is not None and limit is not None:
            summary += f" ({used / limit:.1%} used)"

        runtime_wrapper.context_usage = summary
        logger.info("[frontier-log] 🤖 Context window: %s", summary)

        return runtime_wrapper

    except Exception as error:
        logger.exception("[frontier-log] ✘ ERROR: System error running workflow: %s", error)
        raise
