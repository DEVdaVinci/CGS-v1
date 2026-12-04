"""Joint placements from taught ordering and captured report dates, never canon dates."""
from copy import deepcopy

from django.db.models import Q

from .models import WikiEventReport
from .wiki_artifact_knowledge import public_artifact
from .wiki_authority import AuthorityProfileExceeded
from .wiki_authority_definitions import issued_tick
from .wiki_expressions import InvalidExpression
from .wiki_rule_wire import actor_validator
from .wiki_temporal import ZERO, SharedPlacement, UpperBound
from .wiki_temporal_expressions import _point
from .wiki_temporal_knowledge import TEMPORAL_LESSON_PROFILE, _disclosure_refs
from .wiki_work_budget import charge_nodes


def eligible_date_reports(actor, request):
    rows = WikiEventReport.objects.filter(observer=actor, event__wiki_id=actor.wiki_id,
        author_only=False, learned_at__lte=request["learned_by"])
    if request.get("_captured_at"):
        rows = rows.filter(created_at__lte=request["_captured_at"])
    return rows


class TaughtAuthorityPositions:
    def __init__(self, actor, request, lessons, captured, artifacts, entries, known):
        self.actor, self.request, self.lessons = actor, request, lessons
        self.captured, self.artifacts, self.entries, self.known = captured, artifacts, entries, known
        self.packets, self.reports = {}, {}
        self.values = {}

    def capture(self, row):
        identity = str(row.pk)
        if identity in self.packets:
            return self.packets[identity]
        public = public_artifact(row, self.known)
        core = {key: public.get(key) for key in ("kind", "profile", "assessment", "orders", "coverages", "occurrences")}
        if public.get("supersedes"):
            core["supersedes"] = public["supersedes"]
        if not actor_validator("TemporalLesson").is_valid(core) or not set(_disclosure_refs(core)) <= set(row.public_refs):
            raise InvalidExpression("Retain the compatible captured temporal lesson.")
        if len(self.artifacts) >= 512:
            raise AuthorityProfileExceeded("The taught authority evidence exceeds its 512-artifact profile.")
        self.known.update(row.public_refs)
        self.entries.update(row.public_refs)
        self.packets[identity] = public
        self.captured.append(public)
        self.artifacts.add(identity)
        return public

    def positions(self, records, *, world_law=False):
        events, ticks = set(), {self.request["tick"]}
        for record in records:
            definition = record["definition"]
            events.update(term["event"] for term in definition["effective"]["terms"] if term["kind"] == "relative")
            metadata = definition["expression"].get("bindings", {})
            issued = metadata.get("issued_at") if definition["purpose"] == "instrument" else (
                metadata.get("adopted_at") if world_law else None)
            if issued is not None:
                query = issued_tick(issued)
                if isinstance(query, dict):
                    events.add(query["id"])
                else:
                    ticks.add(query)
        if not events:
            return None
        processed, orders = set(), {}
        while events - processed:
            batch = sorted(events - processed)
            processed.update(batch)
            scope = Q()
            for event in batch:
                scope |= Q(snapshot__occurrences__contains=[{"id": event}])
            rows = list(self.lessons.filter(format_version=4, snapshot__profile=TEMPORAL_LESSON_PROFILE).exclude(
                pk__in=self.packets).filter(scope).order_by("id")[:513 - len(self.artifacts)])
            if len(rows) + len(self.artifacts) > 512:
                raise AuthorityProfileExceeded("The taught authority temporal inventory exceeds its 512-artifact profile.")
            for row in rows:
                charge_nodes()
                packet = self.capture(row)
                events.update(event["id"] for event in packet["occurrences"])
                for order in packet["orders"]:
                    orders.setdefault((order["before_id"], order["after_id"]), set()).add(str(row.pk))
            if len(events) + len(ticks) > 128:
                raise AuthorityProfileExceeded("The taught authority placement exceeds its 128-point profile.")
        reports = list(eligible_date_reports(self.actor, self.request).filter(event_id__in=sorted(events)).filter(
            Q(reported_tick__isnull=False) | Q(earliest_tick__isnull=False)).order_by("id").values(
                "id", "event_id", "reported_tick", "earliest_tick", "latest_tick", "learned_at")[:513])
        if len(reports) > 512:
            raise AuthorityProfileExceeded("The taught authority placement exceeds its 512-report profile.")
        points = events | {_point({"kind": "tick", "tick": tick}) for tick in ticks}
        constraints = []
        for tick in sorted(ticks):
            point = _point({"kind": "tick", "tick": tick})
            constraints.extend((UpperBound(point, ZERO, tick), UpperBound(ZERO, point, -tick)))
        for (before, after), evidence in sorted(orders.items()):
            if len(evidence) > 32:
                raise AuthorityProfileExceeded("The taught ordering exceeds its 32-source-per-constraint profile.")
            constraints.append(UpperBound(before, after, -1, tuple(sorted(evidence))))
        for row in reports:
            identity, event = str(row["id"]), str(row["event_id"])
            public = {**row, "id": identity, "event_id": event}
            self.reports[identity] = public
            lower = row["reported_tick"] if row["reported_tick"] is not None else row["earliest_tick"]
            upper = row["reported_tick"] if row["reported_tick"] is not None else row["latest_tick"]
            constraints.extend((UpperBound(event, ZERO, upper, (identity,)), UpperBound(ZERO, event, -lower, (identity,))))
        if len(constraints) > 1024:
            raise AuthorityProfileExceeded("The taught authority placement exceeds its 1024-constraint profile.")
        graph = SharedPlacement(points, constraints)
        return [{"query": {"kind": "tick", "tick": self.request["tick"]}, "graph": graph.snapshot()}]

    def read_occurrence(self, pending):
        from .wiki_actor_temporal import disclosed_temporal_state
        question = {"subject": pending.subject, "field": pending.field,
            "qualifier_id": pending.qualifier["id"] if pending.qualifier else None,
            "member_value": pending.member, "query": pending.tick}
        packets = [packet for packet in self.packets.values() if packet["assessment"]["member_value"] == pending.member]
        answer = disclosed_temporal_state(packets, question)
        value = answer["value"] if answer["state"] == "value" else {
            "kind": "unknown", "reason": "Required permitted temporal evidence is unresolved."}
        for packet in answer["lessons"]:
            self.values[packet["id"]] = {"id": packet["id"], "kind": "artifact_observation",
                "value": deepcopy(value), "query": deepcopy(pending.tick), "learned_at": packet["learned_at"]}
        return [value], answer["evidence"], {"entry": pending.subject["id"], "field": pending.field,
            "query": pending.tick, "evidence": [item["id"] for item in answer["evidence"]], "temporal": True}
