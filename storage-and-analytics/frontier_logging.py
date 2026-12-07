import logging
import queue
from typing import Any
from prompt_toolkit.application import Application


frontier_queue: queue.Queue[str] = queue.Queue(maxsize=200)
latest_frontier_line: str = ""
refined_logs: dict[str, Any] = {}


def extract_frontier_message(message: str) -> str | None:
    marker = "[frontier-log]"
    if marker not in message:
        return None

    _, cleaned_tail = message.split(marker, 1)
    return cleaned_tail.strip()


class CliFrontierHandler(logging.Handler):
    def __init__(self, app_ref_holder: dict[str, Application]) -> None:
        super().__init__()
        self._app_holder = app_ref_holder

    def emit(self, record: logging.LogRecord) -> None:
        formatted = self.format(record)
        cleaned = extract_frontier_message(formatted)

        if not cleaned:
            return
        
        try:
            frontier_queue.put_nowait(cleaned)
        except queue.Full:
            pass

        app = self._app_holder.get("app")
        if app is not None and app.is_running:
            app.call_from_thread(app.invalidate)