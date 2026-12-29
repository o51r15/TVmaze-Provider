"""The TV provider.

Every show response carries a `SeasonType` array listing the orders that
show has on TVmaze: aired, plus one entry per TVmaze alternate list (DVD
release, verbatim order, country/streaming/broadcast/language premiere).
Plex puts those in the show's Edit -> Advanced -> Episode ordering menu
and sends the one chosen back as `episodeOrder` on the show request.
Nothing chosen means aired order.

After that first request Plex fetches seasons and episodes by key alone,
with no order attached, so the order is part of the key:

    show-<showId>                          e.g. show-180
    season-<showId>-<order>-<seasonNo>     e.g. season-180-alt1-1
    ep-<episodeId>-<order>                 e.g. ep-13005-alt1

<order> is `aired` or `alt<listId>`. Keys without an order are read as
aired.

Specials have no episode number on TVmaze. When included they are put in
season 0 and numbered in air-date order.
"""
import logging
import re
import time
from datetime import date

from flask import Blueprint, jsonify, request

from .config import config, truthy
from . import enrich, fanart, mapping, matching, plexmeta, tmdbmeta, tvmaze

log = logging.getLogger(__name__)

SHOW, SEASON, EPISODE = 2, 3, 4
AIRED = 'aired'
ORDER_RE = r'(aired|alt\d+)'


# --------------------------------------------------------------- keys / guids

def show_key(show_id):
    return 'show-%s' % mapping.safe_rating_key(show_id)


def season_key(show_id, season_no, order=AIRED):
    return 'season-%s-%s-%s' % (mapping.safe_rating_key(show_id),
                                order or AIRED, season_no)


def episode_key(episode_id, order=AIRED):
    return 'ep-%s-%s' % (mapping.safe_rating_key(episode_id), order or AIRED)


_KEY_PATTERNS = (
    (re.compile(r'^season-(\d+)-%s-(\d+)$' % ORDER_RE), 'season', 1, 3, 2),
    (re.compile(r'^season-(\d+)-(\d+)$'), 'season', 1, 2, None),
    (re.compile(r'^ep-(\d+)-%s$' % ORDER_RE), 'episode', 1, None, 2),
    (re.compile(r'^ep-(\d+)$'), 'episode', 1, None, None),
    (re.compile(r'^show-(\d+)$'), 'show', 1, None, None),
)
NO_KEY = (None, None, None, None)


def parse_key(rating_key):
    """-> (kind, id, season_no|None, order). Unparseable -> NO_KEY."""
    rating_key = mapping.text_of(rating_key)
    for pattern, kind, id_group, season_group, order_group in _KEY_PATTERNS:
        found = pattern.match(rating_key)
        if not found:
            continue
        season_no = int(found.group(season_group)) if season_group else None
        order = found.group(order_group) if order_group else AIRED
        return kind, found.group(id_group), season_no, order
    return NO_KEY


# ------------------------------------------------------------------- ordering

def to_plex_order(slug):
    if slug == AIRED:
        return 'tvmazeAiring'
    return 'tvmazeAlt%s' % slug[3:]


def from_plex_order(value):
    """A Plex episodeOrder value -> 'aired', 'alt<N>', 'dvd' or None.

    Any '...Airing' value (tvdbAiring, tmdbAiring) is aired order: a
    library switched over from another provider keeps that setting, and
    aired means the same thing everywhere. A DVD order from another
    provider maps to this show's DVD release list, if it has one. Anything
    else is not ours.
    """
    low = mapping.text_of(value).strip().lower()
    if not low:
        return None
    if low in (AIRED, 'airing', 'official') or low.endswith('airing'):
        return AIRED
    found = re.match(r'^(?:tvmaze)?alt(\d+)$', low)
    if found:
        return 'alt%s' % found.group(1)
    if low.endswith('dvd'):
        return 'dvd'
    return None


def requested_order(source):
    """The order Plex asked for, under either spelling, or None.

    Plex's docs say `episodeOrdering`; Plex 1.43.5 actually sent
    `episodeOrder`. Both are read.
    """
    if not hasattr(source, 'get'):
        return None
    for name in ('episodeOrder', 'episodeOrdering'):
        value = source.get(name)
        if value not in (None, ''):
            return value
    return None


LIST_KINDS = (
    ('dvd_release', 'dvd', 'DVD Release'),
    ('verbatim_order', 'verbatim', 'Verbatim Order'),
    ('country_premiere', 'country', 'Country Premiere'),
    ('streaming_premiere', 'streaming', 'Streaming Premiere'),
    ('broadcast_premiere', 'broadcast', 'Broadcast Premiere'),
    ('language_premiere', 'language', 'Language Premiere'),
)


def list_label(row):
    """-> (kind, label) for a TVmaze alternate list."""
    kind, label = 'alternate', 'Alternate Order'
    for flag, k, text in LIST_KINDS:
        if row.get(flag):
            kind, label = k, text
            break
    context = None
    for field in ('network', 'webChannel'):
        value = row.get(field)
        if isinstance(value, dict) and value.get('name'):
            context = value['name']
            break
    if not context and row.get('language'):
        context = mapping.text_of(row['language'])
    if context and kind != 'dvd':
        label = '%s (%s)' % (label, context)
    return kind, label


def offered_orders(show_id):
    """-> [(slug, label, kind)], aired first, then TVmaze's lists.

    A failure reading the lists is not a failure of the show: it still
    has aired order.
    """
    out = [(AIRED, 'Aired Order', AIRED)]
    seen = {'Aired Order'}
    for row in tvmaze.alternate_lists(show_id) or []:
        if not isinstance(row, dict) or row.get('id') is None:
            continue
        kind, label = list_label(row)
        if label in seen:
            label = '%s %s' % (label, row['id'])
        seen.add(label)
        out.append(('alt%s' % row['id'], label, kind))
    return out


def _sequence_specials(specials):
    """Number specials 1..n in season 0, by air date then id."""
    def when(ep):
        return (mapping.text_of(ep.get('airstamp') or ep.get('airdate'))
                or '9999', ep.get('id') or 0)
    return [{'id': mapping.text_of(ep.get('id')), 'season': 0,
             'number': n, 'ep': ep}
            for n, ep in enumerate(sorted(specials, key=when), 1)]


def _wanted_special(ep):
    kind = ep.get('type')
    if kind == 'significant_special':
        return config.include_specials
    if kind == 'insignificant_special':
        return config.include_specials and config.insignificant_specials
    return False


