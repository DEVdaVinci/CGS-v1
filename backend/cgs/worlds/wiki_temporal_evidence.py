"""Bounded SQL projections of immutable temporal case artifacts."""
from django.db.models import Func, JSONField


class RegionPage(Func):
    template = "(SELECT COALESCE(jsonb_agg(item ORDER BY ord),'[]'::jsonb) FROM jsonb_array_elements(%(expressions)s) WITH ORDINALITY AS page(item,ord) WHERE ord > %(offset)d AND ord <= %(end)d)"
    output_field = JSONField()


class CapturedEvents(Func):
    template = "(SELECT COALESCE(jsonb_agg(DISTINCT item),'[]'::jsonb) FROM jsonb_path_query(%(expressions)s,'$.**.captures[*].events[*]') AS found(item))"
    output_field = JSONField()


class CapturedAuthorityEvents(Func):
    template = "(SELECT COALESCE(jsonb_agg(DISTINCT item),'[]'::jsonb) FROM jsonb_path_query(%(expressions)s,'$.**.events[*]') AS found(item))"
    output_field = JSONField()
