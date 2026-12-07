import queue
import re


frontier_queue: queue.Queue[str] = queue.Queue(maxsize=200)
latest_frontier_line: str = ""
refined_logs = {}


def extract_frontier_message(message: str) -> str:
    marker = "[frontier-log]"
    if marker not in message:
        return None
    
    _, message = message.split(marker, 1)
    return re.sub(r"^haystack(?:\.[A-Za-z0-9_]+)+\s+", "", message.strip())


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