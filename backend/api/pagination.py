"""
Shared query-parameter parsing for list endpoints (backend/api/).

Bounding limit prevents a client from requesting an unreasonably large
result set (e.g. the entire events table) in one request.
"""

from api.responses import error

DEFAULT_LIMIT = 20
MAX_LIMIT = 100


def parse_pagination(args):
    """
    Parse and validate 'page'/'limit' query parameters.

    Returns (page, limit, error_response). error_response is None on
    success; on failure page/limit are None and error_response is a
    ready-to-return Flask response tuple.
    """
    try:
        page = int(args.get("page", "1"))
        limit = int(args.get("limit", str(DEFAULT_LIMIT)))
    except (TypeError, ValueError):
        return None, None, error("INVALID_PARAMETER", "page and limit must be integers.", 400)

    if page < 1:
        return None, None, error("INVALID_PARAMETER", "page must be a positive integer.", 400)
    if limit < 1 or limit > MAX_LIMIT:
        return None, None, error(
            "INVALID_PARAMETER", f"limit must be between 1 and {MAX_LIMIT}.", 400
        )

    return page, limit, None
