import logging
import queue
from prompt_toolkit.application import Application


frontier_queue: queue.Queue[tuple[int, str]] = queue.Queue(maxsize=200)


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
        cleaned = extract_frontier_message(record.getMessage())

        if not cleaned:
            return

        try:
            frontier_queue.put_nowait((record.levelno, cleaned))
        except queue.Full:
            pass

        app = self._app_holder.get("app")
        if app is not None:
            app.invalidate()
