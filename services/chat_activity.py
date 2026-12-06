from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic
from typing import Any

from haystack.dataclasses import ChatMessage
from haystack.tracing import Span
from haystack.tracing.logging_tracer import LoggingTracer


@dataclass(frozen=True)
class ModelUsage:
    prompt: int | None = None
    completion: int | None = None
    total: int | None = None

    @classmethod
    def from_metadata(cls, metadata: Mapping[str, Any]) -> "ModelUsage":
        if not isinstance(metadata, Mapping):
            return cls()

        counts = []
        for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
            count = metadata.get(name)
            counts.append(count if type(count) is int and count >= 0 else None)

        prompt, completion, total = counts
        if total is None and prompt is not None and completion is not None:
            total = prompt + completion

        return cls(prompt, completion, total)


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
    usage: ModelUsage = ModelUsage()
    parent_key: object | None = None


_observers: ContextVar[tuple[Callable[[ActivityEvent], None], ...]] = ContextVar("chat_activity_observers", default=())
_tool: ContextVar[tuple[str, int, Span, object] | None] = ContextVar("chat_activity_tool", default=None)


@contextmanager
def observe_activity(observer: Callable[[ActivityEvent], None]) -> Iterator[None]:
    """Send activity from this turn and its worker threads to a local observer."""
    token = _observers.set((*_observers.get(), observer))
    try:
        yield

    finally:
        _observers.reset(token)


def _publish_activity(event: ActivityEvent) -> None:
    for observer in _observers.get():
        observer(event)


def publish_model_prompt(messages: list[ChatMessage]) -> None:
    """Publish the model's input messages without sending them through logging."""
    if _observers.get():
        tool = _tool.get()
        name, depth = (tool[0], tool[1] + 1) if tool else ("router", 0)
        _publish_activity(ActivityEvent("model", name=name, depth=depth, messages=tuple(messages)))


def set_tool_outcome(detail: str, failed: bool = False) -> None:
    """Attach a safe outcome summary to the currently executing tool call."""
    tool = _tool.get()
    if tool is not None:
        tool[2].set_tag("chat.tool.outcome", detail)
        if failed:
            tool[2].set_tag("haystack.tool.error", True)


class _ModelUsageSpan(Span):
    """Read only numeric usage from a Haystack model span for the terminal."""

    def __init__(self, span: Span) -> None:
        self.span = span
        self.usage = ModelUsage()

    def set_tag(self, key: str, value: Any) -> None:
        self.span.set_tag(key, value)

    def set_content_tag(self, key: str, value: Any) -> None:
        self.span.set_content_tag(key, value)
        if key != "haystack.agent.step.llm.output" or not isinstance(value, dict):
            return

        for reply in value.get("replies", []):
            if not isinstance(reply, ChatMessage):
                continue

            usage = ModelUsage.from_metadata(reply.meta.get("usage") or {})
            if usage != ModelUsage():
                self.usage = usage
                break


class ActivityTracer(LoggingTracer):
    """Forward model usage and individual tool timings to the turn observer."""

    @contextmanager
    def trace(
        self, operation_name: str, tags: dict[str, Any] | None = None, parent_span: Span | None = None
    ) -> Iterator[Span]:
        if not _observers.get() or operation_name not in {"haystack.agent.step.llm", "haystack.agent.step.tool"}:
            with super().trace(operation_name, tags, parent_span) as span:
                yield span

            return

        if operation_name == "haystack.agent.step.llm":
            parent = _tool.get()
            name = parent[0] if parent else "router"
            with super().trace(operation_name, tags, parent_span) as span:
                observed_span = _ModelUsageSpan(span)
                try:
                    yield observed_span

                finally:
                    _publish_activity(ActivityEvent(
                        "model_done", name=name, usage=observed_span.usage, parent_key=parent[3] if parent else None
                    ))

            return

        fields = dict(tags or {})
        name = fields.get("haystack.tool.name", "tool")
        parent = _tool.get()
        depth = parent[1] + 1 if parent else 0
        parent_key = parent[3] if parent else None
        key = object()
        start = monotonic()
        _publish_activity(ActivityEvent("tool_start", name=name, key=key, depth=depth, parent_key=parent_key))
        with super().trace(operation_name, fields, parent_span) as span:
            token = _tool.set((name, depth, span, key))
            try:
                yield span

            except BaseException:
                fields["haystack.tool.error"] = True
                raise

            finally:
                _tool.reset(token)
                _publish_activity(ActivityEvent(
                    "tool_done", name=name, key=key, depth=depth,
                    detail=fields.get("chat.tool.outcome", ""),
                    elapsed=monotonic() - start, failed=bool(fields.get("haystack.tool.error")),
                    parent_key=parent_key
                ))
