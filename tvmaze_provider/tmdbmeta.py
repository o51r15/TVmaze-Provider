"""TMDB's metadata: for what TVmaze lacks, and the shows it doesn't have.

Ported from TheTVDB-Provider 1.4.0 (its Fix Match fallback) and its :dev
(ratings and taglines), shows only: TVmaze has no movies.

The second "break glass" source next to Plex's own (plexmeta). With
TMDB_API_KEY set and tmdb in TVMAZE_FALLBACK, Fix Match lists TMDB's
results when TVmaze has no sure match for the title (nothing scoring 82
or more), and a show matched to one is served TMDB's metadata through
this provider from then on: its seasons and episodes too. Automatic
matches never use it.

TVmaze has no TMDB ids, so for a TVmaze show (its rating, its tagline)
TMDB's show is found by the TheTVDB or IMDb id TVmaze has (find_show).

TMDB doesn't speak Plex's provider format, so everything here is mapped
by hand from TMDB's API (v3). Keys of our own keep TMDB's items apart from
TVmaze's and Plex's:
    tmdbs-1396           a show (TMDB TV 1396)
    tmdbs-1396-s1        its season 1
    tmdbs-1396-s1-e2     its season 1 episode 2
Shows come in TMDB's aired order only.

The key is TMDB's v3 "API Key" (sent as api_key) or its v4 "API Read
Access Token" (sent as a Bearer header). A v3 key has to go in the URL, so
no error text that could hold a URL is ever logged.
"""
import logging
import re

import requests
from flask import has_request_context, request

from .cache_core import Cache, MISSING, NEGATIVE
from .config import config
from . import cache_store, fanart, mapping

log = logging.getLogger(__name__)

SHOW_PREFIX = 'tmdbs-'
_SHOW_KEY_RE = re.compile(r'^tmdbs-(\d+)(?:-s(\d+)(?:-e(\d+))?)?$')
IMAGE_BASE = 'https://image.tmdb.org/t/p/'
TTL = 6 * 3600
# TMDB answers in well under a second; a lookup for an extra shouldn't
# hold a whole request up (Plex gives up after about 90 seconds).
TIMEOUT = 10

_session = requests.Session()
_cache = Cache(max_entries=config.cache_max_entries,
               store=cache_store.shared(config), namespace='tmdb')
_warned = set()


# ---------------------------------------------------------------- keys

def parse_key(rating_key):
    """('show'|'season'|'episode', id, season, episode), or None when the
    key isn't one of ours from TMDB."""
    found = _SHOW_KEY_RE.match(mapping.text_of(rating_key))
    if not found:
        return None
    show, season, episode = found.groups()
    if episode is not None:
        return 'episode', show, int(season), int(episode)
    if season is not None:
        return 'season', show, int(season), None
    return 'show', show, None, None


def show_key(tmdb_id, season=None, episode=None):
    key = '%s%s' % (SHOW_PREFIX, tmdb_id)
    if season is not None:
        key += '-s%d' % int(season)
        if episode is not None:
            key += '-e%d' % int(episode)
    return key


def own_guid_key(value, identifier):
    """The rating key in one of our guids for a TMDB item, else None."""
    value = mapping.text_of(value).split('?', 1)[0]
    if not identifier or not value.startswith(identifier + '://'):
        return None
    key = value.rstrip('/').rsplit('/', 1)[-1]
    return key if parse_key(key) else None


# -------------------------------------------------------------- client

def searchable():
    return bool(config.tmdb_key) and 'tmdb' in config.fallback_order


def _auth():
    """(params, headers) for the configured key."""
    key = config.tmdb_key
    if key.startswith('eyJ'):           # v4 read access token (a JWT)
        return {}, {'Authorization': 'Bearer %s' % key}
    return {'api_key': key}, {}


def _note_status(status):
    if status in (401, 403) and status not in _warned:
        _warned.add(status)
        log.warning('TMDB refused TMDB_API_KEY (%s): no TMDB ratings, '
                    'taglines or Fix Match results until it is replaced',
                    status)


