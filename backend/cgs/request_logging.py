import logging
import re


REPAIR_QUERY = re.compile(r"^(\S+ /api/v1/worlds/[^/\s?]+/wiki/(?:grant|retention)-evaluations/[^/\s?]+/repairs)\?[^\s]*(\s+HTTP/\S+)$")


class RedactRepairQuery(logging.Filter):
    def filter(self, record):
        # Django passes the request line as the first unformatted argument.
        args = record.args
        if isinstance(args, tuple) and args and isinstance(args[0], str):
            safe = REPAIR_QUERY.sub(r"\1?redacted\2", args[0])
            record.args = (safe, *args[1:])
        return True
