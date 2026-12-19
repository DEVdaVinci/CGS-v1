"""Durable, content-free provenance for interrupted or discarded analysis work."""

from django.utils import timezone


def record_failure(run, region, code, state, usage=None):
    event = {"at": timezone.now().isoformat(), "code": code, "state": state}
    if region is not None:
        event.update(ordinal=region.ordinal, stage=region.stage, attempt=region.attempts)
    if usage:
        event["usage"] = {key: value for key, value in usage.items() if isinstance(value, int)}
    run.report["failed_attempts"] = [*run.report.get("failed_attempts", []), event]