def aired_rows(show_id):
    """Aired order as rows {id, season, number, ep}, or None on failure."""
    episodes = tvmaze.episodes(show_id)
    if episodes is None:
        return None
    rows, specials = [], []
    for ep in episodes:
        if not isinstance(ep, dict) or ep.get('id') is None:
            continue
        if ep.get('number') is None or ep.get('type', 'regular') != 'regular':
            if _wanted_special(ep):
                specials.append(ep)
            continue
        rows.append({'id': mapping.text_of(ep['id']),
                     'season': int(ep.get('season') or 1),
                     'number': int(ep['number']), 'ep': ep})
    return rows + _sequence_specials(specials)


def alt_rows(list_id):
    """An alternate list as rows, or None on failure.

    Each entry carries the list's own season and number, and the real
    episode embedded. Where one entry covers several episodes the first
    is used.
    """
    entries = tvmaze.alternate_episodes(list_id)
    if entries is None:
        return None
    rows, specials = [], []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        embedded = (entry.get('_embedded') or {}).get('episodes') or []
        ep = embedded[0] if embedded and isinstance(embedded[0], dict) \
            else None
        if not ep or ep.get('id') is None:
            continue
        if entry.get('number') is None:
            if _wanted_special(ep):
                specials.append(ep)
            continue
        rows.append({'id': mapping.text_of(ep['id']),
                     'season': int(entry.get('season') or 1),
                     'number': int(entry['number']), 'ep': ep})
    return rows + _sequence_specials(specials)


def ordered_rows(show_id, order):
    """Rows of a show in an order. None on failure, [] when empty."""
    if not order or order == AIRED:
        return aired_rows(show_id)
    return alt_rows(order[3:])


def released_episode_ids(show_id, today=None):
    """Ids of regular aired-order episodes already out.

    Specials, and episodes with no air date or one in the future, are
    left out: no other order can be expected to have them yet.
    """
    today = today or date.today().isoformat()
    out = set()
    for row in aired_rows(show_id) or []:
        if row['season'] == 0:
            continue
        aired = mapping.date_of(row['ep'])
        if aired and aired <= today:
            out.add(row['id'])
    return out


def playable_orders(show_id):
    """offered_orders, minus the ones that would lose episodes.

    An alternate list with no episodes is never listed. With
    TVMAZE_FULL_ORDERS_ONLY on, a list is also dropped unless it holds
    every released aired episode.
    """
    out, released = [], None
    for slug, label, kind in offered_orders(show_id):
        if slug == AIRED:
            out.append((slug, label, kind))
            continue
        rows = ordered_rows(show_id, slug)
        if not rows:
            continue
        if config.full_orders_only:
            if released is None:
                released = released_episode_ids(show_id)
            missing = released - {r['id'] for r in rows}
            if missing:
                log.debug('show %s: %s is missing %d released episode(s); '
                          'not listed', show_id, slug, len(missing))
                continue
        out.append((slug, label, kind))
    return out


def season_type_block(show_id):
    """The SeasonType array Plex reads to fill its episode-ordering menu."""
    out = []
    for slug, label, _ in playable_orders(show_id):
        tag = label[:-len(' Order')] if label.endswith(' Order') else label
        out.append({'id': to_plex_order(slug), 'source': 'tvmaze',
                    'tag': tag, 'title': '%s (%s)' % (config.title, label)})
    return out


def seasons_from(rows):
    counts = {}
    for row in rows:
        counts[row['season']] = counts.get(row['season'], 0) + 1
    return counts


def in_season(rows, season_no):
    return sorted((r for r in rows if r['season'] == season_no),
                  key=lambda r: r['number'])


# -------------------------------------------------------------------- mapping

def show_to_item(show, identifier, cast=None, crew=None, image_rows=None,
                 season_types=None):
    show_id = show.get('id')
    rating_key = show_key(show_id)
    title = mapping.text_of(show.get('name'))

    item = {
        'ratingKey': rating_key,
        'key': '/library/metadata/%s' % rating_key,
        'guid': '%s://show/%s' % (identifier, rating_key),
        'type': 'show',
        'title': title,
    }

    summary = mapping.clean_html(show.get('summary'))
    if summary:
        item['summary'] = summary
    premiered = mapping.date_of(show)
    if premiered:
        item['originallyAvailableAt'] = premiered
        item['year'] = int(premiered[:4])
    if show.get('status'):
        item['status'] = mapping.text_of(show['status'])

    runtime = show.get('averageRuntime') or show.get('runtime')
    if isinstance(runtime, int) and runtime > 0:
        item['duration'] = runtime * 60000

    for field in ('network', 'webChannel'):
        value = show.get(field)
        if isinstance(value, dict) and value.get('name'):
            item['studio'] = value['name']
            break

    genres = mapping.tags_from(show.get('genres'))
    if genres:
        item['Genre'] = genres
    item.update(mapping.network_and_country(show))
    item.update(mapping.people_by_job(cast, crew))
    guids = mapping.external_guids(show)
    if guids:
        item['Guid'] = guids
    # What TVmaze lacks, from Plex and TMDB when their keys are set (see
    # enrich.py); without the keys, nothing is asked.
    tvdb_id, imdb_id = enrich.ids_of(show)
    theme = enrich.theme(tvdb_id, imdb_id) or tvmaze.theme_url(tvdb_id)
    if theme:
        item['theme'] = theme
    found = enrich.show_ratings(tvdb_id, imdb_id)
    if found:
        item['Rating'] = found
    tagline = enrich.tagline(show)
    if tagline:
        item['tagline'] = tagline

    images = mapping.images_for(show, image_rows, title) + \
        fanart.show_images(show, title)
    if images:
        item['Image'] = images
        for img in images:
            if img['type'] == 'coverPoster' and 'thumb' not in item:
                item['thumb'] = img['url']
            if img['type'] == 'background' and 'art' not in item:
                item['art'] = img['url']

    collections = []
    if config.collections_from_networks and item.get('studio'):
        collections.append({'tag': item['studio']})
    if config.collections_from_genres:
        collections.extend(genres)
    if collections:
        item['Collection'] = collections

    if season_types:
        item['SeasonType'] = season_types
    return item


