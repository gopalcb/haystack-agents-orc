from datetime import datetime
import fcntl
import logging
from pathlib import Path
import queue
import threading
import uuid

from haystack import tracing
from haystack.tracing.logging_tracer import LoggingTracer

from config import LOGS_DIR
from frontier_logging import refine_frontier_logging

LOG_LEVEL = logging.INFO
LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s:%(lineno)d | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
NOISY_LOGGERS = ("httpx", "httpcore", "openai", "urllib3")


class FrontierDispatchHandler(logging.Handler):
    def __init__(self, maxsize: int = 1000) -> None:
        super().__init__()
        self._queue: queue.Queue[str | dict | list] = queue.Queue(maxsize=maxsize)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "_skip_frontier", False):
            return

        payload: str | dict | list = getattr(record, "frontier_payload", None)
        if payload is None:
            payload = record.getMessage()

        try:
            self._queue.put_nowait(payload)
        except queue.Full:
            pass

    def _worker(self) -> None:
        while not self._stop.is_set() or not self._queue.empty():
            try:
                payload = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue

            try:
                refine_frontier_logging(payload)
            except Exception:
                pass
            finally:
                self._queue.task_done()


def silence_noisy_loggers(level: int = logging.WARNING) -> None:
    for logger_name in NOISY_LOGGERS:
        logging.getLogger(logger_name).setLevel(level)


def attach_haystack_logging(
    app_logger: logging.Logger,
    level: int = LOG_LEVEL,
    enable_content_tracing: bool = False,
    noisy_level: int = logging.WARNING,
    include_console: bool = True,
    tracer: LoggingTracer | None = None,
) -> logging.Logger:
    haystack_logger = logging.getLogger("haystack")
    haystack_logger.setLevel(level)
    haystack_logger.propagate = False
    haystack_logger.handlers.clear()

    for handler in app_logger.handlers:
        is_console = isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler)
        if is_console and not include_console:
            continue
        haystack_logger.addHandler(handler)

    silence_noisy_loggers(level=noisy_level)
    tracing.tracer.is_content_tracing_enabled = enable_content_tracing
    tracing.enable_tracing(tracer if tracer is not None else LoggingTracer())
    return haystack_logger


def setup_logger(
    name: str = "my_service",
    level: int = LOG_LEVEL,
    log_path: Path = LOGS_DIR,
) -> tuple[logging.Logger, Path]:
    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.propagate = False

    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter(fmt=LOG_FORMAT, datefmt=DATE_FORMAT)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    run_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    run_file = log_path / f"{name}_{run_id}.log"
    log_path.mkdir(parents=True, exist_ok=True)
    file_handler = logging.FileHandler(filename=run_file, encoding="utf-8")
    fcntl.flock(file_handler.stream, fcntl.LOCK_EX)
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    frontier_handler = FrontierDispatchHandler()
    frontier_handler.setLevel(level)
    logger.addHandler(frontier_handler)

    attach_haystack_logging(logger, level=level)
    return logger, run_file