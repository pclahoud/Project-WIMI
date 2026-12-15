"""The iCalendar builder (#778, owner decision 11: UTC instants).

Qt-free, stdlib-only, deterministic for a fixed `now` and `zone`, so the
golden test asserts exact bytes. Every RFC 5545 rule the module claims has
a test: CRLF, 75-octet folding that never splits a UTF-8 sequence, TEXT
escaping, UTC DTSTAMP, all-day versus timed shapes, RRULE with EXDATE, and
the DST fallback that enumerates a timed series as separate events.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

import pytest

from app import APP_VERSION
from app.ical_export import IcsEvent, build_ics, escape_text, fold_line, parse_ics

NOW = datetime(2026, 10, 12, 14, 0, 0, tzinfo=timezone.utc)
MINUS_FOUR = timezone(timedelta(hours=-4))


def _lines(data: bytes) -> list[str]:
    text = data.decode("utf-8")
    assert text.endswith("\r\n")
    return text[:-2].split("\r\n")


@pytest.mark.unit
def test_golden_bytes_two_events():
    events = [
        IcsEvent(uid="9f1c2b6a7d3e4e1a9b8c0f5a6d7e8c90@wimi", summary="WIMI session: Step 1 ; Cardiology, Part 2",
                 day=date(2026, 10, 15), start_time=time(9, 0), duration_minutes=60, categories=["Step 1"]),
        IcsEvent(uid="3a0e5f8d1c2b4d6e8f9ab1c2d3e4f5a6@wimi", summary="WIMI session: Pädiatrie", day=date(2026, 10, 18),
                 description="Goal: 20 entries this week. Übungsaufgaben zur Neonatologie und "
                             "Wachstumsstörungen, dann Wiederholung der Impfpläne."),
    ]
    out = build_ics(events, now=NOW, zone=MINUS_FOUR, app_version="0.2.0-beta")
    expected = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Project WIMI//WIMI 0.2.0-beta//EN\r\n"
        "CALSCALE:GREGORIAN\r\n"
        "METHOD:PUBLISH\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:9f1c2b6a7d3e4e1a9b8c0f5a6d7e8c90@wimi\r\n"
        "DTSTAMP:20261012T140000Z\r\n"
        "DTSTART:20261015T130000Z\r\n"
        "DURATION:PT60M\r\n"
        "SUMMARY:WIMI session: Step 1 \\; Cardiology\\, Part 2\r\n"
        "CATEGORIES:Step 1\r\n"
        "SEQUENCE:0\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:3a0e5f8d1c2b4d6e8f9ab1c2d3e4f5a6@wimi\r\n"
        "DTSTAMP:20261012T140000Z\r\n"
        "DTSTART;VALUE=DATE:20261018\r\n"
        "DTEND;VALUE=DATE:20261019\r\n"
        "SUMMARY:WIMI session: Pädiatrie\r\n"
        "DESCRIPTION:Goal: 20 entries this week. Übungsaufgaben zur Neonatologie un\r\n"
        " d Wachstumsstörungen\\, dann Wiederholung der Impfpläne.\r\n"
        "SEQUENCE:0\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    ).encode("utf-8")
    assert out == expected


@pytest.mark.unit
def test_every_physical_line_is_within_75_octets_and_decodes_alone():
    long_desc = "ü" * 200 + " end"
    out = build_ics([IcsEvent(uid="u@wimi", summary="s", day=date(2026, 1, 1), description=long_desc)],
                    now=NOW, zone=MINUS_FOUR)
    for line in _lines(out):
        assert len(line.encode("utf-8")) <= 75, line
        line.encode("utf-8").decode("utf-8")   # never a split multibyte sequence
    # Unfolding gives the text back exactly.
    (ev,) = parse_ics(out)
    assert ev["DESCRIPTION"] == [long_desc]


@pytest.mark.unit
def test_no_bare_lf_anywhere():
    out = build_ics([IcsEvent(uid="u@wimi", summary="a\nb", day=date(2026, 1, 1))], now=NOW, zone=MINUS_FOUR)
    assert b"\n" not in out.replace(b"\r\n", b"")


@pytest.mark.unit
def test_text_escaping_and_control_characters():
    assert escape_text("a\\b;c,d\ne\rf\x07g") == "a\\\\b\\;c\\,d\\nefg"
    assert escape_text("a\\b") == "a\\\\b"
    assert escape_text("x;y,z") == "x\\;y\\,z"
    assert escape_text("line1\nline2\r") == "line1\\nline2"
    assert escape_text("bell\x07here") == "bellhere"


@pytest.mark.unit
def test_fold_line_short_lines_are_untouched_and_continuations_start_with_a_space():
    assert fold_line("SUMMARY:short") == ["SUMMARY:short"]
    parts = fold_line("X:" + "a" * 200)
    assert parts[0] == "X:" + "a" * 73
    assert all(p.startswith(" ") and len(p.encode()) <= 75 for p in parts[1:])
    assert "".join([parts[0]] + [p[1:] for p in parts[1:]]) == "X:" + "a" * 200


@pytest.mark.unit
def test_timed_events_are_utc_instants_from_the_given_zone():
    ev = IcsEvent(uid="u@wimi", summary="s", day=date(2026, 10, 15), start_time=time(23, 30), duration_minutes=30)
    (parsed,) = parse_ics(build_ics([ev], now=NOW, zone=MINUS_FOUR))
    assert parsed["DTSTART"] == ["20261016T033000Z"]       # 23:30 at UTC-4 is 03:30 next day
    assert parsed["DURATION"] == ["PT30M"]
    (parsed_plus,) = parse_ics(build_ics([ev], now=NOW, zone=timezone(timedelta(hours=9))))
    assert parsed_plus["DTSTART"] == ["20261015T143000Z"]


@pytest.mark.unit
def test_dtstamp_is_the_injected_now_in_utc():
    local_now = datetime(2026, 10, 12, 10, 0, tzinfo=MINUS_FOUR)
    (parsed,) = parse_ics(build_ics([IcsEvent(uid="u@wimi", summary="s", day=date(2026, 1, 1))], now=local_now, zone=MINUS_FOUR))
    assert parsed["DTSTAMP"] == ["20261012T140000Z"]
    with pytest.raises(ValueError):
        build_ics([], now=datetime(2026, 10, 12, 10, 0), zone=MINUS_FOUR)


@pytest.mark.unit
def test_prodid_carries_the_imported_app_version():
    out = build_ics([], now=NOW, zone=MINUS_FOUR)
    assert f"PRODID:-//Project WIMI//WIMI {APP_VERSION}//EN".encode() in out


@pytest.mark.unit
def test_all_day_series_is_one_rrule_event_with_exdates():
    ev = IcsEvent(uid="s@wimi", summary="Weekly", day=date(2026, 10, 13),
                  rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=4", exdates=[date(2026, 10, 20)],
                  occurrences=[date(2026, 10, 13), date(2026, 10, 20), date(2026, 10, 27), date(2026, 11, 3)])
    events = parse_ics(build_ics([ev], now=NOW, zone=MINUS_FOUR))
    assert len(events) == 1
    assert events[0]["RRULE"] == ["FREQ=WEEKLY;BYDAY=TU;COUNT=4"]
    assert events[0]["EXDATE"] == ["20261020"] and events[0]["_params"]["EXDATE"] == "VALUE=DATE"


@pytest.mark.unit
def test_timed_series_with_one_utc_offset_keeps_the_rule():
    ev = IcsEvent(uid="s@wimi", summary="Weekly", day=date(2026, 10, 13), start_time=time(9, 0), duration_minutes=45,
                  rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=3", exdates=[date(2026, 10, 20)],
                  occurrences=[date(2026, 10, 13), date(2026, 10, 20), date(2026, 10, 27)])
    events = parse_ics(build_ics([ev], now=NOW, zone=MINUS_FOUR))
    assert len(events) == 1
    assert events[0]["DTSTART"] == ["20261013T130000Z"]
    assert events[0]["EXDATE"] == ["20261020T130000Z"]


def _dst_zone():
    """A zone whose offset changes on 2026-11-01 (US autumn change), built by
    hand so the test needs no tzdata: UTC-4 before, UTC-5 after."""
    from datetime import tzinfo as _tz

    class Z(_tz):
        def utcoffset(self, dt):
            return timedelta(hours=-4) if dt.replace(tzinfo=None) < datetime(2026, 11, 1, 2) else timedelta(hours=-5)

        def dst(self, dt):
            return timedelta(0)

        def tzname(self, dt):
            return "Z"
    return Z()


@pytest.mark.unit
def test_timed_series_across_a_dst_change_is_enumerated_not_ruled():
    occ = [date(2026, 10, 20), date(2026, 10, 27), date(2026, 11, 3), date(2026, 11, 10)]
    ev = IcsEvent(uid="s@wimi", summary="Weekly", day=date(2026, 10, 20), start_time=time(9, 0), duration_minutes=45,
                  rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=4", exdates=[date(2026, 10, 27)], occurrences=occ)
    events = parse_ics(build_ics([ev], now=NOW, zone=_dst_zone()))
    assert [e["UID"][0] for e in events] == ["s@wimi-20261020", "s@wimi-20261103", "s@wimi-20261110"]
    assert [e["DTSTART"][0] for e in events] == ["20261020T130000Z", "20261103T140000Z", "20261110T140000Z"]
    assert all("RRULE" not in e for e in events)


@pytest.mark.unit
def test_never_organizer_or_attendee():
    out = build_ics([IcsEvent(uid="u@wimi", summary="s", day=date(2026, 1, 1), description="mail me at x@y.z")],
                    now=NOW, zone=MINUS_FOUR)
    assert b"ORGANIZER" not in out and b"ATTENDEE" not in out


@pytest.mark.unit
def test_round_trip_through_the_reader():
    events = [
        IcsEvent(uid="a@wimi", summary="A; one, two", day=date(2026, 3, 1)),
        IcsEvent(uid="b@wimi", summary="B", day=date(2026, 3, 2), start_time=time(7, 15), duration_minutes=90,
                 description="d\\e", categories=["Exam, X"]),
    ]
    parsed = parse_ics(build_ics(events, now=NOW, zone=MINUS_FOUR))
    assert [p["UID"][0] for p in parsed] == ["a@wimi", "b@wimi"]
    assert parsed[0]["SUMMARY"] == ["A; one, two"]
    assert parsed[1]["DESCRIPTION"] == ["d\\e"] and parsed[1]["CATEGORIES"] == ["Exam, X"]


# ------------------------------------------------- #1052: zones and RFC rules
#
# A real zone with DST rules (the OS tzdata on Linux and macOS; skipped where
# there is none). Every series test below expands the exported rule the way
# an RFC 5545 client does and compares the instants with WIMI's own
# expansion, so "valid" means "a client draws what WIMI draws".

def _ny():
    zoneinfo = pytest.importorskip("zoneinfo")
    try:
        return zoneinfo.ZoneInfo("America/New_York")
    except zoneinfo.ZoneInfoNotFoundError:
        pytest.skip("no tzdata on this machine")


def _rfc_expand(event: dict, horizon: date = None) -> list:
    """What an RFC 5545 client draws for one parsed VEVENT: DTSTART is always
    the first instance and counts toward COUNT; WEEKLY with BYDAY, INTERVAL
    (WKST=MO), COUNT or UNTIL; EXDATE removed afterwards. Dates for an
    all-day event, UTC datetimes for a timed one, and naive local
    datetimes for a floating one (no ``Z``, no ``TZID``: RFC 5545 3.3.5).
    An open-ended rule is expanded up to ``horizon`` (inclusive), which it
    must then be given."""
    raw = event["DTSTART"][0]
    timed = raw.endswith("Z")
    floating = not timed and "T" in raw
    if timed:
        first = datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    elif floating:
        assert "DTSTART" not in event["_params"], "a floating DTSTART carries no TZID or VALUE"
        first = datetime.strptime(raw, "%Y%m%dT%H%M%S")
    else:
        assert event["_params"].get("DTSTART") == "VALUE=DATE"
        first = datetime.strptime(raw, "%Y%m%d").date()

    def value(v):
        if v.endswith("Z"):
            assert timed, "a UTC UNTIL or EXDATE beside a DATE or floating DTSTART (RFC 5545 3.3.10)"
            return datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        if "T" in v:
            assert floating, "a floating UNTIL or EXDATE beside a DATE or UTC DTSTART"
            return datetime.strptime(v, "%Y%m%dT%H%M%S")
        assert not (timed or floating), "a DATE UNTIL or EXDATE beside a DATE-TIME DTSTART (RFC 5545 3.3.10)"
        return datetime.strptime(v, "%Y%m%d").date()

    exdates = {value(v) for v in event.get("EXDATE", [])}
    if "RRULE" not in event:
        return [] if first in exdates else [first]
    parts = dict(p.split("=", 1) for p in event["RRULE"][0].split(";"))
    assert parts["FREQ"] == "WEEKLY"
    names = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
    first_day = first.date() if (timed or floating) else first
    by_day = sorted(names.index(d) for d in parts["BYDAY"].split(",")) if "BYDAY" in parts else [first_day.weekday()]
    interval = int(parts.get("INTERVAL", 1))
    count = int(parts["COUNT"]) if "COUNT" in parts else None
    until = value(parts["UNTIL"]) if "UNTIL" in parts else None
    assert count is not None or until is not None or horizon is not None, \
        "an open-ended rule needs a horizon to be compared"
    out = [first]
    monday = first_day - timedelta(days=first_day.weekday())
    done = False
    week = 0
    while not done and week < 2000:
        for d in by_day:
            day = monday + timedelta(weeks=week * interval, days=d)
            inst = datetime.combine(day, first.timetz()) if (timed or floating) else day
            if inst <= first:
                continue
            if horizon is not None and day > horizon:
                done = True
                break
            if until is not None and inst > until:
                done = True
                break
            out.append(inst)
            if count is not None and len(out) >= count:
                done = True
                break
        week += 1
    return [i for i in out if i not in exdates]


def _wimi_instants(rrule: str, start: date, at, zone, exdates=(), horizon: date = date.max) -> list:
    from database.domains._calendar_recurrence import expand_weekly, parse_rrule
    occ = [d for d in expand_weekly(start, parse_rrule(rrule), start, horizon) if d not in set(exdates)]
    if at is None:
        return occ
    return [datetime.combine(d, at).replace(tzinfo=zone).astimezone(timezone.utc) for d in occ]


def _series(rrule: str, start: date, at=None, exdates=(), horizon: date = date.max):
    from database.domains._calendar_recurrence import expand_weekly, parse_rrule
    rule = parse_rrule(rrule)
    return IcsEvent(uid="s@wimi", summary="Weekly", day=start, start_time=at,
                    duration_minutes=45 if at else None, rrule=rule.to_rrule(start),
                    exdates=tuple(exdates), occurrences=tuple(expand_weekly(start, rule, start, horizon)))


def _client_instants(events: list) -> list:
    return sorted(i for e in events for i in _rfc_expand(e))


@pytest.mark.unit
def test_a_summer_plan_exported_in_winter_uses_summer_time(monkeypatch):
    """#1052: the default zone was today's fixed offset (EST in November), so
    a July 09:00 plan came out at 14:00Z, which is 10:00 in July. Both a
    summer and a winter plan are asserted, so the test fails whichever
    season it runs in."""
    _ny()
    monkeypatch.setenv("TZ", "America/New_York")
    winter_now = datetime(2026, 11, 17, 15, 0, tzinfo=timezone.utc)
    events = parse_ics(build_ics([
        IcsEvent(uid="summer@wimi", summary="s", day=date(2027, 7, 5), start_time=time(9, 0)),
        IcsEvent(uid="winter@wimi", summary="w", day=date(2027, 1, 5), start_time=time(9, 0)),
    ], now=winter_now))
    assert [e["DTSTART"][0] for e in events] == ["20270705T130000Z", "20270105T140000Z"]


@pytest.mark.unit
def test_local_zone_reads_tz_then_etc_localtime(tmp_path):
    _ny()
    from app.ical_export import local_zone
    assert local_zone(environ={"TZ": "America/New_York"}).key == "America/New_York"
    assert local_zone(environ={"TZ": ":America/New_York"}).key == "America/New_York"
    target = "/usr/share/zoneinfo/America/New_York"
    import os
    if not os.path.exists(target):
        pytest.skip("no /usr/share/zoneinfo here")
    link = tmp_path / "localtime"
    link.symlink_to(target)
    picked = local_zone(environ={}, localtime_path=str(link))
    assert datetime(2027, 7, 5, 9, 0, tzinfo=picked).utcoffset() == timedelta(hours=-4)
    assert datetime(2027, 1, 5, 9, 0, tzinfo=picked).utcoffset() == timedelta(hours=-5)


@pytest.mark.unit
def test_the_system_fallback_zone_has_dst_rules():
    """The Windows path (no tzdata) asks mktime per instant. Run in a child
    so TZ and tzset cannot leak into this process."""
    import os
    import subprocess
    import sys
    import time as _t
    if not hasattr(_t, "tzset"):
        pytest.skip("the child pins TZ through tzset, which is POSIX-only")
    src = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "src"))
    code = ("import time; time.tzset()\n"
            "from datetime import datetime\n"
            "from app.ical_export import SystemLocalZone\n"
            "z = SystemLocalZone()\n"
            "print(datetime(2027, 7, 5, 9, tzinfo=z).utcoffset().total_seconds(),"
            " datetime(2027, 1, 5, 9, tzinfo=z).utcoffset().total_seconds())\n")
    env = dict(os.environ, TZ="America/New_York", PYTHONPATH=src)
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["-14400.0", "-18000.0"]


@pytest.mark.unit
def test_the_system_fallback_zone_converts_from_utc():
    """``now(zone)`` and ``astimezone(zone)`` go through ``fromutc``, which
    raised on the fallback while ``dst()`` returned None. Measured on
    Windows by the Windows session on #1052. Runs on every platform: the
    oracle is the C library's own local time for the same instant."""
    from app.ical_export import SystemLocalZone
    zone = SystemLocalZone()
    for stamp in (1799996400, 1815634800, 1700000000):   # Jan 2027, Jul 2027, Nov 2023
        utc = datetime.fromtimestamp(stamp, timezone.utc)
        local = utc.astimezone(zone)
        assert local.replace(tzinfo=None) == datetime.fromtimestamp(stamp)
        assert local.utcoffset() == local.replace(tzinfo=None) - utc.replace(tzinfo=None)
        assert local.dst() is not None
    assert datetime.now(zone).tzinfo is zone


