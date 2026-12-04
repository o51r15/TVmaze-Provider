"""TVmaze records -> Plex metadata pieces.

Carried over from the TheTVDB provider because they are about Plex, not
the upstream:

* **Hint keys are not consistent.** The same field arrives as `title` or
  `name`, `filename` or `file`. Reading one spelling makes lookups answer
  an empty container and Plex quietly reverts to its built-in agent.
* **Values are not reliably strings**, so text_of never raises.

New for TVmaze:

* Summaries are HTML (`<p>...</p>`, `<i>`, entities). Plex shows markup
  literally, so it is stripped.
* Matching understands TheTVDB and IMDb ids as well as TVmaze's own,
  including the `tvdb://`, `imdb://` and
  `com.plexapp.agents.thetvdb://` guids a library moving off Plex's own
  agent carries. TVmaze resolves both through /lookup/shows.
"""
import html
import re

from .config import config

TITLE_KEYS = ('title', 'name', 'showTitle', 'parentTitle')
FILE_KEYS = ('filename', 'file', 'path', 'originalFilename')
YEAR_KEYS = ('year', 'releaseYear', 'originallyAvailableAt')
GUID_KEYS = ('guid', 'guids', 'Guid')

# {tvmaze-180}, {tvdb-78874}, {imdb-tt0303461} in a folder or file name,
# and the bare forms Plex writes into the Fix Match field.
TVMAZE_HINT_RE = re.compile(r'\{?\s*tvmaze[-_: ]+(\d+)\s*\}?', re.I)
TVDB_HINT_RE = re.compile(r'\{?\s*tvdb[-_: ]+(\d+)\s*\}?', re.I)
IMDB_HINT_RE = re.compile(r'\{?\s*imdb[-_: ]+(tt\d+)\s*\}?', re.I)
TMDB_HINT_RE = re.compile(r'\{?\s*tmdb[-_: ]+(\d+)\s*\}?', re.I)
ALL_HINT_RES = (TVMAZE_HINT_RE, TVDB_HINT_RE, IMDB_HINT_RE, TMDB_HINT_RE)

# Guids other agents and providers leave on a library.
TVDB_GUID_RE = re.compile(
    r'^(?:(?:tvdb|com\.plexapp\.agents\.thetvdb)://(\d+)'
    # The TheTVDB provider's own guids, for a library switching over.
    r'|tv\.plex\.agents\.custom\.tvdb://(?:show|season)/'
    r'(?:show|season)-(\d+))', re.I)
# HAMA (the anime agent) writes tvdb-, and tvdb2- to tvdb4- for its
# alternate numbering modes; the series id is the same in all of them.
HAMA_GUID_RE = re.compile(
    r'^com\.plexapp\.agents\.hama://tvdb[2-4]?-(\d+)', re.I)
IMDB_GUID_RE = re.compile(
    r'^(?:imdb|com\.plexapp\.agents\.imdb)://(tt\d+)', re.I)
TVMAZE_GUID_RE = re.compile(r'^tvmaze://(\d+)', re.I)

YEAR_RE = re.compile(r'(?<!\d)(19\d{2}|20\d{2})(?!\d)')
RATING_KEY_SAFE_RE = re.compile(r'[^a-zA-Z0-9_-]')
TAG_RE = re.compile(r'<[^>]+>')


# ------------------------------------------------------------------ coercion

def text_of(value):
    """Whatever came back, as a string. Never raises."""
    if isinstance(value, str):
        return value
    if value is None:
        return ''
    return '%s' % value


def clean_html(value):
    """TVmaze summary HTML -> plain text, paragraphs kept apart."""
    text = text_of(value)
    if not text:
        return ''
    text = re.sub(r'</p>\s*<p[^>]*>', '\n\n', text, flags=re.I)
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.I)
    text = TAG_RE.sub('', text)
    text = html.unescape(text)
    return re.sub(r'[ \t]{2,}', ' ', text).strip()


def date_of(record):
    """An ISO date string, or ''."""
    if not hasattr(record, 'get'):
        return ''
    for key in ('airdate', 'premiered', 'premiereDate'):
        value = record.get(key)
        if isinstance(value, str) and value:
            return value[:10]
    return ''


def year_of(record):
    found = date_of(record)
    return int(found[:4]) if found[:4].isdigit() else None


