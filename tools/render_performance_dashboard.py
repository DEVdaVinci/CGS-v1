"""Render captured CGS performance log lines as an offline HTML report."""

import argparse
import json
from pathlib import Path
import sys


def read_events(lines):
    events = {}
    for line in lines:
        _, marker, payload = line.partition("CGS_PERF {")
        if not marker:
            continue
        try:
            event = json.loads("{" + payload)
        except json.JSONDecodeError:
            continue
        if event.get("schema") == 1 and isinstance(event.get("id"), str):
            events[event["id"]] = event
    return events.values()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="*", type=Path, help="Log files. With no files, read standard input.")
    parser.add_argument("-o", "--output", type=Path, default=Path("performance-dashboard.html"))
    args = parser.parse_args()
    if args.logs:
        events = {}
        for path in args.logs:
            with path.open(encoding="utf-8-sig", errors="replace") as stream:
                events.update((event["id"], event) for event in read_events(stream))
        rows = list(events.values())
    else:
        rows = list(read_events(sys.stdin))
    # Escape the HTML script delimiter even when an environment label contains it.
    data = json.dumps(rows, ensure_ascii=True).replace("<", "\\u003c")
    template = Path(__file__).with_name("performance_dashboard.html").read_text(encoding="utf-8")
    args.output.write_text(template.replace("/* CGS_PERFORMANCE_EVENTS */[]", data, 1), encoding="utf-8")
    print(f"{args.output.resolve()} ({len(rows)} performance events)")


if __name__ == "__main__":
    main()
