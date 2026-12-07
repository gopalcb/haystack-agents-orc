"""Append queued frontier messages to the interactive display."""

from collections.abc import Callable
import queue

from rich.text import Text

from services.frontier_logging import frontier_queue


def drain_frontier_logs(append: Callable[[Text], None]) -> None:
    while True:
        try:
            message = frontier_queue.get_nowait()

        except queue.Empty:
            return

        append(Text(f"{message}"))
