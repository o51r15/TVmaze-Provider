"""TVmaze client: paced requests, 429 handling, tiered caching.

TVmaze's public API needs no authentication. Two things shape this
client instead:

* **Rate limit.** At least 20 calls per 10 seconds per IP, and a 429 past
  that. Calls are paced in-process so a full show (show, cast, images,
  seasons, episodes, alternate lists) does not trip it, and a 429 that
  arrives anyway is waited out and retried. A 429 is never cached and
  never reported upstream as 'not found'.
* **Lookups redirect.** /lookup/shows answers 301 to /shows/:id, which
  requests follows. A 404 there means TVmaze has no show with that id.

Caching tiers:

    episode lists    a day
    everything else  an hour   (TVmaze itself caches most output 60 min)
    known-missing    5 min
"""
import collections
import logging
import threading
import time

import requests

from . import cache_store
from .cache_core import Cache, MISSING, NEGATIVE
from .config import config

log = logging.getLogger(__name__)

_local = threading.local()
_cache = Cache(max_entries=config.cache_max_entries,
               store=cache_store.shared(config), namespace='tvmaze')

_auth = {'disabled': False}


def _session():
    sess = getattr(_local, 'session', None)
    if sess is None:
        sess = requests.Session()
        sess.headers.update({'Accept': 'application/json',
                             'User-Agent': config.user_agent})
        _local.session = sess
    return sess


def auth_configured():
    return bool(config.api_user and config.api_key)


def _auth_tuple():
    if auth_configured() and not _auth['disabled']:
        return (config.api_user, config.api_key)
    return None


def cache_stats():
    stats = _cache.stats()
    stats.update({
        'ttl': config.cache_ttl,
        'episodeTtl': config.episode_cache_ttl,
        'negativeTtl': config.negative_cache_ttl,
        'rateLimited': _pacer.limited,
    })
    store = _cache.store
    stats['file'] = store.stats() if store is not None else {'enabled': False}
    return stats


def cache_clear():
    _cache.clear()
    _theme_down.update(until=0.0, warned=None)
    _busy['until'] = 0.0


# --------------------------------------------------------------------- pacing

class Pacer(object):
    """Sliding-window limit on upstream calls, shared by all threads."""

    def __init__(self):
        self._lock = threading.Lock()
        self._calls = collections.deque()
        self.limited = 0

    def wait(self):
        limit = max(1, config.rate_limit)
        window = max(1, config.rate_window)
        while True:
            with self._lock:
                now = time.monotonic()
                while self._calls and now - self._calls[0] >= window:
                    self._calls.popleft()
                if len(self._calls) < limit:
                    self._calls.append(now)
                    return
                delay = window - (now - self._calls[0])
            time.sleep(max(0.05, delay))


_pacer = Pacer()


# Until when TVmaze asked to be left alone.
_busy = {'until': 0.0}


def busy_for():
    """Seconds TVmaze still wants to be left alone, or 0."""
    left = _busy['until'] - time.monotonic()
    return int(left) + 1 if left > 0 else 0


def _retry_after(resp, attempt):
    raw = resp.headers.get('Retry-After') if resp is not None else None
    try:
        return min(max(float(raw), 0.5), 30.0)
    except (TypeError, ValueError):
        return min(2 ** attempt, 10)


# ------------------------------------------------------------------- requests

def get_json(path, params=None, ttl=None):
    """GET a path and return the decoded JSON body, or None.

    None covers every failure - timeout, 5xx, 404, a 429 that would not
    clear. Callers must turn that into an error status and never into an
    empty success: Plex treats an empty 200 container as authoritative.
    """
    path = path.lstrip('/')
    if ttl is None:
        ttl = config.cache_ttl
    key = (path, tuple(sorted((params or {}).items())))

    cached = _cache.get(key, ttl)
    if cached is NEGATIVE:
        return None
    if cached is not MISSING:
        return cached

    lock = _cache.key_lock(key)
    with lock:
        cached = _cache.get(key, ttl)
        if cached is NEGATIVE:
            _cache.coalesced += 1
            return None
        if cached is not MISSING:
            _cache.coalesced += 1
            return cached
        return _fetch(path, params, key)


