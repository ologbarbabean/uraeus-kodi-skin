"""What the Season rail (seasonrail.py) shows: seasons, episodes and the one to watch next.

Plain data, no Kodi: the same episodes whether they come from the customer's Jellyfin server or
from TMDb with Trakt's watched marks.
"""
import datetime

STARTED = 60  # seconds in before an episode counts as begun (r_jellyfin_play resumes from there too)


class Episode:
    def __init__(self, season, number, title, plot="", total=0, still="", watched=False, at=0,
                 last="", airs="", unreleased=False, item=""):
        self.season, self.number, self.title, self.plot = season, number, title, plot
        self.total, self.at = total, at              # seconds
        self.still, self.watched, self.last = still, watched, last  # last: when it was last watched
        self.airs, self.unreleased, self.item = airs, unreleased, item

    @property
    def started(self):
        return self.at > STARTED and not self.unreleased

    @property
    def minutes_left(self):
        return max(1, round((self.total - self.at) / 60))

    @property
    def action(self):
        if self.unreleased:
            return "Not out yet"
        if self.started:
            return f"Resume, {self.minutes_left} min left" if self.total else "Resume"
        return "Watch again" if self.watched else "Play"

    @property
    def side(self):
        """The right-hand end of a closed row."""
        if self.unreleased:
            return out_on(self.airs)
        if self.started and self.total:
            return f"{self.minutes_left} min left"
        return f"{max(1, round(self.total / 60))} min" if self.total else ""

    @property
    def percent(self):
        return min(100.0, 100.0 * self.at / self.total) if self.started and self.total else 0.0


class Season:
    """eps is None until they are loaded; count and seen are known before that."""

    def __init__(self, number, eps=None, count=0, seen=0):
        self.number, self.eps, self._count, self._seen = number, eps, count, seen

    @property
    def name(self):
        return f"Season {self.number}" if self.number else "Specials"

    @property
    def summary(self):
        count = self._count if self.eps is None else len(self.eps)
        seen = min(count, self._seen) if self.eps is None else sum(e.watched for e in self.eps)
        if count and seen == count:
            return "All watched"
        if seen:
            return f"{seen} of {count} watched"
        return "1 episode" if count == 1 else f"{count} episodes"


def in_order(seasons):
    """Specials last."""
    return sorted(seasons, key=lambda s: (s.number == 0, s.number))


def out_on(airs, today=None):
    """'2027-01-03' -> 'Out Jan 3', with the year when it is a long way off."""
    try:
        d = datetime.date(*(int(x) for x in airs[:10].split("-")))
    except (ValueError, TypeError):
        return "Not out yet"
    far = (d - (today or datetime.date.today())).days > 300
    return f"Out {d:%b} {d.day}" + (f", {d.year}" if far else "")


def next_index(eps):
    """The episode to watch: in progress (the latest), else the first unwatched, else the first."""
    going = [i for i, e in enumerate(eps) if e.started and not e.watched]
    if going:
        return max(going, key=lambda i: (eps[i].last, -i))
    return next((i for i, e in enumerate(eps) if not e.watched and not e.unreleased), 0)


def where_to_start(seasons):
    """(season index, episode index) for the whole show. Specials only when there is nothing else."""
    regular = [(i, s) for i, s in enumerate(seasons) if s.number] or list(enumerate(seasons))
    all_eps = [(i, j, e) for i, s in regular for j, e in enumerate(s.eps or [])]
    if not all_eps:
        return (regular[0][0] if regular else 0), 0
    i, j, _ = all_eps[next_index([e for _, _, e in all_eps])]
    return i, j


def shift(i, n):
    """How many rows the list moves from its usual place (the highlighted row second from the top).
    -1: the first row has none above it. 1 to 3: near the end the last rows stay on screen
    instead of leaving the bottom empty."""
    return (i - 1) - max(0, min(i - 1, n - 5))


# ---------------------------------------------------------------- text
# Kodi clips a long description without a mark, so it is broken into lines here.
# Marcellus advance widths, in 1/100 of the font size.
_W = dict(zip(map(chr, range(32, 127)), (
    30, 24, 33, 53, 46, 87, 77, 18, 30, 30, 36, 65, 20, 41, 20, 44, 81, 30, 53, 50, 57, 47, 56, 49, 54, 55, 24, 24,
    65, 65, 65, 40, 98, 68, 56, 68, 71, 49, 47, 74, 73, 26, 25, 65, 46, 102, 74, 81, 51, 81, 59, 46, 60, 71, 66, 101,
    70, 62, 64, 31, 44, 31, 50, 50, 50, 52, 58, 50, 60, 54, 32, 58, 57, 24, 24, 49, 24, 88, 57, 60, 58, 58, 39, 35,
    38, 57, 48, 75, 52, 50, 47, 31, 50, 31, 65)))
_W.update({"\u2019": 17, "\u2018": 17, "\u2026": 62, "\u2014": 100, "\u2013": 50, "\u201c": 31, "\u201d": 31})


