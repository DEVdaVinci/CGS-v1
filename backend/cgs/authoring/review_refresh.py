"""Opaque, read-only change detection for the completed-run review resource."""
from hashlib import sha256

from django.db import connection
from django.db.models.expressions import RawSQL

from .inference_budget import budget_public
from .models import AuthoringDecision, AuthoringProposal, AuthoringRegion, AuthoringRun


def _versions(query, model):
    # PostgreSQL's row version changes for any write, including changes to
    # JSON payloads that do not update a dedicated application counter.
    # Use only as an opaque short-lived equality hint. Vacuum or an upgrade
    # may invalidate a token and cause a harmless full reload.
    table = connection.ops.quote_name(model._meta.db_table)
    return list(query.order_by('pk').values_list('pk', RawSQL(f'{table}.xmin::text', [])))


def completed_run_token(run):
    if run.state != AuthoringRun.State.COMPLETE or connection.vendor != 'postgresql':
        return None
    runs = _versions(AuthoringRun.objects.filter(pk=run.pk, state=AuthoringRun.State.COMPLETE), AuthoringRun)
    if not runs:
        return None
    versions = (runs,
                _versions(run.regions.all(), AuthoringRegion),
                _versions(run.proposals.all(), AuthoringProposal),
                _versions(AuthoringDecision.objects.filter(proposal__run=run), AuthoringDecision),
                budget_public(run))
    # budget_public includes time-dependent stale reservations and changes
    # from related recovery runs; these need not write the reviewed run.
    return sha256(repr(versions).encode('utf-8')).hexdigest()
