"""Durable author pause requests at safe analysis-operation boundaries."""
from uuid import uuid4


PAUSE_FLAG = "pause_requested"
PAUSED_BY_AUTHOR = "paused_by_author"


def settle_pause_request(run):
    """Settle an author pause after the worker chooses its next state.

    Called with the run locked, before saving its normal boundary state.
    Running operations retain their admission fence and pending request. Actual
    completion or failure keeps its own outcome; only queued work is paused.
    Return whether the pending marker was removed. No database write occurs.
    """
    if PAUSE_FLAG not in run.report or run.state == "running":
        return False
    requested = run.report.pop(PAUSE_FLAG) is True
    if requested and run.state == "queued":
        run.state = "paused"
        run.error_code = PAUSED_BY_AUTHOR
        run.lease_until = None
    return True


def request_pause(run):
    """Mutate a locked run and return the model fields requiring a write."""
    if run.state == "queued":
        run.report[PAUSE_FLAG] = True
        settle_pause_request(run)
        run.generation = uuid4()
        return {"state", "error_code", "lease_until", "generation", "report"}
    if run.state == "running":
        if run.report.get(PAUSE_FLAG) is True:
            return set()
        run.report[PAUSE_FLAG] = True
        return {"report"}
    # A repeated or delayed pause request must never rewrite an actual
    # completion, cancellation, or provider failure.
    return {"report"} if settle_pause_request(run) else set()