@pytest.mark.unit
def test_a_21_00_monday_series_names_the_utc_weekday():
    """21:00 Monday in New York is 02:00 Tuesday UTC; BYDAY=MO beside that
    DTSTART is a Tuesday-then-Mondays series in every client."""
    zone = _ny()
    rrule, start, at = "FREQ=WEEKLY;BYDAY=MO;COUNT=4", date(2027, 1, 4), time(21, 0)
    (out,) = parse_ics(build_ics([_series(rrule, start, at)], now=NOW, zone=zone))
    assert out["DTSTART"] == ["20270105T020000Z"]
    assert out["RRULE"] == ["FREQ=WEEKLY;BYDAY=TU;COUNT=4"]
    assert _rfc_expand(out) == _wimi_instants(rrule, start, at, zone)


@pytest.mark.unit
def test_until_takes_the_value_type_of_dtstart():
    zone = _ny()
    rrule, start = "FREQ=WEEKLY;BYDAY=TU,TH;UNTIL=20270128", date(2027, 1, 5)
    skipped = [date(2027, 1, 14)]
    (out,) = parse_ics(build_ics([_series(rrule, start, time(9, 30), skipped)], now=NOW, zone=zone))
    assert out["RRULE"] == ["FREQ=WEEKLY;BYDAY=TU,TH;UNTIL=20270128T143000Z"]
    assert _rfc_expand(out) == _wimi_instants(rrule, start, time(9, 30), zone, skipped)
    (out,) = parse_ics(build_ics([_series(rrule, start, None, skipped)], now=NOW, zone=zone))
    assert out["RRULE"] == ["FREQ=WEEKLY;BYDAY=TU,TH;UNTIL=20270128"]
    assert _rfc_expand(out) == _wimi_instants(rrule, start, None, zone, skipped)


