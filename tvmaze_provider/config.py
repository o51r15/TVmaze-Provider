"""Configuration for the TVmaze custom metadata provider.

Everything is read from environment variables: the Plex metadata provider
API has no Plex-side preferences UI, so there is nowhere else to put
settings.

Differences from the TheTVDB provider worth knowing:

* TVmaze's public API needs **no key**. TVMAZE_API_USER and
  TVMAZE_API_KEY are optional, for Premium members who want their
  requests sent as themselves. Leave both blank and everything still works.
* TVmaze rate limits by IP (at least 20 calls every 10 seconds) and
  answers 429 past that, so requests are paced in-process and a 429 is
  waited out rather than treated as a failure.
* TVmaze has no absolute order. The orders a show can offer are aired
  plus whatever alternate lists TVmaze has for it (DVD release, verbatim,
  premiere orders).
"""
import os
import sys


def truthy(value):
    """One definition of true, for env flags and query parameters alike."""
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on')


def _bool(name, default=False):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return truthy(raw)


def _str(name, default=''):
    val = os.environ.get(name)
    return default if val is None else val


def _bool_renamed(name, old_name, default=False):
    """A switch under its current name, else the name it had before."""
    if os.environ.get(name) is not None:
        return _bool(name, default)
    return _bool(old_name, default)


FALLBACK_SOURCES = ('tmdb', 'plex')


def _fallback_order(raw):
    """TVMAZE_FALLBACK as a list of sources, in order, no repeats. Unset:
    TMDB then Plex. "off" (or anything unknown) gives none."""
    if raw is None:
        return list(FALLBACK_SOURCES)
    out = []
    for name in raw.replace(';', ',').split(','):
        name = name.strip().lower()
        if name in FALLBACK_SOURCES and name not in out:
            out.append(name)
    return out


def _int(name, default):
    """An int setting that falls back instead of killing the process."""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == '':
        return default
    try:
        return int(raw.strip())
    except ValueError:
        sys.stderr.write(
            '%s=%r is not a number; using %d\n' % (name, raw, default))
        return default