def extras_of(show, show_id):
    """What TVmaze says of a show that Plex has no field for.

    Sent only to a client that asks with extras=1, under a key of its own.
    Plex never does. The other names cost one more call; the crew and the
    images are the ones the show was made with. Typography is lettering in
    black on a white JPG, so whoever uses it has to take the white out."""
    out = {}
    url = show.get('officialSite')
    if isinstance(url, str) and url.startswith(('http://', 'https://')):
        out['officialSite'] = url
    if show.get('language'):
        out['language'] = mapping.text_of(show['language'])
    channel = show.get('webChannel')
    if isinstance(channel, dict) and channel.get('name'):
        out['webChannel'] = mapping.text_of(channel['name'])
    schedule = show.get('schedule') or {}
    if isinstance(schedule, dict) and (schedule.get('days') or
                                       schedule.get('time')):
        out['schedule'] = {'days': schedule.get('days') or [],
                           'time': schedule.get('time') or ''}
    names = []
    for row in tvmaze.akas(show_id) or []:
        if not isinstance(row, dict) or not row.get('name'):
            continue
        country = row.get('country')
        names.append({'name': mapping.text_of(row['name']),
                      'country': (country.get('code') or '')
                      if isinstance(country, dict) else ''})
    if names:
        out['akas'] = names
    crew = []
    for row in tvmaze.crew(show_id):
        person = row.get('person') if isinstance(row, dict) else None
        if isinstance(person, dict) and person.get('name') and \
                row.get('type'):
            crew.append({'job': mapping.text_of(row['type']),
                         'name': mapping.text_of(person['name'])})
    if crew:
        out['crew'] = crew
    art = []
    for row in tvmaze.images(show_id):
        if not isinstance(row, dict) or \
                row.get('type') not in ('typography', 'banner'):
            continue
        full = (row.get('resolutions') or {}).get('original') or {}
        if full.get('url'):
            art.append({'type': row['type'], 'url': full['url'],
                        'width': full.get('width'),
                        'height': full.get('height')})
    if art:
        out['images'] = art
    return out


def make_season(show, season_no, identifier, episode_count=None,
                show_id=None, info=None, order=AIRED):
    """A Plex season. `info` is TVmaze's season record (season_rows), for
    the poster, name, summary and premiere date; aired order only."""
    # The id comes from the requested key so the response echoes the
    # ratingKey Plex asked for; Plex discards one it did not request.
    if show_id is None:
        show_id = show.get('id')
    rating_key = season_key(show_id, season_no, order)
    parent_rk = show_key(show_id)
    item = {
        'ratingKey': rating_key,
        'key': '/library/metadata/%s' % rating_key,
        'guid': '%s://season/%s' % (identifier, rating_key),
        'type': 'season',
        'title': 'Specials' if season_no == 0 else 'Season %s' % season_no,
        'index': int(season_no),
        'parentRatingKey': parent_rk,
        'parentKey': '/library/metadata/%s' % parent_rk,
        'parentGuid': '%s://show/%s' % (identifier, parent_rk),
        'parentTitle': mapping.text_of(show.get('name')),
        'parentType': 'show',
    }
    if episode_count is not None:
        item['leafCount'] = episode_count
    # Seasons used to get a bare `thumb` and no Image array, and Plex left
    # every season on its show's poster, listing the season's own only under
    # Edit (TheTVDB-Provider 1.3.1). Shows and episodes, which send an
    # Image array, had theirs applied.
    #
    # Posters only. fanart.tv's season "background" is its seasonthumb, a
    # 500x281 thumbnail; as the first background here Plex would make it
    # the season's backdrop in place of the show's. It's only on /images,
    # where it's offered rather than applied.
    posters = [img for img in season_images(show, season_no, order, info)
               if img['type'] == 'coverPoster']
    if posters:
        item['Image'] = posters
        item['thumb'] = posters[0]['url']
    if isinstance(info, dict):
        # TVmaze names a season only when it has a name of its own
        # ("Book One: Water"); otherwise it stays "Season N".
        name = mapping.text_of(info.get('name')).strip()
        if name and season_no != 0:
            item['title'] = name
        summary = mapping.clean_html(info.get('summary'))
        if summary:
            item['summary'] = summary
        premiered = mapping.text_of(info.get('premiereDate')).strip()
        if re.match(r'^\d{4}-\d{2}-\d{2}$', premiered):
            item['originallyAvailableAt'] = premiered
            item['year'] = int(premiered[:4])
    return item


def season_images(show, season_no, order, info=None):
    """A season's art: TVmaze's poster for it, then fanart.tv's season
    art. Both number seasons the way aired order does, so another order
    gets neither rather than a different season's. /images sends all of
    it; the season itself carries the posters."""
    if (order or AIRED) != AIRED:
        return []
    art = []
    url = mapping.image_url((info or {}).get('image')) \
        if isinstance(info, dict) else None
    if url:
        art.append({'type': 'coverPoster', 'url': url, 'alt': ''})
    art += fanart.season_images(show, season_no,
                                mapping.text_of((show or {}).get('name')))
    return art


def episode_to_item(row, identifier, order, show_id, show_name=''):
    ep = row['ep']
    rating_key = episode_key(row['id'], order)
    parent_rk = season_key(show_id, row['season'], order)
    grandparent_rk = show_key(show_id)
    item = {
        'ratingKey': rating_key,
        'key': '/library/metadata/%s' % rating_key,
        'guid': '%s://episode/%s' % (identifier, rating_key),
        'type': 'episode',
        'title': mapping.text_of(ep.get('name')),
        'index': int(row['number']),
        'parentRatingKey': parent_rk,
        'parentKey': '/library/metadata/%s' % parent_rk,
        'parentGuid': '%s://season/%s' % (identifier, parent_rk),
        'parentIndex': int(row['season']),
        'parentType': 'season',
        'grandparentRatingKey': grandparent_rk,
        'grandparentKey': '/library/metadata/%s' % grandparent_rk,
        'grandparentGuid': '%s://show/%s' % (identifier, grandparent_rk),
        'grandparentType': 'show',
    }
    if show_name:
        item['grandparentTitle'] = show_name
    summary = mapping.clean_html(ep.get('summary'))
    if summary:
        item['summary'] = summary
    aired = mapping.date_of(ep)
    if aired:
        item['originallyAvailableAt'] = aired
        if aired[:4].isdigit():
            item['year'] = int(aired[:4])
    runtime = ep.get('runtime')
    if isinstance(runtime, int) and runtime > 0:
        item['duration'] = runtime * 60000
    still = mapping.image_url(ep.get('image'))
    if still:
        item['thumb'] = still
        item['Image'] = [{'type': 'snapshot', 'url': still,
                          'alt': item['title']}]
    # Guest stars, directors and writers, when the episode record carries
    # them: always on a single-episode request, and in lists with
    # TVMAZE_EPISODE_PEOPLE on.
    guests = ep.get('_embedded') or {}
    # The show's main cast first, as Plex's own TV agent lists it on every
    # episode (TVMAZE_EPISODE_MAIN_CAST; from TheTVDB-Provider). TVmaze's
    # show cast is the regulars; guests are the episode's own. One person
    # in both is listed once, with both characters. Guest stars are what
    # is particular to the episode, so under TVMAZE_MAX_CAST the regulars
    # get only the room the guests leave (a soap has more regulars than
    # the cap).
    visiting = [r for r in guests.get('guestcast') or []
                if isinstance(r, dict)]
    regulars = main_cast(show_id)[:max(0, config.max_cast - len(visiting))]
    if regulars or visiting or guests.get('guestcrew'):
        item.update(mapping.people_by_job(regulars + visiting,
                                          guests.get('guestcrew')))
    # TMDB's rating (TMDB_RATINGS), aired order only: TMDB has no other.
    if (order or AIRED) == AIRED and config.tmdb_key and \
            'tmdb' in config.rating_sources:
        found = enrich.episode_rating(tvmaze.show(show_id), row['season'],
                                      row['number'], aired)
        if found:
            item['Rating'] = found
    return item


