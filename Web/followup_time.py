"""Turning "3days", "fri3pm" or "dec15" into the moment a reminder comes back.

Used for the address an email is sent to (3days@fu.appfoundry.cc) and for the
first line of a snooze reply ("tomorrow 9am"). Pure: the caller passes the
owner's current local time, so every rule is testable without a clock.

Accepted, case-insensitive, with optional spaces / dashes / underscores
between the parts:

    durations   1min 30m 2h 3days 1w 2weeks 3months 1y 1d12h
                (a duration of whole days or more may add a time: 2days9am)
    days        today tonight tomorrow  mon..sun  weekend  nextweek  nextmonth
                dec15  15dec  december15  1st  15th
    times       9am 9pm 930am 9.30pm 1530 15.30 noon
                (a time on its own means its next occurrence)
    fillers     "in", "at", "on", "this", "snooze" are ignored

A day without a time comes back at DEFAULT_TIME (today: TODAY_TIME, tonight:
TONIGHT_TIME). Anything else returns None; the caller explains the formats.
"""

import calendar
import re
from datetime import datetime, time, timedelta

from dateutil.relativedelta import relativedelta

DEFAULT_TIME = time(8, 0)
TODAY_TIME = time(17, 0)
TONIGHT_TIME = time(20, 0)
MAX_AHEAD = timedelta(days=5 * 366)

_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tues": 1, "tue": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thurs": 3, "thur": 3, "thu": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}
_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
# Longest first, so "months" is not read as "m" + "onths".
_UNITS = {
    "minutes": "min", "minute": "min", "mins": "min", "min": "min",
    "months": "mo", "month": "mo", "mo": "mo", "m": "min",
    "hours": "h", "hour": "h", "hrs": "h", "hr": "h", "h": "h",
    "days": "d", "day": "d", "d": "d",
    "weeks": "w", "week": "w", "wks": "w", "wk": "w", "w": "w",
    "years": "y", "year": "y", "yrs": "y", "yr": "y", "y": "y",
}


def _alt(words):
    return "|".join(sorted(words, key=len, reverse=True))


_WD = _alt(_WEEKDAYS)
_MO = _alt(_MONTHS)
_UNIT = _alt(_UNITS)
_ORD = r"(?:st|nd|rd|th)?"
_FILLERS = {"in", "at", "on", "this", "snooze", "next"}

_DUR_PART = re.compile(rf"(\d{{1,4}}) ?({_UNIT})(?![a-z])")

_TIME_PATTERNS = [
    re.compile(r"(?P<h>\d{1,2})(?:[:.]?(?P<m>\d{2}))? ?(?P<ap>am|pm|a|p)"),
    re.compile(r"(?P<h>\d{1,2})[:.](?P<m>\d{2})"),
    re.compile(r"(?P<h>\d{2})(?P<m>\d{2})"),
]


def _normalise(text: str) -> str:
    s = (text or "").strip().lower()
    s = s.split("+", 1)[0]  # 3days+anything@ — the tag is not part of the time
    s = re.sub(r"next ?week", " nextweek ", s)
    s = re.sub(r"next ?month", " nextmonth ", s)
    s = re.sub(r"[\s_\-,]+", " ", s)
    words = [w for w in s.split(" ") if w and w not in _FILLERS]
    return " ".join(words)


def _parse_time(s: str):
    s = s.strip()
    if s == "":
        return None, True  # no time given, which is fine
    if s in ("noon", "midday"):
        return time(12, 0), True
    for pat in _TIME_PATTERNS:
        m = pat.fullmatch(s)
        if not m:
            continue
        h, mins = int(m["h"]), int(m["m"] or 0)
        ap = m.groupdict().get("ap")
        if ap:
            if not 1 <= h <= 12:
                return None, False
            h = h % 12 + (12 if ap.startswith("p") else 0)
        if h > 23 or mins > 59:
            return None, False
        return time(h, mins), True
    return None, False


def _durations(s: str):
    """(relativedelta, has_sub_day_unit, rest) if s starts with a duration."""
    pos, delta, sub_day, found = 0, relativedelta(), False, False
    while True:
        m = _DUR_PART.match(s, pos)
        if not m:
            break
        n, unit = int(m[1]), _UNITS[m[2]]
        found = True
        if unit == "min":
            delta += relativedelta(minutes=n); sub_day = True
        elif unit == "h":
            delta += relativedelta(hours=n); sub_day = True
        elif unit == "d":
            delta += relativedelta(days=n)
        elif unit == "w":
            delta += relativedelta(weeks=n)
        elif unit == "mo":
            delta += relativedelta(months=n)
        else:
            delta += relativedelta(years=n)
        pos = m.end()
        while pos < len(s) and s[pos] == " ":
            pos += 1
    return (delta, sub_day, s[pos:]) if found else None