def get(path, params=None):
    """GET a TMDB path -> JSON dict, or None. Cached, misses too."""
    if not config.tmdb_key:
        return None
    params = {k: v for k, v in (params or {}).items() if v not in (None, '')}
    key = (path, tuple(sorted(params.items())))
    cached = _cache.get(key, TTL)
    if cached is NEGATIVE:
        return None
    if cached is not MISSING:
        return cached
    auth, headers = _auth()
    headers['Accept'] = 'application/json'
    url = '%s/%s' % (config.tmdb_base.rstrip('/'), path.lstrip('/'))
    try:
        resp = _session.get(url, params=dict(params, **auth),
                            headers=headers,
                            timeout=min(config.timeout, TIMEOUT))
    except requests.RequestException as err:
        # Not the error's text: with a v3 key it holds the URL, key and all.
        log.warning('TMDB %s failed: %s', path, type(err).__name__)
        return None
    if resp.status_code == 404:
        _cache.put(key, NEGATIVE)
        return None
    if resp.status_code != 200:
        _note_status(resp.status_code)
        log.info('TMDB %s answered %s', path, resp.status_code)
        return None
    try:
        data = resp.json()
    except ValueError:
        return None
    if isinstance(data, dict):
        _cache.put(key, data)
        return data
    return None


def _plex_value(name):
    if not has_request_context():
        return ''
    return mapping.text_of(request.args.get(name) or
                           request.headers.get(name) or '').strip()


def language():
    """The library's language as TMDB wants it: "en-US", "de", "pt-BR"."""
    return _plex_value('X-Plex-Language') or 'en-US'


def _lang2():
    return language().split('-')[0].lower() or 'en'


def _country2():
    """The library's certification country, upper-case alpha-2. Plex
    sends a two-letter code or a name; anything else counts as US."""
    raw = _plex_value('X-Plex-Country').upper()
    return raw if re.match(r'^[A-Z]{2}$', raw) else 'US'


def find_show(tvdb_id=None, imdb_id=None):
    """TMDB's id for the show with this TheTVDB or IMDb id, or None.

    TMDB's /find answers with every show listing the id; only one counts,
    so a shared or wrong id finds nothing rather than another show."""
    for value, source in ((tvdb_id, 'tvdb_id'), (imdb_id, 'imdb_id')):
        value = mapping.text_of(value).strip()
        if not value or not re.match(r'^(\d+|tt\d+)$', value):
            continue
        data = get('find/%s' % value, {'external_source': source})
        rows = [r for r in (data or {}).get('tv_results') or []
                if isinstance(r, dict) and r.get('id')]
        if len(rows) == 1:
            return str(rows[0]['id'])
    return None


def _image(path, size='original'):
    path = mapping.text_of(path)
    return '%s%s%s' % (IMAGE_BASE, size, path) if path.startswith('/') else None


def _year(date):
    date = mapping.text_of(date)
    return int(date[:4]) if len(date) >= 4 and date[:4].isdigit() else None


def _date(date):
    date = mapping.text_of(date)
    return date[:10] if re.match(r'^\d{4}-\d{2}-\d{2}', date) else None


def _rating(code):
    """Plex writes US ratings bare and every other country's with a
    prefix: TV-MA, gb/15, de/12."""
    country = _country2()
    return code if country == 'US' else '%s/%s' % (country.lower(), code)


# ------------------------------------------------------------- mapping

def _guids(tmdb_id, external):
    out = []
    external = external if isinstance(external, dict) else {}
    imdb = mapping.text_of(external.get('imdb_id'))
    if config.guid_imdb and re.match(r'^tt\d+$', imdb):
        out.append({'id': 'imdb://%s' % imdb})
    if tmdb_id:
        # TMDB's own id, which this item is.
        out.append({'id': 'tmdb://%s' % tmdb_id})
    tvdb = mapping.text_of(external.get('tvdb_id'))
    if config.guid_tvdb and tvdb.isdigit():
        out.append({'id': 'tvdb://%s' % tvdb})
    return out