def _fetch(path, params, key):
    url = '%s/%s' % (config.api_base.rstrip('/'), path)
    last = None
    attempts = max(1, config.retries)
    attempt = 0
    while attempt < attempts:
        _pacer.wait()
        try:
            _cache.upstream_calls += 1
            resp = _session().get(url, params=params, auth=_auth_tuple(),
                                  timeout=config.timeout)
        except requests.RequestException as exc:
            last = str(exc)
            _cache.upstream_errors += 1
            time.sleep(min(2 ** attempt, 8))
            attempt += 1
            continue

        if resp.status_code == 429:
            # Wait it out. Does not count as a failed attempt more than
            # once per pause, and is never cached.
            _pacer.limited += 1
            delay = _retry_after(resp, attempt)
            attempt += 1
            _busy['until'] = time.monotonic() + delay
            if attempt >= attempts:
                # Asked often enough: the caller is told how long to wait
                # instead of waiting for nothing here.
                last = 'HTTP 429'
                break
            log.info('%s -> 429; waiting %.1fs', path, delay)
            time.sleep(delay)
            last = 'HTTP 429'
            continue

        if resp.status_code == 401 and _auth_tuple():
            # Bad optional credentials should not take the provider down:
            # the public API does not need them.
            log.error('TVmaze rejected TVMAZE_API_USER/TVMAZE_API_KEY; '
                      'continuing without them')
            _auth['disabled'] = True
            continue

        if resp.status_code == 404:
            _cache.put(key, NEGATIVE)
            return None

        if resp.status_code >= 500:
            last = 'HTTP %s' % resp.status_code
            _cache.upstream_errors += 1
            time.sleep(min(2 ** attempt, 8))
            attempt += 1
            continue

        if resp.status_code != 200:
            log.warning('%s -> HTTP %s', path, resp.status_code)
            _cache.put(key, NEGATIVE)
            return None

        try:
            body = resp.json()
        except ValueError:
            log.warning('%s -> non-JSON body', path)
            _cache.upstream_errors += 1
            return None

        if body is None:
            _cache.put(key, NEGATIVE)
            return None
        _cache.put(key, body)
        return body

    # Transport, 5xx or 429 failure: deliberately not cached as negative.
    log.warning('%s failed after %d attempts: %s', path, attempts, last)
    return None


def _as_list(data):
    return data if isinstance(data, list) else ([] if data is not None
                                                else None)


def _as_dict(data):
    return data if isinstance(data, dict) else None


# ------------------------------------------------------------------ endpoints

# No show is named anything this long. TVmaze answers a query of a few
# hundred characters with 414 (as of December 2026), and callers other
# than Plex (a torrent indexer, say) send whole release names.
MAX_QUERY = 200


def search_text(query):
    """The query as sent: cut to MAX_QUERY characters, at a word."""
    text = (query or '').strip()
    if len(text) <= MAX_QUERY:
        return text
    cut = text[:MAX_QUERY + 1].rsplit(None, 1)[0]
    return (cut if cut and len(cut) <= MAX_QUERY else text[:MAX_QUERY]).strip()


def search(query):
    """-> [show, ...] best first (each with `_score`), or None on failure.

    A search TVmaze refused outright (a 4xx such as 400 or 414) is no
    results, not a failure: asking again can't change the answer, and a
    failure becomes a 503 that Plex and other callers retry."""
    params = {'q': search_text(query)}
    data = get_json('search/shows', params)
    if data is None:
        if _cache.peek(('search/shows', tuple(sorted(params.items())))) \
                is NEGATIVE:
            return []
        return None
    out = []
    for row in data if isinstance(data, list) else []:
        show = row.get('show') if isinstance(row, dict) else None
        if isinstance(show, dict) and show.get('id'):
            show = dict(show)
            show['_score'] = row.get('score')
            out.append(show)
    return out


def akas(show_id):
    """A show's other names ([{name, country}]), or None on failure.

    Search rows carry only the main name, so a Japanese title or a
    translation can only be checked against these."""
    return _as_list(get_json('shows/%s/akas' % show_id))


def lookup(thetvdb=None, imdb=None):
    """A show by its TheTVDB or IMDb id, or None."""
    if thetvdb:
        params = {'thetvdb': thetvdb}
    elif imdb:
        params = {'imdb': imdb}
    else:
        return None
    return _as_dict(get_json('lookup/shows', params))


def show(show_id):
    return _as_dict(get_json('shows/%s' % show_id))


def show_missing(show_id):
    """True when TVmaze said it has no such show (a 404, remembered), as
    against not answering. Call after show() returned None."""
    return _cache.peek(('shows/%s' % show_id, ())) is NEGATIVE


def cast(show_id):
    return _as_list(get_json('shows/%s/cast' % show_id)) or []


def crew(show_id):
    return _as_list(get_json('shows/%s/crew' % show_id)) or []


def images(show_id):
    return _as_list(get_json('shows/%s/images' % show_id)) or []


def seasons(show_id):
    return _as_list(get_json('shows/%s/seasons' % show_id))


def episodes(show_id):
    """Aired-order episode list including specials, or None on failure."""
    return _as_list(get_json('shows/%s/episodes' % show_id,
                             {'specials': 1},
                             ttl=config.episode_cache_ttl))