def main_cast(show_id):
    """The show's cast rows, for listing on each episode, or []. Cached
    with the show, so a season of episodes costs one call at most."""
    if not (config.episode_main_cast and config.include_cast and show_id):
        return []
    return [r for r in tvmaze.cast(show_id) or [] if isinstance(r, dict)]


def with_people(rows):
    """rows with each episode's guest cast and crew, when
    TVMAZE_EPISODE_PEOPLE is on.

    TVmaze's episode lists carry no people; each episode's own record does.
    Plex refreshes a show from these lists without fetching each episode,
    so this is the only way guest stars, directors and writers reach it on
    a show refresh. One paced call per episode in the page, cached a day
    and shared with single-episode requests. A failed call leaves that
    episode without people, never fails the list. Returns copies; the
    cached rows are shared.

    On by default since 1.3.0, as in TheTVDB-Provider, but with a time
    limit TheTVDB doesn't need: TVmaze allows about two calls a second, so
    a cold 250-episode season would take two minutes, past the ~90 s Plex
    waits for an answer. Episodes already cached always get their people;
    uncached ones are fetched for up to TVMAZE_EPISODE_PEOPLE_BUDGET
    seconds per request, and the rest go out without people this time and
    fill in on later refreshes as the cache warms.

    A client that has no use for them says episodePeople=0 and doesn't
    wait. Plex never sends it. A mirror reading a 12,000-episode soap
    spent 30 seconds a page here on people it then threw away.
    """
    if not config.episode_people or \
            request.args.get('episodePeople', '').lower() in ('0', 'false'):
        return rows
    deadline = time.monotonic() + max(0, config.episode_people_budget)
    out, skipped = [], 0
    for row in rows:
        ep = row.get('ep') or {}
        if row.get('id') is not None and '_embedded' not in ep:
            full = tvmaze.episode_cached(row['id'])
            if full is None:
                if time.monotonic() < deadline:
                    full = tvmaze.episode(row['id'])
                else:
                    skipped += 1
            embedded = (full or {}).get('_embedded') or {}
            if embedded:
                row = dict(row, ep=dict(ep, _embedded={
                    'guestcast': embedded.get('guestcast') or [],
                    'guestcrew': embedded.get('guestcrew') or []}))
        out.append(row)
    if skipped:
        log.info('episode people: %d of %d episodes left for a later '
                 'refresh (over the %d s limit)', skipped, len(rows),
                 config.episode_people_budget)
    return out


def show_id_of_episode(ep):
    embedded = (ep.get('_embedded') or {}).get('show') or {}
    if embedded.get('id'):
        return mapping.text_of(embedded['id'])
    href = mapping.text_of(((ep.get('_links') or {}).get('show') or {})
                           .get('href'))
    found = re.search(r'/shows/(\d+)', href)
    return found.group(1) if found else None


# ------------------------------------------------------------------- plumbing

def container(items, identifier, offset=0, total=None):
    items = items if isinstance(items, list) else [items]
    return jsonify({'MediaContainer': {
        'identifier': identifier,
        'size': len(items),
        'totalSize': len(items) if total is None else total,
        'offset': offset,
        'Metadata': items,
    }})


def paging():
    """Plex sends X-Plex-Container-Start/Size as QUERY PARAMETERS on GETs,
    not only as headers."""
    def _int(name, default):
        raw = request.args.get(name)
        if raw is None:
            raw = request.headers.get(name)
        try:
            return int(raw)
        except (TypeError, ValueError):
            return default

    start = max(0, _int('X-Plex-Container-Start', 0))
    size = _int('X-Plex-Container-Size', config.max_results)
    # Size=0 is Plex reading totalSize cheaply; don't clamp it to 1.
    return start, max(0, min(size, config.max_page_size))


def children_block(items):
    """Plex wants Children as a container object, never a bare array."""
    return {'size': len(items), 'Metadata': items}


def wants_children():
    return truthy(request.args.get('includeChildren'))


def season_rows(show_id, order):
    """season number -> TVmaze's season record. TVmaze's seasons belong to
    aired order, so an alternate order gets none rather than another
    season's poster, name or summary."""
    if order != AIRED:
        return {}
    out = {}
    for row in tvmaze.seasons(show_id) or []:
        if not isinstance(row, dict) or row.get('number') is None:
            continue
        try:
            out[int(row['number'])] = row
        except (TypeError, ValueError):
            continue
    return out


# --------------------------------------------------------------- the provider

# Where a season match carries the title of its show.
SHOW_TITLE_KEYS = ('parentTitle', 'grandparentTitle', 'showTitle')
SEASON_FOLDER_RE = re.compile(r'^(season\s*\d+|specials|s\d{1,2})$', re.I)


def show_folder(path):
    """The show's folder out of a file path, or ''.

    'TV\\Firefly (2002)\\Season 1\\x.mkv' -> 'Firefly (2002)': the folder
    above a season folder, else the file's own folder.
    """
    parts = [p for p in re.split(r'[\\/]', mapping.text_of(path)) if p]
    for i in range(len(parts) - 1, 0, -1):
        if SEASON_FOLDER_RE.match(parts[i].strip()):
            return parts[i - 1]
    return parts[-2] if len(parts) >= 2 else ''


def search_title(query):
    """TVmaze's search, retried once without punctuation when it finds
    nothing. TVmaze answers nothing at all for "Harry Potter - Wizards of
    Baking", the way a folder writes "Harry Potter: Wizards of Baking"
    (Windows allows no colon in a name), and finds it without the dash.
    -> results, or None when TVmaze didn't answer."""
    results = tvmaze.search(query)
    if results == []:
        plain = re.sub(r'\s{2,}', ' ',
                       re.sub(r"[^\w\s']+", ' ', query)).strip()
        if plain and plain != query:
            results = tvmaze.search(plain)
    return results


