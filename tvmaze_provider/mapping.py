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
# A year in a title or folder only counts in brackets, the way Plex and
# Sonarr write it: "Firefly (2002)". A bare number is the title itself for
# a show called 1923 or 1883.
BRACKET_YEAR_RE = re.compile(r'[(\[](19\d{2}|20\d{2})[)\]]')
# "(US)", "(UK)" at the end of a title. TVmaze's names have no such tag,
# and its search answers nothing at all for "Shameless (US)".
COUNTRY_TAG_RE = re.compile(r'\s*[(\[][A-Z]{2,3}[)\]]\s*$')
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
    text = re.sub(r'[(\[](19\d{2}|20\d{2})[)\]]', ' ', text)
    text = text.strip()
    while COUNTRY_TAG_RE.search(text) and COUNTRY_TAG_RE.sub('', text):
        text = COUNTRY_TAG_RE.sub('', text).rstrip()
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
    """The year Plex sent, else one written into the title or filename.

    In a title a year only counts in brackets ("Firefly (2002)"): "1923"
    is a show, not a year. A filename with no spaces is a release name
    (Firefly.2002.S01E01.mkv), where the year stands bare.
    """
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
        found = BRACKET_YEAR_RE.search(raw)
        if found:
            return found.group(1)
        if keys is FILE_KEYS:
            name = re.split(r'[\\/]', raw.strip())[-1]
            found = YEAR_RE.search(name)
            if found and ' ' not in name.strip() and \
                    name.strip().find(found.group(1)) > 0:
                return found.group(1)
    return None


# ------------------------------------------------------------------- imagery

# TVmaze image types -> Plex image types. Only posters and backgrounds have
# a match. 'typography' looks like a logo but is a flat JPG, black text on
# white, so as Plex's Logo (clearLogo, which expects a transparent PNG) it
# shows as a white box. Banners are dropped by Plex, untyped images could be
# anything, and TVmaze has nothing square for Square Art.
IMAGE_TYPE_MAP = {'poster': 'coverPoster', 'background': 'background'}
TYPE_ORDER = {'coverPoster': 0, 'background': 1, 'snapshot': 2}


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

# TVmaze crew types -> Plex people arrays. Anything not listed (casting,
# art director, associate and line producers, ...) has no Plex heading
# and is left out; TVmaze's crew lists are long.
JOB_ARRAYS = {
    'Creator': 'Writer', 'Developer': 'Writer', 'Writer': 'Writer',
    'Story By': 'Writer', 'Teleplay By': 'Writer',
    'Director': 'Director',
    'Executive Producer': 'Producer', 'Producer': 'Producer',
    'Showrunner': 'Producer',
}


def people_by_job(cast_rows, crew_rows=None):
    """Plex Role, Director, Writer and Producer arrays from TVmaze cast and
    crew rows: a show's cast and crew, or an episode's guest cast and guest
    crew (whose job is under `guestCrewType`).

    Before 1.2.0 crew, when it was on at all, went into Role, so a show's
    creator appeared in the cast as an actor. Now actors are the cast, with
    their character and photo, and crew go under their own heading.
    TVMAZE_MAX_CAST caps the cast only; TVMAZE_INCLUDE_CAST and
    TVMAZE_INCLUDE_CREW switch each side off.
    """
    out = {}
    seen = {}

    def add(array, name, role, thumb):
        if (array, name) in seen:
            # One person, one entry per heading. An actor with two
            # characters keeps both, as "A / B"; a creator who is also the
            # writer stays one writer.
            entry = seen[(array, name)]
            if array == 'Role' and role and \
                    role not in entry.get('role', '').split(' / '):
                entry['role'] = (entry['role'] + ' / ' + role
                                 if entry.get('role') else role)
            return
        entries = out.setdefault(array, [])
        if array == 'Role' and len(entries) >= config.max_cast:
            return
        entry = {'tag': name, 'order': len(entries) + 1}
        if role:
            entry['role'] = role
        if thumb:
            entry['thumb'] = thumb
        entries.append(entry)
        seen[(array, name)] = entry

    if config.include_cast:
        for row in cast_rows or []:
            if not isinstance(row, dict):
                continue
            person = row.get('person') or {}
            name = text_of(person.get('name')).strip()
            if not name:
                continue
            character = row.get('character') or {}
            add('Role', name, text_of(character.get('name')).strip(),
                image_url(person.get('image')) or
                image_url(character.get('image')))
    if config.include_crew:
        for row in crew_rows or []:
            if not isinstance(row, dict):
                continue
            person = row.get('person') or {}
            name = text_of(person.get('name')).strip()
            job = text_of(row.get('type') or
                          row.get('guestCrewType')).strip()
            array = JOB_ARRAYS.get(job)
            if not name or not array:
                continue
            # The job is the role where the heading doesn't already say
            # it: "Creator" under Writer, "Executive Producer" under
            # Producer.
            add(array, name, job if job != array else '',
                image_url(person.get('image')))
    return out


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


def network_and_country(show):
    """Plex Network and Country arrays from a show's network or, for a
    streaming show, its web channel."""
    out = {}
    for field in ('network', 'webChannel'):
        value = (show or {}).get(field)
        if not isinstance(value, dict):
            continue
        name = text_of(value.get('name')).strip()
        if name and 'Network' not in out:
            out['Network'] = [{'tag': name}]
        country = text_of((value.get('country') or {}).get('name')).strip()
        if country and 'Country' not in out:
            out['Country'] = [{'tag': country}]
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
