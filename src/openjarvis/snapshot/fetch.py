"""Read the calendar and unread inbox for the snapshot (blocking calls)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from openjarvis.prompt.time_context import resolve_timezone
from openjarvis.snapshot.clean import clean_text, sender_label
from openjarvis.snapshot.model import (
    CalendarData,
    EmailHeader,
    InboxData,
    NotConnected,
)

# Most events one calendar listing returns; a snapshot this full may be
# missing events, so tool calls then go to Google.
CALENDAR_PAGE = 250


def calendar_window(now: datetime) -> tuple[datetime, datetime]:
    """Today 00:00 up to the Monday after next 00:00 (local wall-clock)."""
    wall = now.replace(tzinfo=None)
    midnight = wall.replace(hour=0, minute=0, second=0, microsecond=0)
    monday = midnight - timedelta(days=wall.weekday())
    return midnight.astimezone(), (monday + timedelta(days=14)).astimezone()


def fetch_calendar(now: datetime) -> CalendarData:
    from openjarvis.connectors.gcalendar import GCalendarConnector
    from openjarvis.tools.google_live import CalendarListEventsTool, _rfc3339

    connector = GCalendarConnector()
    if not connector.is_connected():
        raise NotConnected("gcalendar")
    start, end = calendar_window(now)
    events = CalendarListEventsTool()._events(
        connector,
        "",
        time_min=_rfc3339(start),
        time_max=_rfc3339(end),
        max_results=CALENDAR_PAGE,
    )
    wall = now.replace(tzinfo=None)
    return CalendarData(
        events=events,
        first_day=wall.date(),
        last_day=(end.replace(tzinfo=None) - timedelta(days=1)).date(),
    )


def fetch_inbox(max_unread: int) -> InboxData:
    from openjarvis.connectors.gmail import (
        GmailConnector,
        _gmail_api_get_message_metadata,
        _gmail_api_label,
        _gmail_api_list_messages,
        gmail_retry_budget,
    )
    from openjarvis.connectors.google_auth import call_with_refresh

    connector = GmailConnector()
    if not connector.is_connected():
        raise NotConnected("gmail")
    path = connector._credentials_path
    _name, zone = resolve_timezone()
    newest = []
    messages = []
    with gmail_retry_budget(0):  # a snapshot never waits out a rate limit
        label = call_with_refresh(_gmail_api_label, path, "INBOX")
        listing = call_with_refresh(
            _gmail_api_list_messages,
            path,
            query='is:unread label:"INBOX"',
            max_results=max_unread,
        )
        refs = (listing.get("messages") or [])[:max_unread]
        for ref in refs:
            msg = call_with_refresh(_gmail_api_get_message_metadata, path, ref["id"])
            messages.append(msg)
            headers = {
                h.get("name", "").lower(): h.get("value", "")
                for h in msg.get("payload", {}).get("headers", [])
            }
            try:
                millis = int(msg["internalDate"])
            except (KeyError, TypeError, ValueError):
                continue  # no usable received time: skip rather than show 1970
            received = datetime.fromtimestamp(
                millis / 1000, tz=timezone.utc
            ).astimezone(zone)
            newest.append(
                EmailHeader(
                    received=received,
                    sender=sender_label(headers.get("from", "")),
                    subject=clean_text(headers.get("subject", "") or "(no subject)"),
                )
            )
    return InboxData(
        unread_total=int(label.get("messagesUnread", 0)),
        newest=newest,
        messages=messages,
        listed_all=len(refs) < max_unread and not listing.get("nextPageToken"),
    )