def width(text, size):
    return sum(_W.get(c, 60) for c in text) * size / 100


def wrap(text, room, size, most=3):
    """Up to `most` lines that fit in `room` pixels; the last one ends in an ellipsis if more follows."""
    room *= 0.98  # rounding of each letter's place
    words, lines = (text or "").split(), []
    while words and len(lines) < most:
        n = 1
        while n < len(words) and width(" ".join(words[:n + 1]), size) <= room:
            n += 1
        if len(lines) == most - 1 and n < len(words):
            while n > 1 and width(" ".join(words[:n]) + "\u2026", size) > room:
                n -= 1
            return lines + [" ".join(words[:n]).rstrip(" ,.;:") + "\u2026"]
        lines.append(" ".join(words[:n]))
        words = words[n:]
    return lines


# ---------------------------------------------------------------- Jellyfin

def _num(v):
    return int(v or 0)


def from_jellyfin(items, still, ticks=10_000_000, today=None):
    """Every season of a show from Shows/{id}/Episodes. `still` makes a picture address from an item."""
    today = today or datetime.date.today().isoformat()
    by = {}
    for it in items:
        airs = (it.get("PremiereDate") or "")[:10]
        missing = it.get("LocationType") == "Virtual"  # the server knows of it but has no file
        if missing and not airs > today:
            continue  # can't be played, and isn't coming either
        ud, s = it.get("UserData") or {}, _num(it.get("ParentIndexNumber"))
        by.setdefault(s, []).append(Episode(
            s, _num(it.get("IndexNumber")), it.get("Name") or "", it.get("Overview") or "",
            total=_num(it.get("RunTimeTicks")) / ticks, at=_num(ud.get("PlaybackPositionTicks")) / ticks,
            still=still(it), watched=bool(ud.get("Played")), last=ud.get("LastPlayedDate") or "",
            airs=airs, unreleased=missing, item=it.get("Id") or ""))
    for eps in by.values():
        eps.sort(key=lambda e: (e.number == 0, e.number))
        for i, e in enumerate(eps):
            e.number = e.number or i + 1
    return in_order([Season(n, eps) for n, eps in by.items()])


# ---------------------------------------------------------------- TMDb, with Trakt's marks

def trakt_marks(progress, playback, tmdb_id):
    """({(season, episode)} watched, {(season, episode): (percent, when)} in progress)."""
    seen = {(s["number"], e["number"]) for s in (progress or {}).get("seasons") or []
            for e in s.get("episodes") or [] if e.get("completed")}
    going = {}
    for r in playback or []:
        ep = r.get("episode") or {}
        if str(((r.get("show") or {}).get("ids") or {}).get("tmdb")) == str(tmdb_id):
            going[(ep.get("season"), ep.get("number"))] = (float(r.get("progress") or 0), r.get("paused_at") or "")
    return seen, going


def from_details(details, seen=()):
    """The rail from a show's TMDb details, before any season's episodes are loaded."""
    out = []
    for s in details.get("seasons") or []:
        n = _num(s.get("season_number"))
        if s.get("episode_count"):
            out.append(Season(n, count=s["episode_count"], seen=sum(1 for k in seen if k[0] == n)))
    return in_order(out)


def first_season(seasons, details, seen, going):
    """Index of the season holding the episode to watch next, before the episodes are loaded."""
    at = {s.number: i for i, s in enumerate(seasons)}
    live = [(when, k) for k, (pct, when) in going.items() if k[0] in at and k[0] and k not in seen]
    if live:
        return at[max(live)[1][0]]
    aired = (details.get("last_episode_to_air") or {})
    last = (_num(aired.get("season_number")), _num(aired.get("episode_number")))
    for i, s in enumerate(seasons):
        if not s.number or (last[0] and s.number > last[0]):
            continue
        count = min(s._count, last[1]) if s.number == last[0] else s._count
        if sum(1 for k in seen if k[0] == s.number) < count:
            return i
    return 0


def tmdb_episodes(data, details, still, seen=(), going=None, today=None):
    """One season's episodes from /tv/{id}/season/{n}."""
    today, going = today or datetime.date.today().isoformat(), going or {}
    aired = details.get("last_episode_to_air") or {}
    last = (_num(aired.get("season_number")), _num(aired.get("episode_number")))
    out = []
    for e in data.get("episodes") or []:
        k = (_num(e.get("season_number", data.get("season_number"))), _num(e.get("episode_number")))
        airs = e.get("air_date") or ""
        # no date: announced only, unless the show is already past it (old specials often have none)
        soon = airs > today if airs else bool(k[0] and last[0] and k > last)
        total = _num(e.get("runtime")) * 60 or _num((details.get("episode_run_time") or [0])[0]) * 60
        pct, when = going.get(k, (0, ""))
        out.append(Episode(k[0], k[1], e.get("name") or f"Episode {k[1]}", e.get("overview") or "",
                           total=total, at=total * pct / 100, still=still(e), watched=k in seen, last=when,
                           airs=airs, unreleased=soon))
    return out
