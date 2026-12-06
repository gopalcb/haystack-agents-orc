from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic
from typing import Any

from haystack.dataclasses import ChatMessage
from haystack.tracing import Span
from haystack.tracing.logging_tracer import LoggingTracer


@dataclass(frozen=True)
class ActivityEvent:
    kind: str
    name: str = ""
    key: object | None = None
    depth: int = 0
    messages: tuple[ChatMessage, ...] = ()
    detail: str = ""
    elapsed: float = 0.0
    failed: bool = False


_observer: ContextVar[Callable[[ActivityEvent], None] | None] = ContextVar("chat_activity_observer", default=None)
_tool: ContextVar[tuple[str, int, Span] | None] = ContextVar("chat_activity_tool", default=None)


@contextmanager
def observe_activity(observer: Callable[[ActivityEvent], None]) -> Iterator[None]:
    """Send activity from this turn and its worker threads to a local observer."""
    token = _observer.set(observer)
    try:
        yield

    finally:
        _observer.reset(token)


def publish_model_prompt(messages: list[ChatMessage]) -> None:
    """Publish the model's input messages without sending them through logging."""
    observer = _observer.get()
    if observer is not None:
        tool = _tool.get()
        name, depth = (tool[0], tool[1] + 1) if tool else ("router", 0)
        observer(ActivityEvent("model", name=name, depth=depth, messages=tuple(messages)))


def set_tool_outcome(detail: str, failed: bool = False) -> None:
    """Attach a safe outcome summary to the currently executing tool call."""
    tool = _tool.get()
    if tool is not None:
        tool[2].set_tag("chat.tool.outcome", detail)
        if failed:
            tool[2].set_tag("haystack.tool.error", True)


class ActivityTracer(LoggingTracer):
    """Forward model completion and individual tool timings to the turn observer."""

    @contextmanager
    def trace(
        self, operation_name: str, tags: dict[str, Any] | None = None, parent_span: Span | None = None
    ) -> Iterator[Span]:
        observer = _observer.get()
        if observer is None or operation_name not in {"haystack.agent.step.llm", "haystack.agent.step.tool"}:
            with super().trace(operation_name, tags, parent_span) as span:
                yield span

            return

        if operation_name == "haystack.agent.step.llm":
            try:
                with super().trace(operation_name, tags, parent_span) as span:
                    yield span

            finally:
                observer(ActivityEvent("model_done"))

            return

        fields = dict(tags or {})
        name = fields.get("haystack.tool.name", "tool")
        parent = _tool.get()
        depth = parent[1] + 1 if parent else 0
        key = object()
        start = monotonic()
        observer(ActivityEvent("tool_start", name=name, key=key, depth=depth))
        with super().trace(operation_name, fields, parent_span) as span:
            token = _tool.set((name, depth, span))
            try:
                yield span

            except BaseException:
                fields["haystack.tool.error"] = True
                raise

            finally:
                _tool.reset(token)
                observer(ActivityEvent(
                    "tool_done", name=name, key=key, depth=depth,
                    detail=fields.get("chat.tool.outcome", ""),
                    elapsed=monotonic() - start, failed=bool(fields.get("haystack.tool.error"))
                ))
