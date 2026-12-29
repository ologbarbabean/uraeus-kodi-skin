"""'Surprise me': 21 picks from TMDb, different on every load.
Each row holds 7 titles, at least 3 of them TV shows: 3 or 4 shows, the
rest movies, mixed together.

  best    7 drawn from the 80 top-rated movies and 80 top-rated shows of the last 3 months
  fresh   7 picked at random from everything else released in the same window:
          the Wildcards idea limited to 90 days, minus the whole Best pool so the two rows never
          overlap ("Fresh picks"; dropped "Worst of" as too negative)
  random  7 picked at random from TMDb's entire catalogue (any year, any fame): 3 drawn from
          show ids only, the other 4 from all ids

Best and Fresh picks only ever hold titles released in the last 90 days, so nothing older shows there.
Pool sizes (rule: a title you just saw comes back on the next load about 5% of the
time in Best, and at most 0.1% of the time in Wildcards):
  If k titles are drawn uniformly from a pool of N, any one title shows again with
  probability k / N.
  Best:       k <= 4 per media type, 4 / N = 5%    ->  N = 80 per list (movies, shows)
  Fresh:      k <= 4 per media type from every title of the last 90 days with a poster
              (thousands), so well under 5%
  Wildcards:  k = 7 from the whole catalogue (about 1.9 million movie ids and 345,000 show
              ids in Dec 2026, about half of them usable) -> far below 0.1%

Checked against TMDb on 2026-12-09 with a 5-vote floor and a 90-day window:
394 movies and 257 shows qualify. Each needs 160 (top 80 + bottom 80, no overlap), so the pools
fill. For the wildcards: 6,000 movies (300 pages of the most popular with 100+ votes) plus
2,000 shows (100 pages with 50+ votes). TMDb serves up to 500 pages per query, so both fit.

TMDb answers are cached (6 h), so only the first Best load of the day makes all the calls.
Plain TMDb discover calls: it runs the same on Android, LibreELEC and desktop.
"""
import datetime
import random

from . import tmdb

WINDOW_DAYS = 90
MIN_VOTES = 5
ROW = 7               # titles per row
MIN_TV = 3            # at least this many shows in each row
POOL = 80             # at most 4 per media type: 4 / 80 = 5%
PAGE = 20             # TMDb results per page

WILD_PICKS = ROW
WILD_TRIES = 3       # random ids per slot; about half are usable
DATE_KEY = {"movie": "primary_release_date", "tv": "first_air_date"}


def _rated(media, order):
    """The POOL top ('desc') or bottom ('asc') rated titles of the last WINDOW_DAYS."""
    today = datetime.date.today()
    since = today - datetime.timedelta(days=WINDOW_DAYS)
    k = DATE_KEY[media]
    out = []
    for page in range(1, POOL // PAGE + 1):
        res = tmdb.discover(media, page=page, **{
            f"{k}.gte": since.isoformat(), f"{k}.lte": today.isoformat(),
            "vote_count.gte": MIN_VOTES, "sort_by": f"vote_average.{order}"})
        out += [r for r in res if r.get("poster_path")]
        if len(res) < PAGE:
            break
    return out[:POOL]


def _window(media):
    today = datetime.date.today()
    k = DATE_KEY[media]
    return {f"{k}.gte": (today - datetime.timedelta(days=WINDOW_DAYS)).isoformat(),
            f"{k}.lte": today.isoformat()}


def _split(rng):
    """How many of each a row gets: 3 or 4 shows, movies for the rest."""
    tv = rng.choice((MIN_TV, MIN_TV + 1))
    return {"movie": ROW - tv, "tv": tv}


def _mix(picks, rng):
    out = picks["movie"] + picks["tv"]
    rng.shuffle(out)
    return out


def fresh(rng):
    """Random titles from everything released in the window, except the Best pool."""
    want = _split(rng)
    picks = {}
    for media in ("movie", "tv"):
        n = want[media]
        best_pool = {r["id"] for r in _rated(media, "desc")}
        first = tmdb.get(f"/discover/{media}", include_adult="false", page=1, **_window(media))
        pages = min(int(first.get("total_pages") or 1), 500)  # TMDb serves at most 500 pages
        got, seen = [], set()
        for page in rng.sample(range(1, pages + 1), min(pages, n * 2)):
            res = [r for r in tmdb.discover(media, page=page, **_window(media))
                   if r.get("poster_path") and r["id"] not in seen and r["id"] not in best_pool]
            if res:
                r = rng.choice(res)
                seen.add(r["id"])
                got.append(r)
            if len(got) >= n:
                break
        for r in got:
            r["media_type"] = media
        picks[media] = got
    return _mix(picks, rng)


def ranked(order, rng):
    want = _split(rng)
    picks = {}
    for media in ("movie", "tv"):
        pool = _rated(media, order)
        picks[media] = rng.sample(pool, min(want[media], len(pool)))
        for r in picks[media]:
            r["media_type"] = media
    return _mix(picks, rng)


def _latest_id(media):
    return int(tmdb.get(f"/{media}/latest", ttl=tmdb.DAY)["id"])


def _usable(media, tid):
    try:
        d = tmdb.get(f"/{media}/{tid}")
    except Exception:  # 404: the id was never used or was deleted
        return None
    if d.get("adult") or not d.get("poster_path"):
        return None
    d["media_type"] = media
    return d


def wildcards(rng):
    from concurrent.futures import ThreadPoolExecutor
    top = {m: _latest_id(m) for m in ("movie", "tv")}
    total = top["movie"] + top["tv"]
    shows = [("tv", rng.randint(1, top["tv"])) for _ in range(MIN_TV * WILD_TRIES * 2)]
    anyid = []
    for _ in range((WILD_PICKS - MIN_TV) * WILD_TRIES):
        n = rng.randint(1, total)  # uniform over every id TMDb has handed out
        anyid.append(("movie", n) if n <= top["movie"] else ("tv", n - top["movie"]))
    with ThreadPoolExecutor(8) as pool:
        tv = [d for d in pool.map(lambda x: _usable(*x), shows) if d][:MIN_TV]
        rest = [d for d in pool.map(lambda x: _usable(*x), anyid) if d]
    seen = {d["id"] for d in tv}
    rest = [d for d in rest if not (d["media_type"] == "tv" and d["id"] in seen)]
    out = tv + rest[:WILD_PICKS - len(tv)]
    rng.shuffle(out)
    return out


def picks(part, seed=0):
    # each row gets its own stream from the same press, so the rows don't mirror each other
    rng = random.Random(f"{seed}:{part}")
    if part == "best":
        return ranked("desc", rng)
    if part in ("fresh", "worst"):
        return fresh(rng)
    return wildcards(rng)
