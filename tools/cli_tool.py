import logging
from math import isfinite
import os
import signal
import subprocess
from typing import Annotated


logger = logging.getLogger(f"haystack.{__name__}")


def run_cli(
    command: Annotated[str, "Executable name or path. Put each argument in args."],
    args: Annotated[list[str] | None, "Arguments in order, one string per argument."] = None,
    cwd: Annotated[str | None, "Working directory. Defaults to the current directory."] = None,
    stdin: Annotated[str | None, "Text to send to standard input before closing it."] = None,
    timeout: Annotated[float, "Maximum runtime in seconds."] = 30
) -> dict[str, str | int | None]:
    """Run a command directly and return stdout, stderr, exit_code, and error."""
    result: dict[str, str | int | None] = {"stdout": "", "stderr": "", "exit_code": None, "error": None}
    logger.info("CLI command started")
    try:
        if not isinstance(command, str) or not command.strip():
            raise ValueError("command must be an executable name or path")

        if args is not None and not isinstance(args, list):
            raise ValueError("args must be a list of strings")

        if stdin is not None and not isinstance(stdin, str):
            raise ValueError("stdin must be text")

        if not isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite number greater than zero")

        input_data = stdin.encode("utf-8") if stdin is not None else None
        on_posix = os.name == "posix"
        with subprocess.Popen(
            [command, *(args or [])],
            cwd=cwd,
            stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=on_posix,
        ) as process:
            try:
                stdout, stderr = process.communicate(input=input_data, timeout=timeout)
                result["exit_code"] = process.returncode

            except BaseException:
                # Stop the command's process group when communication is interrupted.
                try:
                    if on_posix:
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()

                except ProcessLookupError:
                    pass

                raise

    except subprocess.TimeoutExpired as error:
        stdout, stderr = error.output or b"", error.stderr or b""
        result["error"] = f"Command timed out after {timeout:g} seconds"

    except (OSError, OverflowError, TypeError, ValueError) as error:
        logger.warning("CLI command could not run (%s)", type(error).__name__)
        result["error"] = str(error)

        return result

    result["stdout"] = stdout.decode("utf-8", errors="replace")
    result["stderr"] = stderr.decode("utf-8", errors="replace")
    if result["exit_code"] not in (None, 0):
        result["error"] = f"Command exited with status {result['exit_code']}"

    if result["error"] is not None:
        logger.warning("CLI command failed (%s)", result["error"])
    else:
        logger.info("CLI command completed")

    return result
