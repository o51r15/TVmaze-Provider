"""Plex's own metadata: for what TVmaze lacks, and the shows it doesn't have.

Ported from TheTVDB-Provider 1.4.0 (its Fix Match fallback) and its :dev
(ratings and theme songs by outside id).

In a library whose agent is this provider, Plex asks only this provider,
also after you pick a result from another agent in Fix Match. So a show
TVmaze lacks could only be matched wrong or filled in by hand.

Plex's metadata service (metadata.provider.plex.tv, what Plex Series uses)
answers in the same format as this provider. With PLEX_TOKEN set, Fix
Match lists Plex's results when TVmaze has no sure match for the title
(nothing scoring 82 or more), and a show matched to one is served Plex's
metadata through this provider from then on: seasons and episodes too.
The library keeps this provider as its agent; only those shows come from
Plex.

Plex's items get keys of our own so the two can't be confused:
    plex-<Plex key>    e.g. plex-5d9c086c46115600200aa2fe
and every key and guid in Plex's answers is rewritten to point back here
(plex://show/X -> <identifier>://show/plex-X). Outside ids (the Guid
list) are kept as Plex sends them.

Automatic matches never use Plex: only what you pick in Fix Match.
Plex's service wants the token for its match search only; metadata
answers without one (TheTVDB-Provider, checked 2026-12-18). So shows
matched to Plex earlier keep their data with no token, or with plex left
out of TVMAZE_FALLBACK; those only stop Plex's results being offered.
The token is sent as a header and never appears in a URL or a log line.
"""
import logging
import re

import requests

from .config import config
from . import mapping, matching

log = logging.getLogger(__name__)

PREFIX = 'plex-'
_PLEX_KEY_RE = re.compile(r'^[0-9a-f]{16,40}$')
_PLEX_GUID_RE = re.compile(r'^plex://([a-z]+)/([0-9a-f]{16,40})$')
_PATH_RE = re.compile(r'/library/metadata/([0-9a-f]{16,40})(?=$|[/?])')
KEY_FIELDS = ('ratingKey', 'parentRatingKey', 'grandparentRatingKey')
PATH_FIELDS = ('key', 'parentKey', 'grandparentKey')
GUID_FIELDS = ('guid', 'parentGuid', 'grandparentGuid')
# Plex's own extras about the item, not metadata: dropped.
DROP_FIELDS = ('Similar', 'userState', 'publicPagesURL',
               'librarySectionID', 'librarySectionTitle')
# The match fields Plex's service reads. Our guids are translated; any
# other guid is left out: an item's leftover ids are what brought a wrong
# match back before.
MATCH_FIELDS = ('type', 'title', 'year', 'index', 'parentIndex', 'manual',
                'includeChildren', 'episodeOrder', 'episodeOrdering',
                'language')
# A lookup for an extra (a rating, a theme) waits less than a whole
# request may: Plex gives up on a provider after about 90 seconds.
EXTRA_TIMEOUT = 10

_session = requests.Session()
_warned = set()


def _note_status(status):
    """Say once, as a warning, that Plex refused the token."""
    if status in (401, 403) and status not in _warned:
        _warned.add(status)
        log.warning('Plex refused PLEX_TOKEN (%s): no Plex ratings, theme '
                    'songs or Fix Match results until it is replaced',
                    status)


def searchable():
    return bool(config.plex_token) and 'plex' in config.fallback_order


def plex_key(rating_key):
    """The Plex key in one of our plex- keys, else None."""
    text = mapping.text_of(rating_key)
    if not text.startswith(PREFIX):
        return None
    key = text[len(PREFIX):]
    return key if _PLEX_KEY_RE.match(key) else None


def own_guid_key(value, identifier):
    """The Plex key in one of our guids for a Plex item, else None."""
    value = mapping.text_of(value).split('?', 1)[0]
    if not identifier or not value.startswith(identifier + '://'):
        return None
    return plex_key(value.rstrip('/').rsplit('/', 1)[-1])