def safe_rating_key(value):
    """Plex accepts only [a-zA-Z0-9_-] in a ratingKey."""
    return RATING_KEY_SAFE_RE.sub('-', text_of(value))


def hint(hints, keys):
    """First populated value among Plex's several spellings."""
    if not hasattr(hints, 'get'):
        return ''
    for key in keys:
        value = hints.get(key)
        if value not in (None, '', [], {}):
            return value
    return ''


def image_url(value, prefer='original'):
    """A TVmaze image object ({medium, original}) or a URL -> URL."""
    if isinstance(value, str) and value:
        return value
    if isinstance(value, dict):
        for key in (prefer, 'original', 'medium', 'url'):
            found = value.get(key)
            if isinstance(found, str) and found:
                return found
            if isinstance(found, dict) and found.get('url'):
                return found['url']
    return None


# -------------------------------------------------------------------- lookups

def _guid_values(hints):
    raw = hint(hints, GUID_KEYS)
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    for item in items:
        value = text_of(item.get('id') if hasattr(item, 'get') else item)
        if value:
            yield value.strip()


def own_guid_id(hints, identifier):
    """A TVmaze show id out of one of this provider's own guids."""
    for value in _guid_values(hints):
        if value.startswith(identifier + '://'):
            tail = value.rsplit('/', 1)[-1]
            found = re.match(r'(?:show|season)-(\d+)', tail)
            if found:
                return found.group(1)
    return None


def external_ids(hints, identifier=None):
    """-> [(kind, value)] from guids and id hints, most specific first.

    kind is 'tvmaze', 'thetvdb' or 'imdb'. Our own guid wins, then
    explicit ids written into the title or filename, then guids left by
    other agents.
    """
    out = []

    def add(kind, value):
        if value and (kind, value) not in out:
            out.append((kind, value))

    if identifier:
        add('tvmaze', own_guid_id(hints, identifier))
    for keys in (TITLE_KEYS, FILE_KEYS):
        text = text_of(hint(hints, keys))
        for kind, pattern in (('tvmaze', TVMAZE_HINT_RE),
                              ('thetvdb', TVDB_HINT_RE),
                              ('imdb', IMDB_HINT_RE)):
            found = pattern.search(text)
            if found:
                add(kind, found.group(1))
    for value in _guid_values(hints):
        for kind, pattern in (('tvmaze', TVMAZE_GUID_RE),
                              ('thetvdb', TVDB_GUID_RE),
                              ('thetvdb', HAMA_GUID_RE),
                              ('imdb', IMDB_GUID_RE)):
            found = pattern.match(value)
            if found:
                add(kind, next(g for g in found.groups() if g))
        # A bare tvdb-78874 with no scheme, the form Plex writes into the
        # Fix Match field.
        if '://' not in value:
            for kind, pattern in (('tvmaze', TVMAZE_HINT_RE),
                                  ('thetvdb', TVDB_HINT_RE),
                                  ('imdb', IMDB_HINT_RE)):
                found = pattern.search(value)
                if found:
                    add(kind, found.group(1))
    return out


def clean_title(text):
    """A searchable show title out of a title or filename hint."""
    text = text_of(text)
    if config.strip_path:
        text = re.split(r'[\\/]', text)[-1]
    text = re.sub(r'\.(mkv|mp4|avi|m4v|ts|mov|wmv|flv|mpg)$', '', text,
                  flags=re.I)
    for pattern in ALL_HINT_RES:
        text = pattern.sub(' ', text)
    text = re.sub(r'\((19\d{2}|20\d{2})\)', ' ', text)
    # Dots are word separators only in a name with no spaces
    # (Firefly.2002.S01E01). In a real title they're part of it:
    # "Marvel's Agents of S.H.I.E.L.D." searched as "S H I E L D" finds
    # nothing on TVmaze.
    if ' ' in text.strip():
        text = re.sub(r'_+', ' ', text)
    else:
        text = re.sub(r'[._]+', ' ', text)
    text = re.sub(r'\bS\d{1,2}\s*E\d{1,3}\b', ' ', text, flags=re.I)
    text = re.sub(r'\bseason\s*\d{1,2}\b', ' ', text, flags=re.I)
    return re.sub(r'\s{2,}', ' ', text).strip(' -')


