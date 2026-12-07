import delegator
from pexpect import TIMEOUT


def run_cli(command: str, cwd: str | None = None, pipeline: bool = False) -> dict[str, str | int | None]:
    """Run an approved shell command or direct pipeline and capture its result."""
    try:
        if pipeline:
            result = delegator.chain(command, cwd=cwd)
            result.block()
            return {"stdout": result.out, "stderr": "", "exit_code": result.return_code, "error": None}

        result = delegator.run(command, cwd=cwd)
        return {"stdout": result.out, "stderr": result.err, "exit_code": result.return_code, "error": None}

    except (OSError, ValueError, TIMEOUT) as error:
        return {"stdout": "", "stderr": "", "exit_code": None, "error": str(error)}