def rewrite(value, identifier):
    """Plex's answer with every key and guid pointing back here."""
    if isinstance(value, list):
        return [rewrite(v, identifier) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for field, item in value.items():
        if field in DROP_FIELDS:
            continue
        if field in KEY_FIELDS and isinstance(item, str) and \
                _PLEX_KEY_RE.match(item):
            item = PREFIX + item
        elif field in PATH_FIELDS and isinstance(item, str):
            item = _PATH_RE.sub(lambda m: '/library/metadata/%s%s'
                                % (PREFIX, m.group(1)), item)
        elif field in GUID_FIELDS and isinstance(item, str):
            found = _PLEX_GUID_RE.match(item)
            if found:
                item = '%s://%s/%s%s' % (identifier, found.group(1), PREFIX,
                                         found.group(2))
        elif field == 'identifier':
            item = identifier
        else:
            item = rewrite(item, identifier)
        out[field] = item
    return out


def _headers():
    """The token goes in a header, never the URL: requests puts the URL,
    query string and all, in its error messages, and those are logged."""
    headers = {'Accept': 'application/json'}
    if config.plex_token:
        headers['X-Plex-Token'] = config.plex_token
    return headers


def _params(args=None):
    """Query arguments to pass on, without any token."""
    return {k: v for k, v in (args or {}).items()
            if k.lower() != 'x-plex-token'}


def _url(path):
    return '%s/%s' % (config.plex_base.rstrip('/'), path.lstrip('/'))


def get(path, args=None, timeout=None):
    """GET a path of Plex's service -> (status, JSON or None)."""
    try:
        resp = _session.get(_url(path), params=_params(args),
                            headers=_headers(),
                            timeout=timeout or config.timeout)
    except requests.RequestException as err:
        log.warning('Plex metadata %s failed: %s', path, type(err).__name__)
        return 503, None
    if resp.status_code != 200:
        _note_status(resp.status_code)
        log.info('Plex metadata %s answered %s', path, resp.status_code)
        return resp.status_code, None
    try:
        return 200, resp.json()
    except ValueError:
        return 502, None


def _post_match(body, timeout=None):
    """POST to Plex's match search -> its Metadata rows, or None."""
    try:
        resp = _session.post(_url('/library/metadata/matches'), json=body,
                             headers=_headers(),
                             timeout=timeout or config.timeout)
    except requests.RequestException as err:
        log.info('Plex metadata match failed: %s', type(err).__name__)
        return None
    if resp.status_code != 200:
        _note_status(resp.status_code)
        log.info('Plex metadata match answered %s', resp.status_code)
        return None
    try:
        data = resp.json()
    except ValueError:
        return None
    rows = (data.get('MediaContainer') or {}).get('Metadata') \
        if isinstance(data, dict) else None
    return [r for r in rows or [] if isinstance(r, dict)]


def match(hints, identifier):
    """Plex's match results for these hints, rewritten, or []."""
    if not searchable():
        return []
    body = {k: hints[k] for k in MATCH_FIELDS if hints.get(k) not in
            (None, '')}
    for field in ('parentGuid', 'grandparentGuid'):
        key = own_guid_key(hints.get(field), identifier)
        if key:
            kind = 'show'
            if field == 'parentGuid' and \
                    mapping.text_of(hints.get('type')) == '4':
                kind = 'season'
            body[field] = 'plex://%s/%s' % (kind, key)
    if not body.get('title') and 'parentGuid' not in body and \
            'grandparentGuid' not in body:
        return []
    return rewrite(_post_match(body) or [], identifier)


def record_by_guid(kind, guid):
    """Plex's own record for an outside id ('tvdb://81189', 'imdb://tt...'),
    as Plex's metadata service has it, or None.

    The service's match search takes an outside id as the only hint and
    answers with the one title it belongs to; the record is then read by
    Plex's key. The record has to list the same id in its Guids, so a near
    miss is never taken. Needs PLEX_TOKEN (the match search does). Used
    for what TVmaze lacks (ratings, a theme song), not for matching.
    """
    if not config.plex_token or not guid:
        return None
    body = {'type': 1 if kind == 'movie' else 2, 'guid': guid}
    for row in (_post_match(body, EXTRA_TIMEOUT) or [])[:1]:
        found = _PLEX_GUID_RE.match(mapping.text_of(row.get('guid')))
        if not found or found.group(1) != kind:
            continue
        status, data = get('/library/metadata/%s' % found.group(2),
                           timeout=EXTRA_TIMEOUT)
        if status != 200 or not isinstance(data, dict):
            return None
        items = (data.get('MediaContainer') or {}).get('Metadata') or []
        record = items[0] if items and isinstance(items[0], dict) else None
        if record and guid in [mapping.text_of(g.get('id')) for g in
                               record.get('Guid') or []
                               if isinstance(g, dict)]:
            return record
    return None


def as_show(item):
    """An item from Plex or TMDB in the shape matching reads (a TVmaze
    show's name and premiere), for scoring and fitting."""
    year = item.get('year')
    out = {'name': mapping.text_of(item.get('title')),
           'id': mapping.text_of(item.get('ratingKey'))}
    if isinstance(year, int) or mapping.text_of(year).isdigit():
        out['premiered'] = '%s-01-01' % year
    return out


def known_ids(items):
    """The IMDb, TheTVDB and TMDB guids already listed."""
    seen = set()
    for item in items:
        for guid in item.get('Guid') or []:
            if isinstance(guid, dict) and mapping.text_of(
                    guid.get('id')).startswith(('imdb://', 'tvdb://',
                                                'tmdb://')):
                seen.add(guid['id'])
    return seen


def scores_for(found, hints):
    """Each fallback item's score as TVmaze's own would be, in order."""
    query = mapping.clean_title(mapping.hint(hints, mapping.TITLE_KEYS))
    raw = mapping.text_of(mapping.hint(hints, mapping.TITLE_KEYS))
    wanted = matching.name_forms(query)
    country = matching.strip_known(raw)[2] if raw else None
    year = mapping.hint_year(hints)
    rows = [as_show(i) for i in found]
    for row, item in zip(rows, found):
        if item.get('originalTitle'):
            # An anime's own name counts as its name too.
            row['_aka'] = item['originalTitle']
    scores = []
    for row, score in zip(rows, matching.match_scores(rows, wanted, year,
                                                      country)):
        if score <= matching.SCORE_GUESS and row.get('_aka') and \
                matching.has_name({'name': row['_aka']}, wanted):
            score = matching.match_scores([dict(row, name=row['_aka'])],
                                          wanted, year, country)[0]
        scores.append(score)
    return scores


def fix_match_items(hints, identifier, after, cap=None):
    """Plex's results for Fix Match, to list with TVmaze's `after`.

    Marked in their summary and left out when they are the same title (by
    IMDb, TheTVDB or TMDB id) as one already listed. Scored the way
    TVmaze's are (matching.match_scores), but never as high as a sure
    TVmaze match: one named like the title and within a year gets at most
    81, so it lists above TVmaze's guesses and below TVmaze's own match.
    Anything else from Plex is a guess and stays at 40 or under.
    """
    seen = known_ids(after)
    found = [i for i in match(hints, identifier)
             if not {g.get('id') for g in i.get('Guid') or []
                     if isinstance(g, dict)} & seen]
    return scored(found, scores_for(found, hints), '[From Plex] ', cap)


def scored(found, scores, mark, cap=None):
    """A fallback source's Fix Match results, marked and scored: one named
    like the title and within a year at most `cap` (81 unless set: above
    TVmaze's guesses, below a sure TVmaze match), anything else a guess
    at 40 or under. The second source gets a cap one lower, so the first
    source's results list first."""
    top = matching.SCORE_FLOOR - 1 if cap is None else cap
    guess = 40 - (matching.SCORE_FLOOR - 1 - top)
    for item, score in zip(found, scores):
        item['summary'] = mark + (item.get('summary') or '')
        item['score'] = min(top, score) if score > matching.SCORE_GUESS \
            else max(1, min(guess, score - 10))
    return found


def season_or_episode(hints, identifier):
    """A season or episode match under a show matched through Plex, or
    None when the parent isn't one of ours from Plex."""
    if not any(own_guid_key(hints.get(f), identifier)
               for f in ('parentGuid', 'grandparentGuid')):
        return None
    return match(dict(hints, manual=None), identifier)