@pytest.mark.unit
@pytest.mark.parametrize("at", [None, time(9, 0), time(21, 0)])
def test_a_start_on_a_day_byday_omits_begins_at_the_first_occurrence(at):
    """WIMI expands a Wed 18 Nov start with BYDAY=MO;COUNT=2 to the 23rd and
    30th; a client counts DTSTART, so DTSTART must be the 23rd."""
    zone = _ny()
    rrule, start = "FREQ=WEEKLY;BYDAY=MO;COUNT=2", date(2026, 11, 18)
    (out,) = parse_ics(build_ics([_series(rrule, start, at)], now=NOW, zone=zone))
    expected = _wimi_instants(rrule, start, at, zone)
    assert len(expected) == 2
    assert _rfc_expand(out) == expected


@pytest.mark.unit
@pytest.mark.parametrize("rrule,start,at", [
    ("FREQ=WEEKLY;BYDAY=TU;COUNT=4", date(2026, 10, 20), time(9, 0)),                # crosses 1 Nov
    ("FREQ=WEEKLY;BYDAY=SU,MO;INTERVAL=2;COUNT=6", date(2027, 1, 3), time(21, 0)),   # UTC week boundary moves
    ("FREQ=WEEKLY;INTERVAL=3;BYDAY=WE,FR;UNTIL=20270301", date(2027, 1, 1), time(7, 15)),
    ("FREQ=WEEKLY;BYDAY=MO,WE,FR;COUNT=40", date(2027, 1, 4), time(23, 30)),         # crosses 14 Mar
])
def test_every_timed_series_expands_in_a_client_to_wimis_instants(rrule, start, at):
    """Decision 11's intent: whatever the encoding, the wall-clock time never
    drifts across a DST change, and a client draws exactly WIMI's instants."""
    zone = _ny()
    events = parse_ics(build_ics([_series(rrule, start, at)], now=NOW, zone=zone))
    drawn = _client_instants(events)
    assert drawn == _wimi_instants(rrule, start, at, zone)
    assert all(i.astimezone(zone).time() == at for i in drawn)