class Config(object):
    # --- upstream ---
    api_base = _str('TVMAZE_API_BASE', 'https://api.tvmaze.com')
    # Optional. Premium members can send their username and API key; the
    # public endpoints this provider uses work without them.
    api_user = _str('TVMAZE_API_USER')
    api_key = _str('TVMAZE_API_KEY')
    user_agent = _str('TVMAZE_USER_AGENT',
                      'tvmaze-provider (+https://github.com/o51r15/'
                      'TVmaze-Provider)')
    timeout = _int('TVMAZE_TIMEOUT', 30)
    retries = _int('TVMAZE_RETRIES', 3)
    # TVmaze allows at least 20 calls per 10 seconds per IP.
    rate_limit = _int('TVMAZE_RATE_LIMIT', 20)
    rate_window = _int('TVMAZE_RATE_WINDOW', 10)
    cache_ttl = _int('TVMAZE_CACHE_TTL', 3600)
    # Episode lists change rarely and are what Plex asks for most.
    episode_cache_ttl = _int('TVMAZE_EPISODE_CACHE_TTL', 86400)
    # Plex retries a failed lookup hard; remember absences briefly.
    negative_cache_ttl = _int('TVMAZE_NEGATIVE_CACHE_TTL', 300)
    cache_max_entries = _int('TVMAZE_CACHE_MAX_ENTRIES', 2000)
    # Optional: also keep the cache in this SQLite file, so a restart or an
    # update doesn't start cold (and doesn't spend TVmaze's rate limit
    # fetching everything again). Empty (the default) keeps it in memory
    # only, exactly as before. Same TTLs either way. Capped by size, oldest
    # dropped first; entries are compressed.
    cache_file = _str('TVMAZE_CACHE_FILE', '').strip()
    cache_file_max_mb = max(1, _int('TVMAZE_CACHE_FILE_MAX_MB', 500))

    # --- provider identity ---
    identifier = _str('TVMAZE_IDENTIFIER', 'tv.plex.agents.custom.tvmaze')
    title = _str('TVMAZE_TITLE', 'TVmaze')
    version = _str('TVMAZE_VERSION', '1.2.1')

    # --- ordering ---
    # Only list an alternate order when it contains every released regular
    # episode. Off lists partial orders too.
    full_orders_only = _bool('TVMAZE_FULL_ORDERS_ONLY', False)

    # --- specials ---
    # TVmaze specials have no episode number. When included they go in
    # season 0, numbered in air-date order.
    include_specials = _bool('TVMAZE_INCLUDE_SPECIALS', True)
    # TVmaze marks recaps, previews and the like as "insignificant".
    insignificant_specials = _bool('TVMAZE_INSIGNIFICANT_SPECIALS', False)

    # --- matching ---
    max_results = _int('TVMAZE_MAX_RESULTS', 20)
    max_page_size = _int('TVMAZE_MAX_PAGE_SIZE', 500)
    match_by_id_hint = _bool('TVMAZE_MATCH_BY_ID_HINT', True)
    match_by_filename = _bool('TVMAZE_MATCH_BY_FILENAME', True)
    strip_path = _bool('TVMAZE_STRIP_PATH', True)

    # --- metadata shaping ---
    include_cast = _bool('TVMAZE_INCLUDE_CAST', True)
    # Creators, writers, directors and producers, each under their own
    # heading. Other crew (casting, art direction, associate producers)
    # has no Plex heading and is never sent.
    include_crew = _bool('TVMAZE_INCLUDE_CREW', True)
    # Guest stars, directors and writers on episodes in season lists, which
    # is how Plex loads episodes on a show refresh. One extra TVmaze call
    # per episode, cached a day, at TVmaze's rate limit (about two a
    # second), so each request spends at most TVMAZE_EPISODE_PEOPLE_BUDGET
    # seconds on them and answers with what it has; the rest come with
    # later refreshes as the cache fills. A single-episode refresh always
    # gets them. Set false to save the calls.
    episode_people = _bool('TVMAZE_EPISODE_PEOPLE', True)
    episode_people_budget = _int('TVMAZE_EPISODE_PEOPLE_BUDGET', 30)
    # Each episode also lists the show's main cast (TVmaze's cast list,
    # guest stars are separate) before its guest stars, as Plex's own TV
    # agent does. No extra calls: the show's cast is fetched for the show
    # anyway. Set false for guest stars only.
    episode_main_cast = _bool('TVMAZE_EPISODE_MAIN_CAST', True)
    # Theme music from Plex's own theme library, for shows TVmaze has a
    # TheTVDB id for. Since December 2026 tvthemes.plexapp.com refuses
    # plain requests, but Plex's metadata service hands out a signed link
    # to the same file for each show, so with PLEX_TOKEN set the theme
    # comes that way (see enrich.py). Without a token there is nothing to
    # fetch. PLEX_THEME_MUSIC; TVMAZE_THEME_MUSIC, its old name, still
    # works. From TheTVDB-Provider (in its :dev, for 1.5.0).
    theme_music = _bool_renamed('PLEX_THEME_MUSIC', 'TVMAZE_THEME_MUSIC',
                                True)
    theme_base = _str('TVMAZE_THEME_BASE', 'https://tvthemes.plexapp.com')
    theme_cache_ttl = _int('TVMAZE_THEME_CACHE_TTL', 604800)
    max_cast = _int('TVMAZE_MAX_CAST', 40)
    collections_from_networks = _bool('TVMAZE_COLLECTIONS_FROM_NETWORKS',
                                      False)
    collections_from_genres = _bool('TVMAZE_COLLECTIONS_FROM_GENRES', False)
    # Outside ids in each show's Guid list, which Seerr, Kometa, Tautulli
    # and the like read. TVmaze has IMDb and TheTVDB ids for most shows (no
    # TMDB ids). Both on; each can be turned off on its own.
    guid_imdb = _bool('TVMAZE_GUID_IMDB', True)
    guid_tvdb = _bool('TVMAZE_GUID_TVDB', True)

    # --- fanart.tv ---
    # Optional. With a key, fanart.tv's posters, backgrounds, logos and
    # square art are added to TVmaze's, so Plex can offer them under Edit.
    fanart_api_key = _str('FANART_API_KEY').strip().strip('"\'')
    fanart_client_key = _str('FANART_CLIENT_KEY').strip().strip('"\'')
    fanart_api_base = _str('FANART_API_BASE',
                           'https://webservice.fanart.tv/v3')
    # Plex's own language goes first; '00' is textless art.
    fanart_languages = [p.strip().lower() for p in
                        _str('FANART_LANGUAGES', 'en,00').split(',')
                        if p.strip()]
    fanart_max_per_type = _int('FANART_MAX_PER_TYPE', 20)
    fanart_cache_ttl = _int('FANART_CACHE_TTL', 86400)
    fanart_timeout = _int('FANART_TIMEOUT', 10)

    # --- Plex and TMDB (from TheTVDB-Provider 1.4.0 and its :dev) ---
    # What TVmaze doesn't have, from two sources that do. Each setting is
    # named for its source, which needs its own key: PLEX_ ones need
    # PLEX_TOKEN, TMDB_ ones TMDB_API_KEY. Without the key the setting
    # does nothing, so nothing changes until a key is set.
    #
    # A Plex account token, for Plex's own metadata service (see
    # plexmeta.py): theme songs, ratings and the Fix Match fallback.
    plex_token = _str('PLEX_TOKEN', '').strip().strip('"\'')
    plex_base = _str('PLEX_METADATA_BASE',
                     'https://metadata.provider.plex.tv')
    # TMDB's v3 API Key or v4 API Read Access Token (see tmdbmeta.py):
    # ratings, taglines and the Fix Match fallback. TVmaze has no TMDB
    # ids, so shows are found on TMDB by their TheTVDB or IMDb id.
    tmdb_key = _str('TMDB_API_KEY', '').strip().strip('"\'')
    tmdb_base = _str('TMDB_API_BASE', 'https://api.themoviedb.org/3')
    # Fix Match lists results from these when TVmaze has nothing sure, in
    # this order: "tmdb,plex" (the default), "plex,tmdb", "plex", "tmdb"
    # or "off". Never in an automatic match. A source without its key is
    # skipped.
    fallback_order = _fallback_order(os.environ.get('TVMAZE_FALLBACK'))
    # Ratings: PLEX_RATINGS, the IMDb, Rotten Tomatoes and TMDB ratings
    # Plex's own agents show; TMDB_RATINGS, TMDB's own rating for shows
    # Plex has none for, and for each episode in aired order.
    plex_ratings = _bool('PLEX_RATINGS', True)
    tmdb_ratings = _bool('TMDB_RATINGS', True)
    rating_sources = [name for name, on in (('plex', plex_ratings),
                                            ('tmdb', tmdb_ratings)) if on]
    # A tagline for shows, from TMDB.
    tmdb_taglines = _bool('TMDB_TAGLINES', True)

    # --- service ---
    log_level = _str('TVMAZE_LOG_LEVEL', 'INFO')


config = Config()