CREW_JOBS = {'Director': 'Director', 'Screenplay': 'Writer',
             'Writer': 'Writer', 'Teleplay': 'Writer', 'Story': 'Writer',
             'Novel': 'Writer', 'Producer': 'Producer',
             'Executive Producer': 'Producer'}


def _people(cast, crew):
    """Plex Role, Director, Writer and Producer arrays."""
    out = {}
    if config.include_cast:
        roles = []
        for person in cast or []:
            if not isinstance(person, dict) or not person.get('name'):
                continue
            if len(roles) >= config.max_cast:
                break
            # aggregate_credits lists a show's roles under "roles".
            role = person.get('character') or ' / '.join(
                r.get('character') for r in person.get('roles') or []
                if isinstance(r, dict) and r.get('character'))
            entry = {'tag': person['name'], 'order': len(roles) + 1}
            if role:
                entry['role'] = role
            thumb = _image(person.get('profile_path'), 'w300')
            if thumb:
                entry['thumb'] = thumb
            roles.append(entry)
        if roles:
            out['Role'] = roles
    if config.include_crew:
        seen = set()
        for person in crew or []:
            if not isinstance(person, dict) or not person.get('name'):
                continue
            array = CREW_JOBS.get(person.get('job'))
            if not array or (array, person['name']) in seen:
                continue
            seen.add((array, person['name']))
            entry = {'tag': person['name']}
            thumb = _image(person.get('profile_path'), 'w300')
            if thumb:
                entry['thumb'] = thumb
            out.setdefault(array, []).append(entry)
    return out


def _tags(rows, field='name'):
    return [{'tag': r[field]} for r in rows or []
            if isinstance(r, dict) and r.get(field)]


def _art(item, poster=None, backdrop=None):
    poster, backdrop = _image(poster), _image(backdrop)
    if poster:
        item['thumb'] = poster
    if backdrop:
        item['art'] = backdrop


def load_show(tmdb_id):
    return get('tv/%s' % tmdb_id, {
        'language': language(),
        'append_to_response': 'aggregate_credits,credits,images,'
                              'content_ratings,external_ids',
        'include_image_language': '%s,en,null' % _lang2()})


def load_season(tmdb_id, season):
    return get('tv/%s/season/%d' % (tmdb_id, season),
               {'language': language(), 'append_to_response': 'images',
                'include_image_language': '%s,en,null' % _lang2()})


def show_rating(record):
    country = _country2()
    for row in (record.get('content_ratings') or {}).get('results') or []:
        if isinstance(row, dict) and row.get('iso_3166_1') == country and \
                row.get('rating'):
            return _rating(row['rating'])
    return None


def _base(key, kind, identifier, title):
    return {'ratingKey': key, 'key': '/library/metadata/%s' % key,
            'guid': '%s://%s/%s' % (identifier, kind, key), 'type': kind,
            'title': title or ''}


def show_to_item(record, identifier, with_seasons=False):
    tmdb_id = record.get('id')
    key = show_key(tmdb_id)
    item = _base(key, 'show', identifier, record.get('name'))
    if record.get('original_name') and \
            record['original_name'] != item['title']:
        item['originalTitle'] = record['original_name']
    for field, value in (('summary', record.get('overview')),
                         ('tagline', record.get('tagline')),
                         ('originallyAvailableAt',
                          _date(record.get('first_air_date'))),
                         ('year', _year(record.get('first_air_date'))),
                         ('contentRating', show_rating(record))):
        if value:
            item[field] = value
    runtimes = [r for r in record.get('episode_run_time') or []
                if isinstance(r, int) and r > 0]
    if runtimes:
        item['duration'] = runtimes[0] * 60000
    networks = _tags(record.get('networks'))
    if networks:
        item['studio'] = networks[0]['tag']
        item['Network'] = networks[:1]
    if _tags(record.get('genres')):
        item['Genre'] = _tags(record.get('genres'))
    countries = [{'tag': c} for c in record.get('origin_country') or []
                 if isinstance(c, str) and c]
    if countries:
        item['Country'] = countries
    external = record.get('external_ids') or {}
    guids = _guids(tmdb_id, external)
    if guids:
        item['Guid'] = guids
    agg = record.get('aggregate_credits') or {}
    credits = record.get('credits') or {}
    item.update(_people(agg.get('cast') or credits.get('cast'),
                        credits.get('crew')))
    _art(item, record.get('poster_path'), record.get('backdrop_path'))
    from . import enrich        # enrich imports this module
    found = enrich.show_ratings(external.get('tvdb_id'),
                                external.get('imdb_id'), tmdb_id)
    if found:
        item['Rating'] = found
    found = enrich.theme(external.get('tvdb_id'), external.get('imdb_id'))
    if found:
        item['theme'] = found
    seasons = season_rows(record)
    item['childCount'] = len(seasons)
    if with_seasons:
        item['Children'] = {'size': len(seasons), 'Metadata': [
            season_to_item(record, s, identifier) for s in seasons]}
    return item