# ------------------------------------- #1052 follow-up: open-ended = floating
#
# Owner, 2026-11-17: an open-ended timed weekly series exports as ONE rule in
# floating local time, never running out. Until then PR #1060 enumerated it
# over the export range; the test that pinned that enumeration
# (test_an_open_ended_timed_series_is_enumerated_over_the_supplied_range)
# is replaced by the first test below, which asserts the opposite.


def _floating_to_utc(instants: list, zone) -> list:
    """A floating time read as wall-clock time in ``zone``, as a client in
    that zone reads it."""
    return [i.replace(tzinfo=zone).astimezone(timezone.utc) for i in instants]


@pytest.mark.unit
def test_an_open_ended_timed_series_is_one_floating_rule():
    """Replaces #1060's enumeration test: same series, now one event."""
    zone = _ny()
    occ = [date(2027, 3, 1) + timedelta(weeks=k) for k in range(4)]   # crosses 14 Mar
    ev = IcsEvent(uid="o@wimi", summary="Open", day=date(2027, 3, 1), start_time=time(9, 0),
                  duration_minutes=45, rrule="FREQ=WEEKLY;BYDAY=MO", occurrences=occ)
    data = build_ics([ev], now=NOW, zone=zone)
    (out,) = parse_ics(data)
    assert out["UID"] == ["o@wimi"]
    assert out["DTSTART"] == ["20270301T090000"] and out["DTEND"] == ["20270301T094500"]
    assert out["RRULE"] == ["FREQ=WEEKLY;BYDAY=MO"]
    assert "DTSTART" not in out["_params"] and "DTEND" not in out["_params"]
    assert b"TZID" not in data


