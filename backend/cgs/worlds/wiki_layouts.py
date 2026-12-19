from django.conf import settings
from django.db.models import Q

from .models import WikiConnection, WikiEvent, WikiLayout, WikiLayoutFrame, WikiSubjectPosition
from .wiki import at_tick, check_interval, entry_for, reject
from .wiki_candidate_ids import candidate_id
from .wiki_schema import MAX_CLOCK


def _frame_at(layout, tick):
    return layout.frames.filter(from_tick__lte=tick).order_by("-from_tick").first()


def _require_layout(wiki, place_id):
    place = entry_for(wiki, place_id, "place")
    layout = WikiLayout.objects.filter(place=place).first()
    if layout is None:
        reject("MISSING_LAYOUT", "Give this place a measured layout first.")
    return layout


def _require_name(value):
    name = value.strip()
    if not name:
        reject("MISSING_NAME", "Enter a name.")
    return name


def _check_frame(bounds, points):
    right = bounds["left_cm"] + bounds["width_cm"]
    bottom = bounds["top_cm"] + bounds["height_cm"]
    if right > MAX_CLOCK or bottom > MAX_CLOCK:
        reject("LAYOUT_BOUNDS", "Keep the layout dimensions within the supported coordinate range.")
    for point in points:
        if not (bounds["left_cm"] <= point["x_cm"] <= right and bounds["top_cm"] <= point["y_cm"] <= bottom):
            reject("WAYPOINT_BOUNDS", f"{point['name']} must lie within this layout's bounds.")


def save_layout(wiki, command):
    place = entry_for(wiki, command["place_id"], "place")
    tick = command["from_tick"]
    layout, _ = WikiLayout.objects.get_or_create(place=place)
    previous = _frame_at(layout, tick)
    points = previous.points if previous else []
    bounds = {field: command[field] for field in ("left_cm", "top_cm", "width_cm", "height_cm")}
    _check_frame(bounds, points)
    WikiLayoutFrame.objects.update_or_create(
        layout=layout, from_tick=tick,
        defaults={"name": _require_name(command["name"]), "points": points, **bounds},
    )
    return layout.pk, set()


def save_waypoint(wiki, command):
    layout = _require_layout(wiki, command["place_id"])
    tick = command["from_tick"]
    previous = _frame_at(layout, tick)
    if previous is None:
        reject("MISSING_LAYOUT", "Give this place a measured layout at the selected time first.")
    points = previous.points.copy()
    point_id = command.get("point_id")
    position = len(points)
    if point_id:
        for index, point in enumerate(points):
            if point["id"] == point_id:
                position = index
                break
        else:
            reject("UNKNOWN_WAYPOINT", "Choose a waypoint on the selected layout.")
    point_id = point_id or str(candidate_id("wiki_layout_waypoint"))
    points[position:position + 1] = [{
        "id": point_id, "name": _require_name(command["name"]), "x_cm": command["x_cm"], "y_cm": command["y_cm"],
    }]
    bounds = {key: getattr(previous, key) for key in ("left_cm", "top_cm", "width_cm", "height_cm")}
    _check_frame(bounds, points)
    WikiLayoutFrame.objects.update_or_create(
        layout=layout, from_tick=tick, defaults={"name": previous.name, "points": points, **bounds},
    )
    return point_id, set()


def measured_point(layout, identity, tick):
    frame = _frame_at(layout, tick)
    if frame is None:
        return None
    point = next((p for p in frame.points if p["id"] == str(identity)), None)
    if point is None:
        return None
    return {**point, "layout_id": str(layout.pk), "place_id": str(layout.place_id),
            "from_tick": frame.from_tick, "unit": "cm",
            **{key: getattr(frame, key) for key in ("left_cm", "top_cm", "width_cm", "height_cm")}}