def season_rows(show):
    return sorted([s for s in show.get('seasons') or []
                   if isinstance(s, dict) and
                   isinstance(s.get('season_number'), int)],
                  key=lambda s: s['season_number'])


def _parent(item, show, identifier):
    pkey = show_key(show.get('id'))
    item.update({'parentRatingKey': pkey,
                 'parentKey': '/library/metadata/%s' % pkey,
                 'parentGuid': '%s://show/%s' % (identifier, pkey),
                 'parentTitle': show.get('name') or '',
                 'parentType': 'show'})
    poster = _image(show.get('poster_path'))
    if poster:
        item['parentThumb'] = poster


def season_to_item(show, season, identifier, episodes=None):
    number = season.get('season_number')
    key = show_key(show.get('id'), number)
    item = _base(key, 'season', identifier,
                 season.get('name') or ('Specials' if number == 0 else
                                        'Season %d' % number))
    item['index'] = number
    _parent(item, show, identifier)
    if season.get('overview'):
        item['summary'] = season['overview']
    if _date(season.get('air_date')):
        item['originallyAvailableAt'] = _date(season['air_date'])
        item['year'] = _year(season['air_date'])
    _art(item, season.get('poster_path') or show.get('poster_path'),
         show.get('backdrop_path'))
    count = season.get('episode_count')
    if episodes is not None:
        count = len(episodes)
        item['Children'] = {'size': count, 'Metadata': episodes}
    if isinstance(count, int):
        item['leafCount'] = count
    return item


def episode_to_item(show, season_no, episode, identifier):
    number = episode.get('episode_number')
    key = show_key(show.get('id'), season_no, number)
    item = _base(key, 'episode', identifier, episode.get('name') or
                 'Episode %s' % number)
    item['index'] = number
    item['parentIndex'] = season_no
    skey = show_key(show.get('id'), season_no)
    gkey = show_key(show.get('id'))
    item.update({
        'parentRatingKey': skey, 'parentKey': '/library/metadata/%s' % skey,
        'parentGuid': '%s://season/%s' % (identifier, skey),
        'parentType': 'season',
        'grandparentRatingKey': gkey,
        'grandparentKey': '/library/metadata/%s' % gkey,
        'grandparentGuid': '%s://show/%s' % (identifier, gkey),
        'grandparentTitle': show.get('name') or '',
        'grandparentType': 'show'})
    for field, value in (('summary', episode.get('overview')),
                         ('originallyAvailableAt',
                          _date(episode.get('air_date'))),
                         ('year', _year(episode.get('air_date')))):
        if value:
            item[field] = value
    if episode.get('runtime'):
        item['duration'] = int(episode['runtime']) * 60000
    still = _image(episode.get('still_path'))
    if still:
        item['thumb'] = still
        item['Image'] = [{'type': 'snapshot', 'url': still,
                          'alt': item['title']}]
    item.update(_people(episode.get('guest_stars'), episode.get('crew')))
    from . import enrich        # enrich imports this module
    if 'tmdb' in config.rating_sources:
        found = enrich.tmdb_rating(episode)
        if found:
            item['Rating'] = [found]
    return item