def _title_parts(query):
    """The pieces of a long title, most specific first: "Star Wars: The
    Clone Wars" -> The Clone Wars, then Star Wars (an "Episode ..." or
    "Part ..." piece on its own is skipped).

    The spaces are closed up first, so the split needs no r'\\s*' or
    r'\\s+' around its marks: those, over a long run of spaces, rescan
    the run from every position (quadratic time; CodeQL
    py/polynomial-redos)."""
    text = ' '.join(mapping.text_of(query).split())
    pieces = [p.strip() for p in re.split(r': | [-\u2013\u2014] ', text)
              if p.strip()]
    if len(pieces) < 2:
        return []
    return [p for p in reversed(pieces)
            if len(p) >= 3 and not re.match(r'^(episode|part|vol(ume)?)\b',
                                            p, re.I)]


def search_named(query):
    """-> (results, ids of rows found by searching a piece of the title,
    which count as named), or (None, set()) when TVmaze didn't answer.

    Ported from TheTVDB-Provider: a search can miss a show it has under a
    slightly different form of the name. With nothing named like the
    query, the title is searched again without its leading article, with
    "&" as "and" and as a space, then without its last one, two, three
    words (keeping only shows named like the whole query). A long title
    that finds nothing at all is tried in pieces (the part after a colon
    or dash first), keeping only shows whose name holds every piece.
    """
    results = search_title(query)
    if results is None:
        return None, set()
    wanted = matching.name_forms(query)

    def named(rows):
        return [r for r in rows or []
                if isinstance(r, dict) and matching.has_name(r, wanted)]

    if not named(results):
        variants = []
        bare = matching.LEADING_ARTICLE_RE.sub('', query)
        if bare != query and len(bare) >= 3:
            variants.append(bare)
        if '&' in query:
            variants += [mapping.ampersand_as(query, 'and'),
                         mapping.ampersand_as(query)]
        words = query.split()
        variants += [' '.join(words[:-cut]) for cut in (1, 2, 3)
                     if len(words) - cut >= 2]
        for text in variants:
            found = named(tvmaze.search(text))
            if found:
                results = found + results
                break
    trusted = set()
    if not results:
        pieces = _title_parts(query)
        every = [matching.comparable(p) for p in pieces]
        for piece in pieces:
            # A show counts only if its name holds every piece.
            found = [r for r in tvmaze.search(piece) or []
                     if isinstance(r, dict) and
                     all(w and w in matching.comparable(r.get('name'))
                         for w in every)]
            if found:
                results = found
                trusted = {matching.show_id(r) for r in found}
                break
    seen, unique = set(), []
    for row in results:
        key = matching.show_id(row)
        if key and key not in seen:
            seen.add(key)
            unique.append(row)
    return unique, trusted


def for_request(items, hints):
    """The match results to answer with.

    Fix Match (manual) gets every result, best first. An automatic match
    gets only sure ones (matching.SCORE_FLOOR and up), capped at
    TVMAZE_MAX_RESULTS, and nothing at all when none is sure. Plex applies
    the top result of an automatic match whatever its score, so a show
    TVmaze doesn't have used to be matched to whatever came first. An item
    left unmatched can be fixed; a wrong match looks right.
    """
    if truthy(hints.get('manual')):
        return items
    return [i for i in items
            if i.get('score', 0) >= matching.SCORE_FLOOR][:config.max_results]