@pytest.mark.unit
@pytest.mark.parametrize("rrule,start,at,skipped", [
    # 21:00 Monday is Tuesday in UTC; crosses 14 Mar and 7 Nov 2027.
    ("FREQ=WEEKLY;BYDAY=MO", date(2027, 1, 4), time(21, 0), [date(2027, 3, 15)]),
    # Starts on a day BYDAY omits; two weeks apart; a 23:30 start.
    ("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,TH", date(2027, 1, 6), time(23, 30), [date(2027, 3, 18)]),
    # Early morning across both changes.
    ("FREQ=WEEKLY;BYDAY=SU,WE", date(2026, 10, 25), time(1, 30), []),
])
def test_an_open_ended_series_expands_in_a_client_to_wimis_wall_clock_times(rrule, start, at, skipped):
    """The floating rule, expanded by RFC 5545 and read as local wall time,
    is exactly WIMI's expansion, across DST changes, with no Z and no TZID
    on any time it carries."""
    zone = _ny()
    horizon = date(2028, 6, 30)
    # Only the first date is needed: supply a short range to show the
    # builder does not stop at it.
    ev = _series(rrule, start, at, skipped, horizon=start + timedelta(weeks=3))
    data = build_ics([ev], now=NOW, zone=zone)
    (out,) = parse_ics(data)
    assert b"TZID" not in data
    for name in ("DTSTART", "DTEND", "EXDATE"):
        assert all(not v.endswith("Z") for v in out.get(name, [])), (name, out.get(name))
    assert out["RRULE"] == [ev.rrule], "BYDAY stays the local weekdays"
    assert out.get("EXDATE", []) == [datetime.combine(d, at).strftime("%Y%m%dT%H%M%S") for d in skipped]
    drawn = _rfc_expand(out, horizon=horizon)
    assert all(i.time() == at for i in drawn)
    expected = _wimi_instants(rrule, start, at, zone, skipped, horizon=horizon)
    assert len(expected) > 50
    assert _floating_to_utc(drawn, zone) == expected
    # The first event is WIMI's first occurrence, never the series start.
    assert drawn[0].date() == min(d for d in ev.occurrences)


@pytest.mark.unit
def test_bounded_and_untimed_series_keep_1060s_encoding():
    """Only the open-ended timed series changed: a bounded timed series is
    still a UTC rule (or split on DST), an open-ended untimed one is still a
    DATE rule."""
    zone = _ny()
    (bounded,) = parse_ics(build_ics([_series("FREQ=WEEKLY;BYDAY=MO;COUNT=4", date(2027, 1, 4), time(21, 0))],
                                     now=NOW, zone=zone))
    assert bounded["DTSTART"] == ["20270105T020000Z"]
    split = parse_ics(build_ics([_series("FREQ=WEEKLY;BYDAY=TU;COUNT=4", date(2027, 3, 2), time(9, 0))],
                                now=NOW, zone=zone))
    assert len(split) == 4 and all("RRULE" not in e for e in split)
    (untimed,) = parse_ics(build_ics([_series("FREQ=WEEKLY;BYDAY=MO", date(2027, 1, 4), None,
                                              horizon=date(2027, 2, 1))], now=NOW, zone=zone))
    assert untimed["DTSTART"] == ["20270104"] and untimed["_params"]["DTSTART"] == "VALUE=DATE"