def season_episodes(show, season_no, identifier):
    """(season item with its episodes, [episode items]) or (None, None)."""
    row = next((s for s in season_rows(show)
                if s['season_number'] == season_no), None)
    data = load_season(show.get('id'), season_no)
    if row is None or data is None:
        return None, None
    eps = [episode_to_item(show, season_no, e, identifier)
           for e in data.get('episodes') or [] if isinstance(e, dict)]
    merged = dict(row, **{k: data[k] for k in ('name', 'overview',
                                               'poster_path', 'air_date')
                          if data.get(k)})
    return season_to_item(show, merged, identifier, eps), eps


# --------------------------------------------------------------- images

def _image_entries(images, alt, kinds):
    out, seen = [], set()
    for field, plex_type in kinds:
        for row in (images or {}).get(field) or []:
            url = _image(row.get('file_path')) if isinstance(row, dict) \
                else None
            if url and url not in seen:
                seen.add(url)
                out.append({'type': plex_type, 'url': url, 'alt': alt})
    return out


def images_for(kind, tmdb_id, season=None, episode=None):
    """Plex Image entries for one of our TMDB items, or None."""
    show = load_show(tmdb_id)
    if not show:
        return None
    tvdb = {'externals': {'thetvdb': (show.get('external_ids') or {})
                          .get('tvdb_id')}}
    if kind == 'show':
        art = _image_entries(show.get('images'), show.get('name'), (
            ('posters', 'coverPoster'), ('backdrops', 'background'),
            ('logos', 'clearLogo')))
        return art + fanart.show_images(tvdb, show.get('name'))
    data = load_season(tmdb_id, season)
    if data is None:
        return None
    if kind == 'season':
        art = _image_entries(data.get('images'), data.get('name'),
                             (('posters', 'coverPoster'),))
        if not art and _image(data.get('poster_path')):
            art = [{'type': 'coverPoster', 'alt': data.get('name'),
                    'url': _image(data['poster_path'])}]
        return art + fanart.season_images(tvdb, season, show.get('name'))
    for row in data.get('episodes') or []:
        if isinstance(row, dict) and row.get('episode_number') == episode:
            still = _image(row.get('still_path'))
            return [{'type': 'snapshot', 'url': still,
                     'alt': row.get('name')}] if still else []
    return None


# ------------------------------------------------------------- serving

def answer(rating_key, tail, identifier, start=0, size=50):
    """(status, items, total) for one of our TMDB keys and a route tail
    ('', '/children', '/grandchildren', '/images', '/extras')."""
    found = parse_key(rating_key)
    if not found:
        return 404, None, 0
    kind, tmdb_id, season, episode = found
    include = _plex_value('includeChildren') in ('1', 'true')
    if tail == '/extras':
        return 200, [], 0
    if tail == '/images':
        art = images_for(kind, tmdb_id, season, episode)
        if art is None:
            return (503 if config.tmdb_key else 404), None, 0
        return 200, art, len(art)
    show = load_show(tmdb_id)
    if not show:
        return 404, None, 0
    if kind == 'show':
        if tail == '/children':
            rows = [season_to_item(show, s, identifier)
                    for s in season_rows(show)]
            return 200, rows[start:start + size], len(rows)
        if tail == '/grandchildren':
            eps = []
            for s in season_rows(show):
                _, more = season_episodes(show, s['season_number'],
                                          identifier)
                eps += more or []
            return 200, eps[start:start + size], len(eps)
        return 200, [show_to_item(show, identifier, with_seasons=include)], 1
    if kind == 'season':
        item, eps = season_episodes(show, season, identifier)
        if item is None:
            return 404, None, 0
        if tail == '/children':
            return 200, eps[start:start + size], len(eps)
        if tail:
            return 200, [], 0
        if not include:
            item.pop('Children', None)
        return 200, [item], 1
    _, eps = season_episodes(show, season, identifier)
    for ep in eps or []:
        if ep.get('index') == episode:
            return (200, [ep], 1) if not tail else (200, [], 0)
    return 404, None, 0


# ------------------------------------------------------------- matching

