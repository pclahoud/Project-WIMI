"""One-way iCalendar export of planned and past study sessions (#778).

Qt-free and stdlib-only: ``requirements-prod.txt`` is pinned and
``check_build_env.py`` refuses drift, and ``zoneinfo`` has no data on Windows
without ``tzdata``, so there is no ``TZID`` anywhere in the output: a time is
either a UTC instant or, for an open-ended weekly series, floating.

Owner decision 11 (2026-10-12): **timed events are UTC instants** (``...Z``),
converted from the plan's local date and ``HH:MM`` through the zone the
caller supplies, except an open-ended weekly series, which is floating local
time (owner, 2026-11-17, #1052). An untimed plan is an all-day event (``VALUE=DATE``,
exclusive ``DTEND``), which needs no zone at all.

**The zone must carry DST rules, never today's offset (#1052).** Until #1052
the default was ``datetime.now().astimezone().tzinfo``, a *fixed* offset, so
a summer plan exported in winter was an hour off and no series was ever seen
to cross a DST change. :func:`local_zone` reads the OS zone: ``TZ``, then
``/etc/localtime`` (Linux, macOS), and otherwise a ``tzinfo`` that asks the
C library (``mktime``) per instant, which honours DST on Windows without
``tzdata``.

RFC 5545 rules this module implements, each pinned by a test:

- CRLF line endings; folding at 75 **octets**, backing off so a multibyte
  UTF-8 sequence is never split; the continuation space counts toward the
  next line's 75.
- TEXT escaping of ``\\``, ``;``, ``,`` and newlines; other control
  characters are dropped.
- ``DTSTAMP`` is UTC and injected by the caller, so a test can assert bytes.
- ``PRODID`` carries ``APP_VERSION`` imported, never retyped.
- A weekly series exports as one ``VEVENT`` with ``RRULE`` plus ``EXDATE``
  for skipped dates, and the rule is written so an RFC 5545 client expands
  it to exactly WIMI's occurrences (#1052):

  - ``DTSTART`` is WIMI's **first occurrence**, never the series start: a
    client counts ``DTSTART`` as an instance whether or not ``BYDAY`` names
    its weekday, so a Wednesday start with ``BYDAY=MO`` would gain an extra
    Wednesday and shift ``COUNT``.
  - An all-day series keeps ``UNTIL`` as a DATE, beside a DATE ``DTSTART``.
  - A timed series' ``DTSTART`` is UTC, so its ``BYDAY`` is moved to the UTC
    weekday (21:00 Monday in New York is 02:00 Tuesday UTC) and its
    ``UNTIL`` becomes the UTC instant of the last occurrence: RFC 5545 says
    ``UNTIL`` takes ``DTSTART``'s value type.
  - A **bounded** timed series is **enumerated**, one event per occurrence
    with UID ``<uid>-YYYYMMDD``, whenever a UTC rule could not reproduce
    it: its occurrences do not all share one UTC offset (a DST change
    inside the series, decision 11: a UTC rule would drift the wall-clock
    hour), or the UTC shift moves the day and ``INTERVAL`` is above 1 (the
    client's week boundary would no longer be WIMI's).
  - An **open-ended** timed series (no ``UNTIL``, no ``COUNT``) is ONE rule
    in **floating local time** (owner, 2026-11-17, on #1052: *"Repeating,
    local time."*): ``DTSTART``, ``DTEND`` and every ``EXDATE`` are local
    date-times with no ``Z`` and no ``TZID`` (RFC 5545 3.3.5 form 1), and
    ``BYDAY`` is the local weekdays, as stored. A floating time is the same
    wall-clock hour on every date, so the series keeps its hour across every
    DST change and never runs out. The accepted cost: a calendar app set to
    another zone draws it at the wrong hour. Until then it was enumerated
    up to the end of the export range and stopped there (PR #1060).

  The caller supplies ``occurrences``; for a bounded series that is the
  whole series, so the offset check sees every instance the rule produces.
  For an open-ended one only its first date is read.
- Never ``ORGANIZER`` or ``ATTENDEE``: no e-mail address ever enters the
  output.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import time as _time
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Iterable, List, Optional, Sequence

from app import APP_VERSION

MAX_OCTETS = 75
CRLF = "\r\n"


@dataclass(frozen=True)
class IcsEvent:
    """One exportable thing. ``start_time`` None means all-day. ``rrule`` is
    the canonical weekly rule text from ``_calendar_recurrence`` or None.
    ``occurrences`` lists the dates the series expands to, supplied by the
    caller so this module needs no recurrence logic of its own: the whole
    series when the rule is bounded, the export range otherwise. It is read
    only when ``rrule`` is set; its first date becomes ``DTSTART``."""
    uid: str
    summary: str
    day: date
    start_time: Optional[time] = None
    duration_minutes: Optional[int] = None
    description: Optional[str] = None
    categories: Sequence[str] = ()
    rrule: Optional[str] = None
    exdates: Sequence[date] = ()
    occurrences: Sequence[date] = ()
    last_modified: Optional[datetime] = None
    sequence: int = 0


def escape_text(value: str) -> str:
    out = []
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == ";":
            out.append("\\;")
        elif ch == ",":
            out.append("\\,")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            continue
        elif ord(ch) < 0x20 or ch == "\x7f":
            continue
        else:
            out.append(ch)
    return "".join(out)


def fold_line(line: str) -> List[str]:
    """Split one content line into physical lines of at most 75 octets each,
    never inside a UTF-8 sequence. Continuation lines start with a space,
    which counts toward their 75."""
    data = line.encode("utf-8")
    if len(data) <= MAX_OCTETS:
        return [line]
    parts: List[str] = []
    first = True
    while data:
        budget = MAX_OCTETS if first else MAX_OCTETS - 1
        if len(data) <= budget:
            chunk, data = data, b""
        else:
            cut = budget
            while cut > 0 and (data[cut] & 0xC0) == 0x80:
                cut -= 1
            chunk, data = data[:cut], data[cut:]
        parts.append(("" if first else " ") + chunk.decode("utf-8"))
        first = False
    return parts


class SystemLocalZone(tzinfo):
    """The operating system's local zone, asked of the C library per instant.

    ``mktime`` applies the OS's own DST rules, so this is right on Windows,
    where ``zoneinfo`` has no data. A wall-clock time that does not exist
    (the spring-forward hour) resolves however the C library resolves it.
    """

    def utcoffset(self, dt):
        naive = dt.replace(tzinfo=None)
        stamp = _time.mktime(naive.timetuple()[:8] + (-1,))
        local = datetime.fromtimestamp(stamp)
        utc = datetime.fromtimestamp(stamp, timezone.utc).replace(tzinfo=None)
        return local - utc

    def dst(self, dt):
        # The offset beyond the zone's standard one. Never None: the default
        # ``tzinfo.fromutc`` needs a value, so ``datetime.now(zone)`` and
        # ``astimezone(zone)`` would raise on Windows without it (found by
        # the Windows session on #1052).
        return self.utcoffset(dt) - timedelta(seconds=-_time.timezone)

    def fromutc(self, dt):
        # Exact, rather than the default's arithmetic on dst(): ask the C
        # library for the local wall time of this UTC instant.
        if dt.tzinfo is not self:
            raise ValueError("fromutc: dt.tzinfo is not self")
        stamp = dt.replace(tzinfo=timezone.utc).timestamp()
        return datetime.fromtimestamp(stamp).replace(
            tzinfo=self, fold=dt.fold)

    def tzname(self, dt):
        return "local"

    def __repr__(self):
        return "SystemLocalZone()"


def local_zone(*, environ=None, localtime_path: str = "/etc/localtime") -> tzinfo:
    """The OS zone **with its DST rules** (#1052), never today's fixed offset.

    ``TZ`` first, then ``/etc/localtime`` by name (the symlink's path below
    ``zoneinfo/``) or by content, then :class:`SystemLocalZone`.
    """
    try:
        from zoneinfo import ZoneInfo
    except ImportError:   # pragma: no cover - 3.9+ always has it
        return SystemLocalZone()
    env = os.environ if environ is None else environ
    name = (env.get("TZ") or "").strip().lstrip(":")
    if name:
        try:
            if os.path.isabs(name):
                with open(name, "rb") as fh:
                    return ZoneInfo.from_file(fh, key=name)
            return ZoneInfo(name)
        except Exception:
            pass
    try:
        if os.path.exists(localtime_path):
            real = os.path.realpath(localtime_path)
            marker = "zoneinfo" + os.sep
            if marker in real:
                try:
                    return ZoneInfo(real.split(marker, 1)[1])
                except Exception:
                    pass
            with open(localtime_path, "rb") as fh:
                return ZoneInfo.from_file(fh, key="localtime")
    except Exception:
        pass
    return SystemLocalZone()


_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


def _rule_parts(rrule: str) -> List[List[str]]:
    return [part.split("=", 1) for part in rrule.strip().rstrip(";").split(";") if "=" in part]


def _rule_is_bounded(rrule: str) -> bool:
    return any(name.upper() in ("UNTIL", "COUNT") for name, _ in _rule_parts(rrule))


def _rule_interval(rrule: str) -> int:
    for name, value in _rule_parts(rrule):
        if name.upper() == "INTERVAL":
            return int(value)
    return 1


def _utc_rrule(rrule: str, *, day_shift: int, last: datetime) -> str:
    """The rule as a client reading a UTC ``DTSTART`` must see it: ``BYDAY``
    moved by the UTC day shift, ``UNTIL`` the UTC instant of the last
    occurrence (RFC 5545: ``UNTIL`` has ``DTSTART``'s value type)."""
    out = []
    for name, value in _rule_parts(rrule):
        upper = name.upper()
        if upper == "BYDAY" and day_shift:
            days = sorted({(_WEEKDAYS.index(d.strip().upper()) + day_shift) % 7 for d in value.split(",")})
            value = ",".join(_WEEKDAYS[d] for d in days)
        elif upper == "UNTIL":
            value = _fmt_utc(last)
        out.append(f"{upper}={value}")
    return ";".join(out)


def _utc(day: date, at: time, zone: tzinfo) -> datetime:
    return datetime.combine(day, at).replace(tzinfo=zone).astimezone(timezone.utc)


def _fmt_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _fmt_floating(day: date, at: time) -> str:
    """A floating local date-time: no ``Z``, no ``TZID`` (RFC 5545 3.3.5)."""
    return datetime.combine(day, at).strftime("%Y%m%dT%H%M%S")


def _fmt_date(d: date) -> str:
    return d.strftime("%Y%m%d")


def _offsets_agree(days: Iterable[date], at: time, zone: tzinfo) -> bool:
    offsets = {datetime.combine(d, at).replace(tzinfo=zone).utcoffset() for d in days}
    return len(offsets) <= 1


def _event_lines(ev: IcsEvent, *, now: datetime, zone: tzinfo, uid: Optional[str] = None,
                 day: Optional[date] = None, rrule: Optional[str] = None,
                 exdates: Sequence[date] = (), floating: bool = False) -> List[str]:
    day = day or ev.day
    lines = ["BEGIN:VEVENT", f"UID:{uid or ev.uid}", f"DTSTAMP:{_fmt_utc(now)}"]
    if ev.start_time is None:
        lines.append(f"DTSTART;VALUE=DATE:{_fmt_date(day)}")
        lines.append(f"DTEND;VALUE=DATE:{_fmt_date(day + timedelta(days=1))}")
    elif floating:
        lines.append(f"DTSTART:{_fmt_floating(day, ev.start_time)}")
        if ev.duration_minutes:
            end = datetime.combine(day, ev.start_time) + timedelta(minutes=int(ev.duration_minutes))
            lines.append(f"DTEND:{end.strftime('%Y%m%dT%H%M%S')}")
    else:
        start = _utc(day, ev.start_time, zone)
        lines.append(f"DTSTART:{_fmt_utc(start)}")
        if ev.duration_minutes:
            lines.append(f"DURATION:PT{int(ev.duration_minutes)}M")
    if rrule:
        lines.append(f"RRULE:{rrule}")
        for ex in exdates:
            if ev.start_time is None:
                lines.append(f"EXDATE;VALUE=DATE:{_fmt_date(ex)}")
            elif floating:
                # RFC 5545: EXDATE takes DTSTART's value type, floating here.
                lines.append(f"EXDATE:{_fmt_floating(ex, ev.start_time)}")
            else:
                lines.append(f"EXDATE:{_fmt_utc(_utc(ex, ev.start_time, zone))}")
    lines.append(f"SUMMARY:{escape_text(ev.summary)}")
    if ev.description:
        lines.append(f"DESCRIPTION:{escape_text(ev.description)}")
    if ev.categories:
        lines.append("CATEGORIES:" + ",".join(escape_text(c) for c in ev.categories))
    if ev.last_modified is not None:
        lines.append(f"LAST-MODIFIED:{_fmt_utc(ev.last_modified)}")
    lines.append(f"SEQUENCE:{int(ev.sequence)}")
    lines.append("END:VEVENT")
    return lines


def build_ics(events: Sequence[IcsEvent], *, now: datetime, zone: Optional[tzinfo] = None,
              app_version: str = APP_VERSION) -> bytes:
    """The whole VCALENDAR as bytes, CRLF-terminated, folded, escaped.

    ``now`` must be timezone-aware (it becomes ``DTSTAMP``); ``zone`` is the
    local zone the plans' wall-clock times are read in, defaulting to
    :func:`local_zone` (the OS zone with its DST rules). Deterministic for
    fixed ``now`` and ``zone``.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    zone = zone or local_zone()
    content: List[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:-//Project WIMI//WIMI {app_version}//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    for ev in events:
        if not ev.rrule:
            content.extend(_event_lines(ev, now=now, zone=zone))
            continue
        occurrences = sorted(ev.occurrences) or [ev.day]
        # DTSTART is WIMI's first occurrence: a client always counts DTSTART.
        first = occurrences[0]
        if ev.start_time is None:
            content.extend(_event_lines(ev, now=now, zone=zone, day=first,
                                        rrule=ev.rrule, exdates=ev.exdates))
            continue
        if not _rule_is_bounded(ev.rrule):
            # Open-ended: one floating local-time rule (owner, #1052).
            content.extend(_event_lines(ev, now=now, zone=zone, day=first,
                                        rrule=ev.rrule, exdates=ev.exdates,
                                        floating=True))
            continue
        first_utc = _utc(first, ev.start_time, zone)
        day_shift = (first_utc.date() - first).days
        if (_offsets_agree(occurrences, ev.start_time, zone)
                and (day_shift == 0 or _rule_interval(ev.rrule) == 1)):
            rule = _utc_rrule(ev.rrule, day_shift=day_shift,
                              last=_utc(occurrences[-1], ev.start_time, zone))
            content.extend(_event_lines(ev, now=now, zone=zone, day=first,
                                        rrule=rule, exdates=ev.exdates))
            continue
        # A DST change inside a bounded series, or a week boundary a UTC
        # rule cannot keep: one plain event per occurrence.
        skipped = set(ev.exdates)
        for occ in occurrences:
            if occ in skipped:
                continue
            content.extend(_event_lines(ev, now=now, zone=zone,
                                        uid=f"{ev.uid}-{_fmt_date(occ)}", day=occ))
    content.append("END:VCALENDAR")
    physical: List[str] = []
    for line in content:
        physical.extend(fold_line(line))
    return (CRLF.join(physical) + CRLF).encode("utf-8")


def parse_ics(data: bytes) -> List[dict]:
    """A small reader for tests and for round-trip checks: unfolds, splits
    ``NAME;PARAMS:VALUE``, unescapes TEXT, returns one dict per VEVENT with
    ``params`` kept under ``_params``."""
    text = data.decode("utf-8")
    assert "\n" not in text.replace("\r\n", ""), "a bare LF is not a valid line ending"
    raw_lines = text.split("\r\n")
    unfolded: List[str] = []
    for line in raw_lines:
        if line[:1] in (" ", "\t") and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    events: List[dict] = []
    current: Optional[dict] = None
    for line in unfolded:
        if not line:
            continue
        name_part, _, value = line.partition(":")
        name, _, params = name_part.partition(";")
        if name == "BEGIN" and value == "VEVENT":
            current = {"_params": {}}
        elif name == "END" and value == "VEVENT":
            events.append(current)
            current = None
        elif current is not None:
            if name in ("SUMMARY", "DESCRIPTION", "CATEGORIES"):
                value = (value.replace("\\n", "\n").replace("\\,", ",")
                         .replace("\\;", ";").replace("\\\\", "\\"))
            current.setdefault(name, []).append(value)
            if params:
                current["_params"][name] = params
    return events