def record_position(wiki, command):
    from .wiki_action_composition import WorkingFrame
    from .wiki_fixed_temporal import slot_has_history
    if not settings.WIKI_POSITION_WRITES:
        reject("POSITION_UNAVAILABLE", "Enable the compatible position reader before recording positions.")
    tick = command["tick"]
    subject = entry_for(wiki, command["subject_id"])
    source = entry_for(wiki, command["source_id"], "source")
    layout = _require_layout(wiki, command["place_id"])
    point = measured_point(layout, command["point_id"], tick)
    if point is None:
        reject("INACTIVE_WAYPOINT", "Choose a measured waypoint present at this time.")
    occurrence = None
    if "occurrence_id" in command:
        occurrence = WikiEvent.objects.filter(wiki=wiki, pk=command["occurrence_id"], tick=tick,
            date_precision=WikiEvent.Precision.EXACT).exclude(node_kind=WikiEvent.Kind.GROUP).first()
        if occurrence is None:
            reject("POSITION_OCCURRENCE", "Choose an exact occurrence at the observation time.")
    if slot_has_history(wiki, subject, "located_in", None, tick=tick):
        reject("POSITION_LOCATION", "Resolve the subject's location history first.")
    values, sources, _ = WorkingFrame(wiki, {}, tick).read(
        {"id": str(subject.pk), "kind": subject.kind}, "located_in", None)
    if len(values) != 1 or values[0].get("ref", {}).get("id") != str(layout.place_id):
        reject("POSITION_LOCATION", "Choose the subject's confirmed place at this time.")
    row = WikiSubjectPosition.objects.create(subject=subject, source=source, layout=layout, point=point["id"],
        tick=tick, occurrence=occurrence, source_edit=wiki.edit_counter + 1,
        evidence={"point": point, "location": sources})
    return row.pk, set()


def _position_occurrence_changed(position):
    event = position.occurrence
    return event is not None and (event.date_precision != WikiEvent.Precision.EXACT or event.tick != position.tick)


def traversal_snapshot(wiki, subject, connection, tick):
    if not settings.WIKI_POSITION_WRITES:
        return None
    route = at_tick(WikiConnection.objects.filter(pk=connection, from_layout__place__wiki=wiki,
        to_layout__place__wiki=wiki).select_related("from_layout", "to_layout"), tick).first()
    if route is None:
        return {"inactive": True}
    position = WikiSubjectPosition.objects.filter(subject_id=subject, subject__wiki=wiki, tick=tick,
        source_edit__lte=wiki.edit_counter).select_related("occurrence").order_by("-source_edit").first()
    occurrence_changed = position is not None and _position_occurrence_changed(position)
    return {"from": measured_point(route.from_layout, route.from_point, tick),
            "to": measured_point(route.to_layout, route.to_point, tick),
            "from_tick": route.from_tick, "until_tick": route.until_tick, "bidirectional": route.bidirectional,
            "length_cm": route.length_cm, "name": route.name,
            "position_occurrence_changed": occurrence_changed,
            "position": None if position is None or occurrence_changed else {"id": str(position.pk), "source": str(position.source_id),
                "occurrence": str(position.occurrence_id) if position.occurrence_id else None, **position.evidence}}


def position_authoring(entry, tick, values):
    from .wiki_fixed_temporal import slot_has_history
    places = [row["value"] for row in values if row["field"] == "located_in" and row["state"] == "value"]
    frame = None
    if len(places) == 1 and not slot_has_history(entry.wiki, entry, "located_in", None, tick=tick):
        frame = WikiLayoutFrame.objects.filter(layout__place_id=places[0], layout__place__wiki_id=entry.wiki_id,
            from_tick__lte=tick).select_related("layout").order_by("-from_tick").first()
    rows = entry.waypoint_positions.filter(tick=tick).select_related("occurrence").order_by("-source_edit")
    return {"frame": _describe_frame(frame) if frame else None,
            "records": [{"id": str(row.pk), "source": str(row.source_id), "point": row.evidence["point"],
                         "occurrence": str(row.occurrence_id) if row.occurrence_id else None,
                         "occurrence_changed": _position_occurrence_changed(row), "edit": row.source_edit} for row in rows]}


