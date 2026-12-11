import os
import re
from urllib.parse import urlparse


def parse_bms_url(url: str) -> tuple[str | None, str | None]:
    """
    Extracts (region, event_code) from BookMyShow URLs, supporting both:
      - https://in.bookmyshow.com/events/<slug>/<event_code>
      - https://in.bookmyshow.com/<region>/events/<slug>/<event_code>
      - https://in.bookmyshow.com/<region>/movies/<slug>/<event_code>
    and both classic (ET00123456) and newer lowercase alphanumeric (et5s4zc8ye) codes.
    """
    if not url:
        return None, None

    parsed = urlparse(url.strip())
    parts = [p for p in parsed.path.split("/") if p]

    # Find the event/movie code at the end (e.g., ET00123456 or et5s4zc8ye)
    event_code = None
    for part in reversed(parts):
        if re.fullmatch(r"et[a-z0-9]+", part, re.IGNORECASE):
            event_code = part
            break

    # Extract region if present before 'events'/'movies', otherwise fall back to env/default
    region = None
    for idx, part in enumerate(parts):
        if part.lower() in {"events", "movies", "sports", "plays", "activities"}:
            if idx > 0:
                region = parts[idx - 1].lower()
            break

    if not region:
        region = os.getenv("BMS_REGION", "bengaluru").strip().lower()

    return region, event_code