def alternate_lists(show_id):
    return _as_list(get_json('shows/%s/alternatelists' % show_id,
                             ttl=config.episode_cache_ttl))


def alternate_episodes(list_id):
    """An alternate list's entries, each with its episode embedded."""
    return _as_list(get_json('alternatelists/%s/alternateepisodes' % list_id,
                             {'embed': 'episodes'},
                             ttl=config.episode_cache_ttl))


EPISODE_EMBEDS = ('show', 'guestcast', 'guestcrew')


def episode(episode_id):
    """An episode with its show, guest cast and guest crew embedded, or
    None. One call either way, so the guests come free."""
    return _as_dict(get_json('episodes/%s' % episode_id,
                             {'embed[]': EPISODE_EMBEDS},
                             ttl=config.episode_cache_ttl))


# When Plex's theme library refuses us as a whole (as of December 2026 it
# answers every request with a Cloudflare block page), it is left alone
# for a while instead of being asked again for every show.
_theme_down = {'until': 0.0, 'warned': None}
PLEX_THEMES_HOST = 'tvthemes.plexapp.com'


def episode_missing(episode_id):
    """True when TVmaze said it has no such episode (a 404, remembered),
    as against not answering. Call after episode() returned None."""
    key = ('episodes/%s' % episode_id,
           tuple(sorted({'embed[]': EPISODE_EMBEDS}.items())))
    return _cache.peek(key) is NEGATIVE


def episode_cached(episode_id):
    """episode() only if it's already cached (memory or the cache file),
    else None. Never calls TVmaze."""
    key = ('episodes/%s' % episode_id,
           tuple(sorted({'embed[]': EPISODE_EMBEDS}.items())))
    found = _cache.get(key, config.episode_cache_ttl)
    if found is MISSING or found is NEGATIVE:
        return None
    return _as_dict(found)


def theme_url(tvdb_id):
    """Plex's theme song for a show, or None.

    Plex's theme library is keyed by the TheTVDB id, and Plex's provider
    docs use exactly this URL for a show's `theme`. Not every show has one,
    so the URL is checked first and the answer, either way, is remembered
    for TVMAZE_THEME_CACHE_TTL. A timeout or server error isn't
    remembered: no theme this time, another try on the next refresh.
    This isn't a TVmaze call, so it skips the pacer.

    Only an audio answer counts. A block page (HTTP 403, or a 200 that is
    HTML) is no theme, and pauses the checks for TVMAZE_NEGATIVE_CACHE_TTL
    so a refresh doesn't wait on one refused request per show.
    """
    if not config.theme_music or not tvdb_id:
        return None
    # Plex's own library refuses plain requests (December 2026); its
    # themes come through PLEX_TOKEN instead (enrich.theme). Checking it
    # here would only cost one refused request per show and a warning.
    if PLEX_THEMES_HOST in config.theme_base.lower():
        return None
    url = '%s/%s.mp3' % (config.theme_base.rstrip('/'), tvdb_id)
    key = ('theme', url)
    cached = _cache.get(key, config.theme_cache_ttl)
    if cached is not MISSING and cached is not NEGATIVE:
        return cached or None
    now = time.monotonic()
    if now < _theme_down['until']:
        return None
    try:
        resp = _session().head(url, timeout=min(config.timeout, 10),
                               allow_redirects=True,
                               headers={'Accept': 'audio/*, */*'})
        if resp.status_code == 405:
            resp = _session().get(url, timeout=min(config.timeout, 10),
                                  headers={'Range': 'bytes=0-0',
                                           'Accept': 'audio/*, */*'},
                                  stream=True)
            resp.close()
    except requests.RequestException as exc:
        log.debug('theme check for %s failed: %s', tvdb_id, exc)
        return None
    kind = (resp.headers.get('Content-Type') or '').lower() \
        if hasattr(resp, 'headers') and resp.headers else ''
    blocked = resp.status_code in (401, 403, 429) or (
        resp.status_code in (200, 206) and kind.startswith('text/'))
    if blocked:
        _theme_down['until'] = now + max(60, config.negative_cache_ttl)
        warned = _theme_down['warned']
        # Monotonic time starts near 0 on a fresh boot, so 'never' is None.
        if warned is None or now - warned > 3600:
            _theme_down['warned'] = now
            log.warning('theme music: %s refused the request (HTTP %s, %s); '
                        'no themes for now. TVMAZE_THEME_MUSIC=false turns '
                        'the checks off.', config.theme_base,
                        resp.status_code, kind or 'no content type')
        return None
    if resp.status_code in (200, 206):
        _cache.put(key, url)
        return url
    if resp.status_code == 404:
        _cache.put(key, '')
        return None
    log.debug('theme check for %s: HTTP %s', tvdb_id, resp.status_code)
    return None
