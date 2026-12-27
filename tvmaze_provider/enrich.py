"""What TVmaze doesn't have, for shows to look like Plex's own.

TVmaze has no ratings Plex can show, no taglines, and no theme songs of
its own. Plex's own TV agent shows all three. Each comes from a source
that has it (from TheTVDB-Provider's :dev, where it is #25):

    ratings   Plex's metadata service (PLEX_TOKEN): the IMDb, Rotten
              Tomatoes and TMDB ratings Plex's agent shows, for the same
              show by its TheTVDB or IMDb id. Else TMDB's own rating
              (TMDB_API_KEY). PLEX_RATINGS and TMDB_RATINGS turn each off.
              Episodes: TMDB's, in aired order only, and only when TMDB's
              episode aired the same day as TVmaze's (TVmaze numbers a
              daily show's seasons by year, TMDB doesn't).
    tagline   TMDB (in the library's language). TMDB_TAGLINES.
    theme     Plex's service: its record carries a signed link to the
              theme on tvthemes.plexapp.com, which refuses plain requests.
              PLEX_THEME_MUSIC.

TheTVDB-Provider tested against PMS 1.43.6 (2026-12-27): Plex keeps a
provider's Rating array on shows and episodes and draws the imdb,
themoviedb and rottentomatoes images; it keeps tagline and theme.

TVmaze has no TMDB ids: TMDB's show is found by the TheTVDB or IMDb id
(tmdbmeta.find_show).

Everything is cached for a day, misses too, and a failure only means the
item goes without: it never fails a response.
"""
import logging

from .cache_core import Cache, MISSING, NEGATIVE
from .config import config
from . import cache_store, mapping, plexmeta, tmdbmeta

log = logging.getLogger(__name__)

TTL = 24 * 3600
_cache = Cache(max_entries=config.cache_max_entries,
               store=cache_store.shared(config), namespace='enrich')

# Rating images Plex's apps draw; anything else Plex stores but never shows.
RATING_PREFIXES = ('imdb://', 'themoviedb://', 'rottentomatoes://')


def _cached(key, fetch):
    found = _cache.get(key, TTL)
    if found is NEGATIVE:
        return None
    if found is not MISSING:
        return found
    try:
        value = fetch()
    except Exception:       # an extra is never worth a failed response
        log.warning('%s failed', key[0], exc_info=True)
        return None
    _cache.put(key, value if value is not None else NEGATIVE)
    return value


def cache_clear():
    _cache.clear()


def _ids(tvdb_id, imdb_id):
    tvdb_id = mapping.text_of(tvdb_id).strip()
    imdb_id = mapping.text_of(imdb_id).strip()
    return (tvdb_id if tvdb_id.isdigit() else '',
            imdb_id if imdb_id.startswith('tt') and imdb_id[2:].isdigit()
            else '')


def ids_of(show):
    """(TheTVDB id, IMDb id) of a TVmaze show, as strings or ''."""
    externals = (show or {}).get('externals') or {}
    return _ids(externals.get('thetvdb'), externals.get('imdb'))


# ------------------------------------------------------------- sources

def plex_record(tvdb_id=None, imdb_id=None):
    """Plex's record for a show, by its TheTVDB id, else its IMDb id."""
    if not config.plex_token:
        return None
    tvdb_id, imdb_id = _ids(tvdb_id, imdb_id)
    for guid in ('tvdb://%s' % tvdb_id if tvdb_id else '',
                 'imdb://%s' % imdb_id if imdb_id else ''):
        if not guid:
            continue
        found = _cached(('plexrec', 'show', guid),
                        lambda g=guid: plexmeta.record_by_guid('show', g))
        if found:
            return found
    return None


def tmdb_id_for(tvdb_id=None, imdb_id=None):
    """TMDB's id for a show TVmaze knows by these ids, or None."""
    if not config.tmdb_key:
        return None
    tvdb_id, imdb_id = _ids(tvdb_id, imdb_id)
    if not tvdb_id and not imdb_id:
        return None
    return _cached(('tmdbid', tvdb_id, imdb_id),
                   lambda: tmdbmeta.find_show(tvdb_id, imdb_id))


def tmdb_details(tmdb_id):
    """TMDB's plain show details, in the library's language."""
    if not config.tmdb_key or not tmdb_id:
        return None
    return tmdbmeta.get('tv/%s' % tmdb_id, {'language': tmdbmeta.language()})


def _plex_ratings(record):
    out = []
    for row in (record or {}).get('Rating') or []:
        if not isinstance(row, dict):
            continue
        image = mapping.text_of(row.get('image'))
        if not image.startswith(RATING_PREFIXES):
            continue
        try:
            value = round(float(row.get('value')), 1)
        except (TypeError, ValueError):
            continue
        entry = {'image': image, 'type': row.get('type') or 'audience',
                 'value': value}
        if entry not in out:
            out.append(entry)
    return out


def tmdb_rating(data):
    """TMDB's vote average as a Plex Rating entry, or None."""
    if not isinstance(data, dict) or not data.get('vote_count'):
        return None
    try:
        value = round(float(data.get('vote_average')), 1)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return {'image': 'themoviedb://image.rating', 'type': 'audience',
            'value': value}


# ------------------------------------------------------------ for items

def show_ratings(tvdb_id=None, imdb_id=None, tmdb_id=None):
    """A Plex Rating array for a show, from Plex's service, else TMDB, in
    the order PLEX_RATINGS and TMDB_RATINGS leave on. `tmdb_id` when it's
    known (a show served from TMDB); else it's looked up."""
    for source in config.rating_sources:
        if source == 'plex':
            found = _plex_ratings(plex_record(tvdb_id, imdb_id))
            if found:
                return found
        elif source == 'tmdb':
            show = tmdb_id or tmdb_id_for(tvdb_id, imdb_id)
            entry = tmdb_rating(tmdb_details(show))
            if entry:
                return [entry]
    return []


def episode_rating(show, season_no, number, aired=''):
    """TMDB's rating for a TVmaze episode, by its aired season and number,
    or []. Only when TMDB's episode aired on the same day: TVmaze numbers
    some seasons differently (a daily show's by year), and a rating from
    another episode would be wrong in a way nobody notices."""
    if 'tmdb' not in config.rating_sources or not config.tmdb_key:
        return []
    if season_no is None or number is None or not aired:
        return []
    tmdb_id = tmdb_id_for(*ids_of(show))
    if not tmdb_id:
        return []
    season = tmdbmeta.get('tv/%s/season/%d' % (tmdb_id, int(season_no)),
                          {'language': tmdbmeta.language()})
    for ep in (season or {}).get('episodes') or []:
        if isinstance(ep, dict) and ep.get('episode_number') == number:
            if mapping.text_of(ep.get('air_date'))[:10] != aired[:10]:
                return []
            entry = tmdb_rating(ep)
            return [entry] if entry else []
    return []


def tagline(show):
    """A TVmaze show's tagline from TMDB, or ''."""
    if not config.tmdb_taglines or not config.tmdb_key:
        return ''
    tmdb_id = tmdb_id_for(*ids_of(show))
    return mapping.text_of((tmdb_details(tmdb_id) or {})
                           .get('tagline')).strip()


def theme(tvdb_id=None, imdb_id=None):
    """The signed link to a show's theme on Plex's theme library, or ''."""
    if not config.theme_music:
        return ''
    link = mapping.text_of((plex_record(tvdb_id, imdb_id) or {})
                           .get('theme'))
    return link if link.startswith('https://') else ''