def route_choices(entry):
    routes = WikiConnection.objects.filter(from_layout__place__wiki_id=entry.wiki_id,
        to_layout__place__wiki_id=entry.wiki_id).select_related("from_layout", "to_layout")
    return [{"id": str(row.pk), "name": row.name, "from_place": str(row.from_layout.place_id),
             "to_place": str(row.to_layout.place_id), "from_tick": row.from_tick, "until_tick": row.until_tick,
             "bidirectional": row.bidirectional} for row in routes.order_by("name", "id")]


def _check_endpoint(layout, point_id, start, end):
    first = _frame_at(layout, start)
    subsequent = layout.frames.filter(from_tick__gt=start).order_by("from_tick")
    if end is not None:
        subsequent = subsequent.filter(from_tick__lt=end)
    if first is None or any(
        not any(str(point_id) == point["id"] for point in frame.points)
        for frame in [first, *subsequent]
    ):
        reject("INACTIVE_WAYPOINT", "Choose endpoints present throughout the connection's effective dates.")


def save_connection(wiki, command):
    start, end = command["from_tick"], command["until_tick"]
    check_interval(start, end)
    first, last = _require_layout(wiki, command["from_place"]), _require_layout(wiki, command["to_place"])
    from_point, to_point = command["from_point"], command["to_point"]
    if first.pk == last.pk and from_point == to_point:
        reject("SAME_WAYPOINT", "A connection must join different waypoints.")
    _check_endpoint(first, from_point, start, end)
    _check_endpoint(last, to_point, start, end)
    connection = WikiConnection()
    if "connection_id" in command:
        connection = WikiConnection.objects.filter(from_layout__place__wiki=wiki, pk=command["connection_id"]).first()
        if connection is None:
            reject("INVALID_CONNECTION", "Choose a connection in this world.")
    connection.from_layout, connection.to_layout = first, last
    connection.from_point, connection.to_point = from_point, to_point
    connection.from_tick, connection.until_tick = start, end
    connection.name, connection.description, connection.source = _require_name(command["name"]), command["description"], command["source"]
    connection.bidirectional, connection.length_cm = command["bidirectional"], command["length_cm"]
    connection.save()
    return connection.pk, set()


def _describe_frame(frame):
    return {
        "id": str(frame.layout_id), "place_id": str(frame.layout.place_id), "name": frame.name,
        "from_tick": frame.from_tick, "left_cm": frame.left_cm, "top_cm": frame.top_cm,
        "width_cm": frame.width_cm, "height_cm": frame.height_cm, "points": frame.points,
    }


def place_layout(entry, at):
    frames = WikiLayoutFrame.objects.filter(layout__place__wiki_id=entry.wiki_id, from_tick__lte=at)
    available = [_describe_frame(frame) for frame in frames.select_related("layout").order_by("layout_id", "-from_tick").distinct("layout_id")]
    layout = next((item for item in available if item["place_id"] == str(entry.pk)), None)
    connections = []
    if layout is not None:
        routes = at_tick(WikiConnection.objects.filter(
            Q(from_layout_id=layout["id"]) | Q(to_layout_id=layout["id"]),
            from_layout__place__wiki_id=entry.wiki_id,
        ).select_related("from_layout", "to_layout"), at)
        for route in routes.order_by("name", "id"):
            connections.append({
                "id": str(route.pk), "name": route.name, "description": route.description, "source": route.source,
                "from_place": str(route.from_layout.place_id), "to_place": str(route.to_layout.place_id),
                "from_point": str(route.from_point), "to_point": str(route.to_point),
                "from_tick": route.from_tick, "until_tick": route.until_tick, "bidirectional": route.bidirectional,
                "length_cm": route.length_cm,
            })
    return {"frame": layout, "available": available, "connections": connections}