def search(hints):
    """TMDB search rows for the hints' title (and year)."""
    query = mapping.clean_title(mapping.hint(hints, mapping.TITLE_KEYS))
    if not query:
        return []
    year = mapping.hint_year(hints)
    params = {'query': query, 'language': language(), 'page': 1,
              'first_air_date_year': year}
    rows = (get('search/tv', params) or {}).get('results') or []
    if not rows and year:
        rows = (get('search/tv', dict(params, first_air_date_year=None))
                or {}).get('results') or []
    return [r for r in rows if isinstance(r, dict) and r.get('id')]


def row_to_item(row, identifier):
    item = _base(show_key(row['id']), 'show', identifier, row.get('name'))
    original = row.get('original_name')
    if original and original != item['title']:
        item['originalTitle'] = original
    if _year(row.get('first_air_date')):
        item['year'] = _year(row['first_air_date'])
    if row.get('overview'):
        item['summary'] = row['overview']
    _art(item, row.get('poster_path'), row.get('backdrop_path'))
    item['Guid'] = [{'id': 'tmdb://%s' % row['id']}]
    return item


def match(hints, identifier):
    """TMDB's results for these hints as items, best first (TMDB's order)."""
    if not searchable():
        return []
    return [row_to_item(r, identifier) for r in search(hints)]


def rematch(hints, identifier):
    """A show already matched to TMDB's data, by its guid -> [item], or
    None. The caller checks it fits the item."""
    for value in mapping.guid_values(hints):
        key = own_guid_key(value, identifier)
        found = parse_key(key) if key else None
        if not found or found[0] != 'show':
            continue
        record = load_show(found[1])
        if not record:
            return None
        return [show_to_item(record, identifier)]
    return None


def season_or_episode(hints, identifier):
    """A season or episode match under a show matched through TMDB, or
    None when the parent isn't one of ours from TMDB."""
    show_id = None
    for field in ('parentGuid', 'grandparentGuid'):
        key = own_guid_key(hints.get(field), identifier)
        found = parse_key(key) if key else None
        if found and found[0] in ('show', 'season'):
            show_id = found[1]
            if found[0] == 'season' and hints.get('parentIndex') is None:
                hints = dict(hints, parentIndex=found[2])
            break
    if show_id is None:
        return None
    show = load_show(show_id)
    if not show:
        return []
    mtype = mapping.text_of(hints.get('type'))
    try:
        index = int(hints.get('index'))
    except (TypeError, ValueError):
        return []
    if mtype == '3':
        row = next((s for s in season_rows(show)
                    if s['season_number'] == index), None)
        if row is None:
            return []
        item = season_to_item(show, row, identifier)
        item['score'] = 100
        return [item]
    try:
        season = int(hints.get('parentIndex'))
    except (TypeError, ValueError):
        return []
    _, eps = season_episodes(show, season, identifier)
    for ep in eps or []:
        if ep.get('index') == index:
            return [dict(ep, score=100)]
    return []


def fix_match_items(hints, identifier, after, cap=None):
    """TMDB's results for Fix Match, to list after `after` (TVmaze's
    results and any earlier source's). A title already listed there (by
    IMDb, TheTVDB or TMDB id) is left out, so a title both sources have
    comes from the one listed first. Ranked and scored like TVmaze's own
    (TMDB orders by popularity), then capped (plexmeta.scored)."""
    from . import matching, plexmeta
    seen = plexmeta.known_ids(after)
    found = [i for i in match(hints, identifier)
             if not {g.get('id') for g in i.get('Guid') or []} & seen]
    query = mapping.clean_title(mapping.hint(hints, mapping.TITLE_KEYS))
    raw = mapping.text_of(mapping.hint(hints, mapping.TITLE_KEYS))
    country = matching.strip_known(raw)[2] if raw else None
    year = mapping.hint_year(hints)
    shows = [dict(plexmeta.as_show(i), _item=i) for i in found]
    shows = matching.rank(shows, matching.name_forms(query), year, country,
                          query)
    found = [s['_item'] for s in shows]
    return plexmeta.scored(found, plexmeta.scores_for(found, hints),
                           '[From TMDB] ', cap)
