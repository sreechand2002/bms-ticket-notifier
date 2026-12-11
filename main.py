import json
import os
import re
from pathlib import Path
from bs4 import BeautifulSoup
from curl_cffi import requests

STATE_FILE = Path("bms_state.json")


def sanitize_url(raw_url: str) -> str:
    """Strips accidental Markdown links, brackets, quotes, and whitespace."""
    url = raw_url.strip().strip("<>\"'")
    # Handle accidental Markdown link format: [https://...](https://...)
    md_match = re.match(r"^\[([^\]]+)\]\(([^)]+)\)$", url)
    if md_match:
        url = md_match.group(2).strip()
    url = url.strip("[]()<>\"' \t\r\n")
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"Invalid BMS_URL format: {url!r}")
    return url


def fetch_event_state(url: str) -> dict:
    clean_url = sanitize_url(url)
    proxy = os.getenv("BMS_PROXY", "").strip()
    proxies = {"http": proxy, "https": proxy} if proxy else None

    resp = requests.get(
        clean_url,
        impersonate="chrome",
        proxies=proxies,
        timeout=30,
    )
    resp.raise_for_status()
    html = resp.text

    if "Just a moment..." in html or "Enable JavaScript and cookies to continue" in html:
        raise RuntimeError("Blocked by Cloudflare challenge")

    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.string.strip() if soup.title and soup.title.string else clean_url

    # Extract embedded Next.js / initial state JSON if present
    page_data = {}
    next_data = soup.find("script", id="__NEXT_DATA__")
    if next_data and next_data.string:
        try:
            page_data = json.loads(next_data.string)
        except json.JSONDecodeError:
            pass

    # Extract visible CTA / booking status text (e.g., Book, Coming Soon, Sold Out, Register)
    cta_texts = []
    for el in soup.find_all(["button", "a"]):
        txt = " ".join(el.get_text(strip=True).split())
        if txt and any(
            k in txt.lower()
            for k in ["book", "coming soon", "sold out", "notify", "register", "buy", "tickets"]
        ):
            if txt not in cta_texts:
                cta_texts.append(txt)

    # Extract price / date / venue snippets from JSON-LD if available
    ld_events = []
    for script in soup.find_all("script", type="application/ld+json"):
        if not script.string:
            continue
        try:
            parsed = json.loads(script.string)
            items = parsed if isinstance(parsed, list) else [parsed]
            for item in items:
                if isinstance(item, dict) and item.get("@type") in {"Event", "MusicEvent"}:
                    ld_events.append(
                        {
                            "name": item.get("name"),
                            "startDate": item.get("startDate"),
                            "location": item.get("location", {}).get("name")
                            if isinstance(item.get("location"), dict)
                            else item.get("location"),
                            "offers": item.get("offers"),
                        }
                    )
        except json.JSONDecodeError:
            continue

    # Detect sold-out vs open status
    body_text = soup.get_text(" ", strip=True)
    is_sold_out = bool(re.search(r"\bsold\s*out\b", body_text, re.IGNORECASE))
    is_coming_soon = bool(re.search(r"\bcoming\s*soon\b", body_text, re.IGNORECASE))
    can_book = any(re.search(r"\b(book|buy)\b", c, re.IGNORECASE) for c in cta_texts)

    if can_book and not is_sold_out:
        status = "AVAILABLE"
    elif is_sold_out:
        status = "SOLD_OUT"
    elif is_coming_soon:
        status = "COMING_SOON"
    else:
        status = "UNKNOWN"

    return {
        "url": clean_url,
        "title": title,
        "status": status,
        "cta_buttons": cta_texts[:10],
        "event_meta": ld_events,
        "has_next_data": bool(page_data),
    }


def send_email(subject: str, html_body: str) -> None:
    api_key = os.environ["RESEND_API_KEY"]
    to_email = os.environ["RESEND_TO_EMAIL"]
    from_email = os.getenv("RESEND_FROM_EMAIL", "onboarding@resend.dev")

    resp = requests.post(
        "https://api.resend.com/emails",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "from": from_email,
            "to": [to_email],
            "subject": subject,
            "html": html_body,
        },
        timeout=20,
    )
    resp.raise_for_status()
    print(f"Email sent to {to_email}: {resp.json().get('id')}")


def main() -> None:
    raw_url = os.environ.get("BMS_URL", "")
    if not raw_url.strip():
        raise SystemExit("❌ BMS_URL is missing.")

    bms_url = sanitize_url(raw_url)
    print(f"Checking event URL: {bms_url}")

    current = fetch_event_state(bms_url)
    print(f"Title: {current['title']}")
    print(f"Detected status: {current['status']} | CTAs: {current['cta_buttons']}")

    previous = {}
    if STATE_FILE.exists():
        try:
            previous = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            previous = {}

    # Ignore legacy movie-showtime state files from upstream repo
    if "shows" in previous and "url" not in previous:
        previous = {}

    prev_status = previous.get("status")
    prev_ctas = previous.get("cta_buttons")

    if not previous:
        print("First run for this event — saving baseline state and sending confirmation email.")
        send_email(
            subject=f"[BMS Monitor] Tracking started: {current['title']}",
            html_body=(
                f"<p>Now monitoring <strong>{current['title']}</strong>.</p>"
                f"<p><strong>Current Status:</strong> {current['status']}</p>"
                f"<p><strong>Buttons detected:</strong> {', '.join(current['cta_buttons']) or 'None'}</p>"
                f"<p><a href='{bms_url}'>Open on BookMyShow</a></p>"
            ),
        )
    elif current["status"] != prev_status or current["cta_buttons"] != prev_ctas:
        print(f"Change detected: {prev_status} -> {current['status']}")
        send_email(
            subject=f"[BMS Alert] {current['status']}: {current['title']}",
            html_body=(
                f"<p>Ticket status changed for <strong>{current['title']}</strong>!</p>"
                f"<p><strong>Previous:</strong> {prev_status} ({prev_ctas})</p>"
                f"<p><strong>Current:</strong> {current['status']} ({current['cta_buttons']})</p>"
                f"<p><a href='{bms_url}'>Book Now on BookMyShow</a></p>"
            ),
        )
    else:
        print("No change in ticket availability.")

    STATE_FILE.write_text(json.dumps(current, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