def hint_year(hints):
    for key in YEAR_KEYS:
        found = YEAR_RE.search(text_of(hints.get(key)
                                       if hasattr(hints, 'get') else ''))
        if found:
            return found.group(1)
    # The raw title, not the cleaned one: cleaning strips '(2002)'.
    for keys in (TITLE_KEYS, FILE_KEYS):
        raw = text_of(hint(hints, keys))
        for pattern in ALL_HINT_RES:
            raw = pattern.sub(' ', raw)
        found = YEAR_RE.search(raw)
        if found:
            return found.group(1)
    return None


# ------------------------------------------------------------------- imagery

# TVmaze image types -> Plex image types. 'typography' is the show's title
# logo, which Plex fills its Logo field from as 'clearLogo'. Banners are
# left out: 'banner' isn't a type Plex keeps from a provider, and it drops
# every one it's sent. Untyped images could be anything, so they're left
# out too. TVmaze has nothing square for Plex's Square Art.
IMAGE_TYPE_MAP = {'poster': 'coverPoster', 'background': 'background',
                  'typography': 'clearLogo'}
TYPE_ORDER = {'coverPoster': 0, 'background': 1, 'snapshot': 2,
              'clearLogo': 3}


def _area(row):
    res = (row.get('resolutions') or {}).get('original') or {}
    try:
        return int(res.get('width') or 0) * int(res.get('height') or 0)
    except (TypeError, ValueError):
        return 0


def images_for(show, image_rows=None, title=''):
    """A Plex Image array: poster first, TVmaze's main image of each type
    first, then larger before smaller."""
    cand, seen = [], set()

    def add(kind, url, main=False, area=0):
        if not url or not kind or url in seen:
            return
        seen.add(url)
        cand.append((TYPE_ORDER.get(kind, 9), not main, -area,
                     {'type': kind, 'url': url, 'alt': title}))

    for row in image_rows or []:
        if not isinstance(row, dict):
            continue
        kind = IMAGE_TYPE_MAP.get(row.get('type'))
        add(kind, image_url(row.get('resolutions')), bool(row.get('main')),
            _area(row))
    if isinstance(show, dict):
        add('coverPoster', image_url(show.get('image')), True)
    cand.sort(key=lambda c: c[:3])
    return [c[3] for c in cand]


# ------------------------------------------------------------------- people

def people_from(cast_rows, crew_rows=None):
    """Plex Role entries from TVmaze cast (and optionally crew)."""
    if not config.include_cast:
        return []
    roles = []
    for row in cast_rows or []:
        if not isinstance(row, dict):
            continue
        person = row.get('person') or {}
        name = text_of(person.get('name')).strip()
        if not name:
            continue
        entry = {'tag': name, 'order': len(roles) + 1}
        role = text_of((row.get('character') or {}).get('name')).strip()
        if role:
            entry['role'] = role
        thumb = image_url(person.get('image')) or \
            image_url((row.get('character') or {}).get('image'))
        if thumb:
            entry['thumb'] = thumb
        roles.append(entry)
        if len(roles) >= config.max_cast:
            return roles
    if config.include_crew:
        for row in crew_rows or []:
            if not isinstance(row, dict):
                continue
            person = row.get('person') or {}
            name = text_of(person.get('name')).strip()
            if not name:
                continue
            entry = {'tag': name, 'order': len(roles) + 1,
                     'role': text_of(row.get('type')).strip() or 'Crew'}
            thumb = image_url(person.get('image'))
            if thumb:
                entry['thumb'] = thumb
            roles.append(entry)
            if len(roles) >= config.max_cast:
                break
    return roles


def tags_from(values, limit=None):
    """A Plex tag array from a list of strings or {name} objects."""
    out = []
    for item in values if isinstance(values, list) else []:
        name = item.get('name') if isinstance(item, dict) else item
        name = text_of(name).strip()
        if name and {'tag': name} not in out:
            out.append({'tag': name})
        if limit and len(out) >= limit:
            break
    return out


def external_guids(show):
    """Plex Guid entries from a show's externals."""
    ext = (show or {}).get('externals') or {}
    out = []
    if ext.get('imdb'):
        out.append({'id': 'imdb://%s' % ext['imdb']})
    if ext.get('thetvdb'):
        out.append({'id': 'tvdb://%s' % ext['thetvdb']})
    return out