def _at(day, t, tz):
    return datetime.combine(day, t, tzinfo=tz)


def _next_weekday(today, wd, include_today):
    ahead = (wd - today.weekday()) % 7
    if ahead == 0 and not include_today:
        ahead = 7
    return today + timedelta(days=ahead)


def _candidates(s, now):
    """Every (moment) reading of s. More than one prefix rule can match the
    same text ("3mar" is 3 March, not 3 minutes + "ar"), so try them all and
    let the time-remainder check reject the wrong ones."""
    tz, today = now.tzinfo, now.date()

    dur = _durations(s)
    if dur:
        delta, sub_day, rest = dur
        t, ok = _parse_time(rest)
        if ok:
            if t is None:
                yield now + delta
            elif not sub_day:
                yield _at((now + delta).date(), t, tz)

    for word, base_time in (("today", TODAY_TIME), ("tonight", TONIGHT_TIME),
                            ("tomorrow", DEFAULT_TIME), ("tmrw", DEFAULT_TIME),
                            ("tmr", DEFAULT_TIME), ("nextweek", DEFAULT_TIME),
                            ("nextmonth", DEFAULT_TIME), ("weekend", DEFAULT_TIME)):
        if not s.startswith(word):
            continue
        t, ok = _parse_time(s[len(word):])
        if not ok:
            continue
        if word in ("today", "tonight"):
            day = today
        elif word == "nextweek":
            day = _next_weekday(today, 0, include_today=False)
        elif word == "nextmonth":
            day = (today.replace(day=1) + relativedelta(months=1))
        elif word == "weekend":
            day = _next_weekday(today, 5, include_today=False)
        else:
            day = today + timedelta(days=1)
        yield _at(day, t or base_time, tz)

    m = re.match(rf"({_WD})(?![a-z])", s)
    if m:
        t, ok = _parse_time(s[m.end():])
        if ok:
            wd = _WEEKDAYS[m[1]]
            # Today's weekday only counts when a later time today was asked for;
            # "friday" said on a Friday means next Friday.
            day = _next_weekday(today, wd, include_today=False)
            if t is not None and wd == today.weekday() and _at(today, t, tz) > now:
                day = today
            yield _at(day, t or DEFAULT_TIME, tz)

    # Month and day either way round. The day is tried at two digits and then
    # one, so "dec19am" can still be 1 Dec at 9am when 19 leaves "am" behind.
    for pat, mi, di in ((rf"({_MO}) ?(\d{{1,2}}){_ORD}", 1, 2),
                        (rf"({_MO}) ?(\d){_ORD}", 1, 2),
                        (rf"(\d{{1,2}}){_ORD} ?({_MO})(?![a-z])", 2, 1)):
        m = re.match(pat, s)
        if not m:
            continue
        t, ok = _parse_time(s[m.end():])
        if not ok:
            continue
        month, dom = _MONTHS[m[mi]], int(m[di])
        for year in (today.year, today.year + 1):
            try:
                cand = _at(datetime(year, month, dom).date(), t or DEFAULT_TIME, tz)
            except ValueError:
                break
            if cand > now:
                yield cand
                break

    m = re.match(r"(\d{1,2})(st|nd|rd|th)", s)
    if m:
        t, ok = _parse_time(s[m.end():])
        dom = int(m[1])
        if ok and 1 <= dom <= 31:
            first = today.replace(day=1)
            for k in range(0, 13):
                month_start = first + relativedelta(months=k)
                if dom > calendar.monthrange(month_start.year, month_start.month)[1]:
                    continue
                cand = _at(month_start.replace(day=dom), t or DEFAULT_TIME, tz)
                if cand > now:
                    yield cand
                    break

    t, ok = _parse_time(s)
    if ok and t is not None:
        cand = _at(today, t, tz)
        yield cand if cand > now else _at(today + timedelta(days=1), t, tz)


def parse_when(text: str, now: datetime):
    """The aware local datetime `text` means, or None.

    `now` must be timezone-aware in the owner's zone. The result is always in
    the future and no more than MAX_AHEAD away.
    """
    s = _normalise(text)
    if not s:
        return None
    for cand in _candidates(s, now):
        # Re-anchor against the zone so a DST change between now and then
        # keeps the wall time rather than sliding by an hour.
        cand = cand.replace(tzinfo=now.tzinfo)
        if now < cand <= now + MAX_AHEAD:
            return cand
    return None


EXAMPLES = "1min, 2h, 3days, 2weeks, tomorrow, tomorrow9am, fri, fri3pm, nextweek, dec15, 15th, 9am"
