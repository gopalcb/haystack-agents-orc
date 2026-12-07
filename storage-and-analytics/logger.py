from datetime import datetime
import fcntl
import logging
from pathlib import Path
import queue
import threading
import uuid

from boto3.exceptions import S3UploadFailedError
from botocore.exceptions import BotoCoreError, ClientError
from flask import Response, stream_with_context
from haystack import tracing
from haystack.tracing.logging_tracer import LoggingTracer


from . import silo_storage

LOG_PATH = silo_storage.LOGS_PATH
LOG_LEVEL = logging.INFO
LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s:%(lineno)d | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

NOISY_LOGGERS = (
    "httpx",
    "httpcore",
    "openai",
    "urllib3",
)

MAX_HISTORY = 1000
INTERVAL_SECONDS = 2.0


def setup_logger(
    name: str,
    level: int = LOG_LEVEL,
    log_path: Path = LOG_PATH
) -> tuple[logging.Logger, Path]:
    """Configure and return a logger with console and per-run file handlers."""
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
    try:
        log_path.mkdir(parents=True, exist_ok=True)
        with silo_storage.lock_directory(log_path):
            file_handler = logging.FileHandler(filename=run_file, encoding="utf-8")
            fcntl.flock(file_handler.stream, fcntl.LOCK_EX)

    except OSError:
        logger.exception("Could not create run log at %s", run_file)
        raise

    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return logger, run_file


def silence_noisy_loggers(
    logger_names: tuple[str, ...] = NOISY_LOGGERS,
    level: int = logging.WARNING
) -> None:
    """Lower log verbosity on verbose HTTP/client libraries."""
    for logger_name in logger_names:
        logging.getLogger(logger_name).setLevel(level)


def attach_haystack_logging(
    app_logger: logging.Logger,
    level: int = LOG_LEVEL,
    enable_content_tracing: bool = False,
    noisy_level: int = logging.WARNING,
    include_console: bool = True,
    tracer: LoggingTracer | None = None
) -> logging.Logger:
    """Route Haystack, pipeline, and tracer logs into app_logger's handlers."""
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


class QueueLogHandler(logging.Handler):
    """Pushes formatted log records into subscriber queues for live streaming."""

    def __init__(self, max_history: int = MAX_HISTORY) -> None:
        super().__init__()
        self.history: list[str] = []
        self.max_history = max_history
        self.subscribers: list[queue.Queue[str]] = []
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)

        with self._lock:
            self.history.append(msg)
            if len(self.history) > self.max_history:
                self.history.pop(0)

            subscribers_snapshot = list(self.subscribers)

        for q in subscribers_snapshot:
            q.put_nowait(msg)

    def subscribe(self) -> tuple[list[str], queue.Queue[str]]:
        q: queue.Queue[str] = queue.Queue()
        with self._lock:
            snapshot = list(self.history)
            self.subscribers.append(q)
            
        return snapshot, q

    def recent(self, limit: int) -> list[str]:
        """Return up to limit recent entries without subscribing to future logs."""
        with self._lock:
            return self.history[-limit:] if limit > 0 else []

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            if q in self.subscribers:
                self.subscribers.remove(q)


def attach_stream_handler(
    logger: logging.Logger,
    level: int = LOG_LEVEL,
    max_history: int = MAX_HISTORY
) -> QueueLogHandler:
    """Attach a QueueLogHandler to logger so SSE clients receive log lines."""
    formatter = logging.Formatter(fmt=LOG_FORMAT, datefmt=DATE_FORMAT)

    handler = QueueLogHandler(max_history=max_history)
    handler.setLevel(level)
    handler.setFormatter(formatter)
    logger.addHandler(handler)

    return handler


# --- Integration with App Logger, Haystack, and SSE Stream ---
logger = logging.getLogger("my_service")
run_file: Path | None = None
log_handler = attach_stream_handler(logger)
attach_haystack_logging(logger, level=LOG_LEVEL)


def start_run_log() -> Path:
    """Open a fresh run file if the previous CLI invocation closed its log."""
    global run_file, log_handler
    if run_file is None:
        _, run_file = setup_logger(logger.name, log_path=LOG_PATH)
        log_handler = attach_stream_handler(logger)
        attach_haystack_logging(logger, level=LOG_LEVEL)

    return run_file


def finish_run_log() -> None:
    """Close the live log before publishing and uploading it."""
    global run_file
    if run_file is None:
        return

    completed = run_file
    run_file = None
    haystack_logger = logging.getLogger("haystack")
    try:
        for handler in logger.handlers[:]:
            if isinstance(handler, logging.FileHandler):
                haystack_logger.removeHandler(handler)
                logger.removeHandler(handler)
                handler.close()
                silo_storage.save_logs(completed)
                return

    except (BotoCoreError, ClientError, OSError, S3UploadFailedError, ValueError) as error:
        logger.warning("Could not archive run log %s to S3 (%s)", completed.name, type(error).__name__)


_stop_event = threading.Event()
_worker_thread: threading.Thread | None = None


def _background_job(interval_seconds: float = INTERVAL_SECONDS) -> None:
    """Simulated background task that writes logs on an interval."""
    step = 1
    path = start_run_log()
    while not _stop_event.is_set():
        logger.info("Worker step %d written to %s", step, path.name)
        if step % 3 == 0:
            logger.warning("Checkpoint warning at step %d", step)

        step += 1
        if _stop_event.wait(interval_seconds):
            break


def start_background_job(interval_seconds: float = INTERVAL_SECONDS) -> None:
    """Start the background worker thread if it is not already running."""
    global _worker_thread
    if _worker_thread and _worker_thread.is_alive():
        return

    _stop_event.clear()
    _worker_thread = threading.Thread(
        target=_background_job,
        args=(interval_seconds,),
        daemon=True,
    )
    _worker_thread.start()
    logger.debug("Background log worker started")


def stop_background_job() -> None:
    """Signal the background worker thread to stop."""
    _stop_event.set()
    logger.debug("Background log worker asked to stop")


def stream_logs() -> Response:
    """Return a Flask SSE Response streaming historical and live log lines."""
    history, q = log_handler.subscribe()
    logger.debug("Log stream subscriber connected")

    @stream_with_context
    def event_stream():
        try:
            for line in history:
                yield f"data: {line}\n\n"

            while True:
                try:
                    line = q.get(timeout=1.0)
                    yield f"data: {line}\n\n"
                except queue.Empty:
                    yield ": keep-alive\n\n"

        except GeneratorExit:
            pass
        finally:
            log_handler.unsubscribe(q)
            logger.debug("Log stream subscriber disconnected")

    return Response(
        event_stream(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
