from contextlib import contextmanager

from compliance.http import ComplianceFailure
from wb.runtime.host import CommandExit, CommandTimeout, RuntimeFailure
from wb.runtime.lifecycle import TransitionLockUnavailable


@contextmanager
def fault_step(step):
    """Identify a fault operation without including exception text or command output."""
    try:
        yield
    except RuntimeFailure as error:
        if isinstance(error, TransitionLockUnavailable):
            reason = "host transition lock wait timed out"
        elif isinstance(error, CommandTimeout):
            reason = "command timed out"
        elif isinstance(error, CommandExit):
            reason = f"command exited with status {error.returncode}"
        else:
            reason = type(error).__name__
        raise ComplianceFailure(f"{step}: {reason}") from None