def make_tv_provider(name, identifier, title):
    bp = Blueprint(name, __name__)

    @bp.before_request
    def log_request():
        log.debug('[%s] %s %s args=%s body=%s', name, request.method,
                  request.path, request.args.to_dict(),
                  request.get_json(silent=True) if request.method == 'POST'
                  else None)

    def choose(show_id, source=None, key_order=None):
        """-> the order to serve, or None when Plex asked for an order
        this show does not have (Plex's docs: return no seasons then)."""
        if key_order:
            return key_order
        asked = requested_order(source) or requested_order(request.args)
        if asked is None:
            return AIRED
        slug = from_plex_order(asked)
        if slug == AIRED:
            return AIRED
        offered = playable_orders(show_id)
        if slug == 'dvd':
            for o, _, kind in offered:
                if kind == 'dvd':
                    return o
        elif slug in [o for o, _, _ in offered]:
            return slug
        log.info('[%s] show %s: order %r not offered; serving no seasons',
                 name, show_id, asked)
        return None

    def box(items, offset=0, total=None):
        return container(items, identifier, offset, total)

    def not_found():
        # Never an empty 200: Plex takes an empty container as final.
        return jsonify({'error': 'not found'}), 404

    def unavailable():
        resp = jsonify({'error': 'upstream unavailable',
                        'detail': 'TVmaze did not answer; try again'})
        busy = tvmaze.busy_for()
        if busy:
            resp.headers['Retry-After'] = str(busy)
        return resp, 503

    def bad_key():
        return jsonify({'error': 'unrecognised rating key'}), 404

    def load_show(show_id, with_orders=True):
        show = tvmaze.show(show_id)
        if not show:
            return None
        cast = tvmaze.cast(show_id) if config.include_cast else []
        crew = tvmaze.crew(show_id) if config.include_crew else []
        types = season_type_block(show_id) if with_orders else None
        return show_to_item(show, identifier, cast, crew,
                            tvmaze.images(show_id), types), show

    @bp.route('', methods=['GET'])
    @bp.route('/', methods=['GET'])
    def manifest():
        schemes = [{'scheme': identifier}]
        return jsonify({'MediaProvider': {
            'identifier': identifier,
            'title': title,
            'version': config.version,
            'Types': [
                {'type': SHOW, 'Scheme': schemes},
                {'type': SEASON, 'Scheme': schemes},
                {'type': EPISODE, 'Scheme': schemes},
            ],
            'Feature': [
                {'type': 'metadata', 'key': '/library/metadata'},
                {'type': 'match', 'key': '/library/metadata/matches'},
            ],
        }})

    # ------------------------------------------------------------- matching

    def show_candidates(hints):
        """TVmaze show ids from guids and id hints, best first, as
        (id, from_guid). from_guid marks an id Plex sent with the item,
        which has to fit the item before a show match uses it (see
        matching.fits); an id written into the folder or file name was
        put there on purpose.

        Our own guid is always honoured; TVMAZE_MATCH_BY_ID_HINT governs
        the rest.
        """
        own = mapping.own_guid_id(hints, identifier)
        if own:
            yield own, True
        if not config.match_by_id_hint:
            return
        written = set()
        for keys in (mapping.TITLE_KEYS, mapping.FILE_KEYS):
            written |= {pair for pair in mapping.external_ids(
                {'title': mapping.hint(hints, keys)})}
        for kind, value in mapping.external_ids(hints, identifier):
            from_guid = (kind, value) not in written
            if kind == 'tvmaze':
                yield value, from_guid
                continue
            found = tvmaze.lookup(**{kind: value})
            if found and found.get('id'):
                yield mapping.text_of(found['id']), from_guid

    def show_from_hints(hints):
        """The first show id from show_candidates, as a season match uses
        it (its parent show's ids), else None."""
        for found, _ in show_candidates(hints):
            return found
        return None

    def match_show(hints):
        """-> (items, None) or (None, an error response)."""
        tried = set()
        for show_id, from_guid in show_candidates(hints):
            if show_id in tried:
                continue
            tried.add(show_id)
            loaded = load_show(show_id)
            if not loaded:
                if tvmaze.show_missing(show_id):
                    continue
                # TVmaze not answering is a 503 Plex retries, not an
                # empty answer it keeps.
                return None, unavailable()
            item, show = loaded
            if from_guid and not matching.fits(show, hints):
                log.info('[%s] show %s from the item\'s ids doesn\'t fit '
                         '%r; not using it', name, show_id,
                         mapping.hint(hints, mapping.TITLE_KEYS))
                continue
            item['score'] = 100
            return [item], None

        query = mapping.clean_title(mapping.hint(hints, mapping.TITLE_KEYS))
        if not query and config.match_by_filename:
            query = mapping.clean_title(mapping.hint(hints, mapping.FILE_KEYS))
        if not query:
            return [], None

        results, trusted = search_named(query)
        if results is None:
            # A failed search is not 'no such show'.
            return None, unavailable()
        # TVmaze search takes no year or country, and ranks by text alone,
        # so a longer name or a same-named show can come first, and Plex's
        # automatic match takes the top result. See matching.rank and
        # matching.match_scores.
        raw = mapping.text_of(mapping.hint(hints, mapping.TITLE_KEYS))
        country = matching.strip_known(raw)[2] if raw else None
        year = mapping.hint_year(hints)
        wanted = matching.name_forms(query)
        results = matching.rank(results, wanted, year, country, query)
        scores = matching.match_scores(results, wanted, year, country,
                                       trusted)

        items = []
        for idx, show in enumerate(results):
            rk = show_key(show['id'])
            item = {
                'ratingKey': rk,
                'key': '/library/metadata/%s' % rk,
                'guid': '%s://show/%s' % (identifier, rk),
                'type': 'show',
                'title': mapping.text_of(show.get('name')),
                'score': scores[idx],
            }
            guids = mapping.external_guids(show)
            if guids:
                item['Guid'] = guids
            show_year = mapping.year_of(show)
            if show_year:
                item['year'] = show_year
            summary = mapping.clean_html(show.get('summary'))
            if summary:
                item['summary'] = summary
            thumb = mapping.image_url(show.get('image'), 'medium')
            if thumb:
                item['thumb'] = thumb
            items.append(item)
        return for_request(items, hints), None

    def show_from_title(hints):
        """-> (show id or None, search failed).

        A season carries no id this provider can read when its show was
        matched by another agent (Plex's own agent leaves plex:// ids), or
        when Plex sends only titles. Answering that with no match leaves
        the whole season unmatched for good: every episode an "Episode N"
        placeholder that no refresh repairs (TheTVDB-Provider #16). So the
        show's title, or failing that its folder in the filename, is
        searched the way a show match is.

        Only a show with that name counts. The show's year (parentYear,
        or one in brackets in the title or folder) and a country tag
        ("(US)") pick between shows with the same name; see
        matching.pick. With no such show, or a tie neither settles, this
        is no match. A wrong guess is worse than none: an unmatched season
        can be repaired, but a season filed under another show (a remake,
        a reboot) puts that show's episodes on the files. Up to 1.2.0 the
        first search result was taken when no name matched, and the year
        Plex sends with the season was never read.
        """
        raw = mapping.text_of(mapping.hint(hints, SHOW_TITLE_KEYS))
        folder = show_folder(mapping.hint(hints, mapping.FILE_KEYS)) \
            if config.match_by_filename else ''
        if not raw:
            raw = folder
        query = mapping.clean_title(raw)
        wanted = matching.name_forms(query) | matching.name_forms(raw)
        if not query or not wanted:
            return None, False
        # The show's year: parentYear, which Plex sends with a season
        # match, else a bracketed one in the title or folder. Not `year`:
        # on a season that can be the season's own.
        year = mapping.hint_year({'year': mapping.hint(
            hints, ('parentYear', 'grandparentYear'))})
        country = None
        for text in (raw, folder):
            _, tag_year, tag_country = matching.strip_known(text)
            year = year or tag_year
            country = country or tag_country
        results, _ = search_named(query)
        if results is None:
            return None, True

        def akas_of(show_id):
            return tvmaze.akas(show_id) or []
        best = matching.pick(results, wanted, year, country, akas_of)
        if best:
            log.info('[%s] season match: show %s found by searching %r (%s)',
                     name, best, query,
                     ', '.join(x for x in (year, country) if x) or
                     'no year')
        else:
            log.info('[%s] season match: no single show named %r%s among '
                     '%d results; leaving the season unmatched rather than '
                     'guess', name, query,
                     ' (%s)' % ', '.join(x for x in (year, country) if x)
                     if (year or country) else '', len(results))
        return best, False

    def match_season(hints):
        show_id = show_from_hints(hints)
        if not show_id:
            parent = mapping.hint(hints, ('parentGuid', 'grandparentGuid'))
            show_id = show_from_hints({'guid': parent})
        if not show_id:
            show_id, failed = show_from_title(hints)
            if failed:
                # A failed search is not 'no such show'.
                return unavailable()
        if not show_id:
            return box([])
        try:
            season_no = int(mapping.hint(hints, ('index', 'season',
                                                 'seasonNumber')) or 0)
        except (TypeError, ValueError):
            # Not a number: no season, rather than the specials.
            return box([])

        show = tvmaze.show(show_id)
        if not show:
            # An empty answer leaves the season as placeholders for good,
            # so only when TVmaze said there's no such show.
            return box([]) if tvmaze.show_missing(show_id) \
                else unavailable()
        order = choose(show_id, hints)
        if order is None:
            return box([])
        rows = ordered_rows(show_id, order)
        if rows is None:
            return unavailable()
        mine = in_season(rows, season_no)
        item = make_season(show, season_no, identifier, len(mine), show_id,
                           season_rows(show_id, order).get(season_no),
                           order)
        item['score'] = 100
        # Plex sends includeChildren=1 on the season match and binds files
        # to the children; a season without them binds nothing.
        if truthy(hints.get('includeChildren')) or wants_children():
            name_ = mapping.text_of(show.get('name'))
            item['Children'] = children_block(
                [episode_to_item(r, identifier, order, show_id, name_)
                 for r in with_people(mine)])
        return box([item])

    def match_episode(hints):
        # Plex does not currently send a type 4 match; implemented so the
        # route is not a silent hole.
        for value in mapping._guid_values(hints):
            if value.startswith(identifier + '://'):
                kind, ident, _, order = parse_key(value.rsplit('/', 1)[-1])
                if kind == 'episode':
                    ep = tvmaze.episode(ident)
                    show_id = show_id_of_episode(ep) if ep else None
                    for row in (ordered_rows(show_id, order) or []
                                if show_id else []):
                        if row['id'] == ident:
                            item = episode_to_item(row, identifier, order,
                                                   show_id)
                            item['score'] = 100
                            return box([item])
        return box([])

    # ------------------------------------------- shows from Plex and TMDB
    # Fix Match can list Plex's and TMDB's results for a show TVmaze
    # doesn't have (TVMAZE_FALLBACK; from TheTVDB-Provider 1.4.0). A show
    # matched to one is served from it under keys of its own (plex-...,
    # tmdbs-...), seasons and episodes too.

    def fits_item(item, hints):
        names = [mapping.text_of(item.get('originalTitle'))] \
            if item.get('originalTitle') else []
        return matching.fits(plexmeta.as_show(item), hints, names)

    def plex_rematch(hints):
        """A show already matched to Plex's data, matched again by its
        guid, or None. Only if Plex's show fits the item: ids left on an
        item are what brought a wrong match back before."""
        for value in mapping.guid_values(hints):
            key = plexmeta.own_guid_key(value, identifier)
            if not key:
                continue
            status, data = plexmeta.get('/library/metadata/%s' % key)
            found = ((data or {}).get('MediaContainer') or {}).get(
                'Metadata') or []
            if status != 200 or not found:
                return None
            item = plexmeta.rewrite(found[0], identifier)
            if not fits_item(item, hints):
                return None
            item['score'] = 100
            return [item]
        return None

    def tmdb_rematch(hints):
        found = tmdbmeta.rematch(hints, identifier)
        if not found or not fits_item(found[0], hints):
            return None
        found[0]['score'] = 100
        return found

    def plex_proxy(key, tail=''):
        """One of our plex- items, answered from Plex's metadata."""
        args = {k: v for k, v in request.args.items()
                if k.lower() != 'x-plex-token'}
        status, data = plexmeta.get('/library/metadata/%s%s' % (key, tail),
                                    args)
        if status == 401 and tail in ('/images', '/extras'):
            # Plex's service wants a token for these; without one, nothing
            # to add rather than an error Plex retries.
            return box([], total=0)
        if status == 404:
            return not_found()
        if status != 200 or not isinstance(data, dict):
            return jsonify({'error': 'Plex metadata unavailable'}), 503
        return jsonify(plexmeta.rewrite(data, identifier))

    def tmdb_serve(rating_key, tail=''):
        """One of our TMDB items, answered from TMDB."""
        start, size = paging()
        status, items, total = tmdbmeta.answer(rating_key, tail, identifier,
                                               start, size)
        if status == 404:
            return not_found()
        if status != 200:
            return jsonify({'error': 'TMDB unavailable'}), 503
        if tail == '/images':
            return jsonify({'MediaContainer': {
                'offset': 0, 'totalSize': len(items), 'identifier': identifier,
                'size': len(items), 'Image': items}})
        offset = start if tail in ('/children', '/grandchildren') else 0
        return box(items, offset=offset, total=total)

    def foreign(rating_key, tail=''):
        """The answer for a key of a show from Plex or TMDB, else None."""
        key = plexmeta.plex_key(rating_key)
        if key:
            return plex_proxy(key, tail)
        if tmdbmeta.parse_key(rating_key):
            return tmdb_serve(rating_key, tail)
        return None

    # Fix Match sources by name, tried in TVMAZE_FALLBACK's order.
    sources = {'plex': plexmeta, 'tmdb': tmdbmeta}

    def fallback_items(hints, items):
        """The fallback sources' results, in order: the first source's
        named results cap at 81, the next one's at 80, and a title one
        source already offered isn't offered again by the next."""
        extra, rank = [], 0
        for source_name in config.fallback_order:
            source = sources[source_name]
            if not source.searchable():
                continue
            extra += source.fix_match_items(
                hints, identifier, items + extra,
                cap=matching.SCORE_FLOOR - 1 - rank)
            rank += 1
        return extra

    @bp.route('/library/metadata/matches', methods=['POST'])
    def matches():
        hints = request.get_json(silent=True) or {}
        if not isinstance(hints, dict):
            # A JSON list or a bare value: nothing Plex sends.
            return jsonify({'error': 'match hints must be a JSON object'}), \
                400
        if not hints:
            hints = request.form.to_dict() or request.args.to_dict()
        # No title or path is longer; anything can post here, and every
        # hint goes through string work that grows with its length.
        hints = mapping.bounded(hints)
        log.debug('[%s] match hints: %s', name, hints)
        try:
            mtype = int(hints.get('type') or 0)
        except (TypeError, ValueError):
            mtype = 0
        # Seasons and episodes of a show matched through Plex or TMDB come
        # from there, and a show matched to one is matched to it again.
        if mtype in (SEASON, EPISODE):
            for source in (plexmeta, tmdbmeta):
                found = source.season_or_episode(hints, identifier)
                if found is not None:
                    return box(found)
        if mtype == SHOW:
            again = plex_rematch(hints)
            if again is None:
                again = tmdb_rematch(hints)
            if again is not None:
                return box(again)
        if mtype == SHOW:
            items, error = match_show(hints)
            if error is not None:
                return error
            # Fix Match only, and only when TVmaze has no sure match: a show
            # TVmaze has is never offered from Plex or TMDB, so a library
            # using this agent gets TVmaze's data wherever there is any.
            if truthy(hints.get('manual')) and not any(
                    i.get('score', 0) >= matching.SCORE_FLOOR
                    for i in items):
                items = items + fallback_items(hints, items)
                items.sort(key=lambda i: -i.get('score', 0))
            # Paged after the automatic-match cap, with the true size: cut
            # to the page first, every page after the first came back empty.
            start, size = paging()
            return box(items[start:start + size], offset=start,
                       total=len(items))
        if mtype == SEASON:
            return match_season(hints)
        if mtype == EPISODE:
            return match_episode(hints)
        return box([])

    # ------------------------------------------------------------- metadata

    def season_items(show, show_id, rows, order):
        counts = seasons_from(rows)
        infos = season_rows(show_id, order)
        return [make_season(show, no, identifier, counts[no], show_id,
                            infos.get(no), order)
                for no in sorted(counts)]

    @bp.route('/library/metadata/<rating_key>', methods=['GET'])
    def metadata(rating_key):
        other = foreign(rating_key, '')
        if other is not None:
            return other
        kind, ident, season_no, korder = parse_key(rating_key)
        if kind is None:
            return bad_key()

        if kind == 'show':
            loaded = load_show(ident)
            if not loaded:
                return not_found()
            item, show = loaded
            if truthy(request.args.get('extras')):
                item['TVmaze'] = extras_of(show, ident)
            if wants_children():
                order = choose(ident)
                if order is None:
                    item['Children'] = children_block([])
                    return box([item])
                rows = ordered_rows(ident, order)
                if rows is None:
                    return unavailable()
                item['Children'] = children_block(
                    season_items(show, ident, rows, order))
            return box([item])

        if kind == 'season':
            show = tvmaze.show(ident)
            if not show:
                return not_found()
            rows = ordered_rows(ident, korder)
            if rows is None:
                return unavailable()
            mine = in_season(rows, season_no)
            if not mine:
                return not_found()
            item = make_season(show, season_no, identifier, len(mine), ident,
                               season_rows(ident, korder).get(season_no),
                               korder)
            if wants_children():
                name_ = mapping.text_of(show.get('name'))
                item['Children'] = children_block(
                    [episode_to_item(r, identifier, korder, ident, name_)
                     for r in with_people(mine)])
            return box([item])

        # episode
        ep = tvmaze.episode(ident)
        if not ep:
            return not_found()
        show_id = show_id_of_episode(ep)
        if not show_id:
            return not_found()
        rows = ordered_rows(show_id, korder)
        if rows is None:
            return unavailable()
        name_ = mapping.text_of(((ep.get('_embedded') or {}).get('show')
                                 or {}).get('name'))
        for row in rows:
            if row['id'] == ident:
                # Use the fuller single-episode record, keep the order's
                # season and number. Of its embeds, keep the guests; the
                # show isn't needed past this point.
                embedded = ep.get('_embedded') or {}
                full = {k: v for k, v in ep.items() if k != '_embedded'}
                full['_embedded'] = {
                    'guestcast': embedded.get('guestcast') or [],
                    'guestcrew': embedded.get('guestcrew') or []}
                row = dict(row, ep=dict(row['ep'], **full))
                return box([episode_to_item(row, identifier, korder,
                                            show_id, name_)])
        return not_found()

    @bp.route('/library/metadata/<rating_key>/children', methods=['GET'])
    def children(rating_key):
        other = foreign(rating_key, '/children')
        if other is not None:
            return other
        kind, ident, season_no, korder = parse_key(rating_key)
        start, size = paging()
        if kind is None:
            return bad_key()

        if kind == 'show':
            show = tvmaze.show(ident)
            if not show:
                return not_found()
            order = choose(ident)
            if order is None:
                return box([], total=0)
            rows = ordered_rows(ident, order)
            if rows is None:
                return unavailable()
            seasons = season_items(show, ident, rows, order)
            return box(seasons[start:start + size], offset=start,
                       total=len(seasons))

        if kind == 'season':
            show = tvmaze.show(ident)
            if not show:
                return not_found()
            rows = ordered_rows(ident, korder)
            if rows is None:
                return unavailable()
            mine = in_season(rows, season_no)
            if not mine:
                return not_found()
            name_ = mapping.text_of(show.get('name'))
            page = [episode_to_item(r, identifier, korder, ident, name_)
                    for r in with_people(mine[start:start + size])]
            return box(page, offset=start, total=len(mine))

        return box([], total=0)

    @bp.route('/library/metadata/<rating_key>/grandchildren', methods=['GET'])
    def grandchildren(rating_key):
        other = foreign(rating_key, '/grandchildren')
        if other is not None:
            return other
        kind, ident, _, _ = parse_key(rating_key)
        start, size = paging()
        if kind is None:
            return bad_key()
        if kind != 'show':
            return box([], total=0)
        show = tvmaze.show(ident)
        if not show:
            return not_found()
        order = choose(ident)
        if order is None:
            return box([], total=0)
        rows = ordered_rows(ident, order)
        if rows is None:
            return unavailable()
        rows = sorted(rows, key=lambda r: (r['season'] == 0, r['season'],
                                           r['number']))
        name_ = mapping.text_of(show.get('name'))
        page = [episode_to_item(r, identifier, order, ident, name_)
                for r in with_people(rows[start:start + size])]
        return box(page, offset=start, total=len(rows))

    @bp.route('/library/metadata/<rating_key>/extras', methods=['GET'])
    def extras(rating_key):
        other = foreign(rating_key, '/extras')
        if other is not None:
            return other
        # Plex asks every show for extras; an empty container beats a 404.
        return box([], total=0)

    @bp.route('/library/metadata/<rating_key>/images', methods=['GET'])
    def images(rating_key):
        """Artwork. Plex asks for this on every show and retries a 404
        eight times, so it always answers a container."""
        other = foreign(rating_key, '/images')
        if other is not None:
            return other
        kind, ident, season_no, korder = parse_key(rating_key)
        if kind is None:
            return bad_key()
        art = []
        # TVmaze not answering is not "no artwork": an empty answer could
        # be taken as final, a 503 is tried again (TheTVDB-Provider does
        # the same). A show or episode TVmaze says is gone still gets an
        # empty list, since Plex retries a 404 hard.
        if kind == 'episode':
            ep = tvmaze.episode(ident)
            if ep is None and not tvmaze.episode_missing(ident):
                return unavailable()
            url = mapping.image_url((ep or {}).get('image'))
            if url:
                art = [{'type': 'snapshot', 'url': url,
                        'alt': mapping.text_of(ep.get('name'))}]
        elif kind == 'season':
            # That season's poster and fanart.tv's season art, aired order
            # only: both number seasons the way aired order does.
            if korder == AIRED:
                show = tvmaze.show(ident)
                if show is None and not tvmaze.show_missing(ident):
                    return unavailable()
                if show:
                    art = season_images(
                        show, season_no, korder,
                        season_rows(ident, korder).get(season_no))
        else:
            show = tvmaze.show(ident)
            if show is None and not tvmaze.show_missing(ident):
                return unavailable()
            if show:
                show_name = mapping.text_of(show.get('name'))
                art = mapping.images_for(show, tvmaze.images(ident),
                                         show_name)
                art += fanart.show_images(show, show_name)
        return jsonify({'MediaContainer': {
            'identifier': identifier, 'size': len(art),
            'totalSize': len(art), 'offset': 0, 'Image': art,
        }})

    @bp.route('/selftest', methods=['GET'])
    def selftest_route():
        from . import selftest
        report = selftest.run(request.args.get('q') or 'Firefly',
                              identifier=identifier)
        return jsonify(report), 200 if report.get('status') == 'ok' else 503

    return bp
