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
# "{tvmaze-180}", "{tvdb-78874}", "[imdb tt0303461]" in a title or file
# name. The spaces inside the brace are only taken after a brace: a bare
# r'\{?\s*' in front rescans a long run of spaces from every position
# (quadratic time). Spaces before a hint don't need taking: clean_title
# closes up the gap it leaves.
TVMAZE_HINT_RE = re.compile(r'(?:\{\s*)?tvmaze[-_: ]+(\d+)\s*\}?', re.I)
TVDB_HINT_RE = re.compile(r'(?:\{\s*)?tvdb[-_: ]+(\d+)\s*\}?', re.I)
IMDB_HINT_RE = re.compile(r'(?:\{\s*)?imdb[-_: ]+(tt\d+)\s*\}?', re.I)
TMDB_HINT_RE = re.compile(r'(?:\{\s*)?tmdb[-_: ]+(\d+)\s*\}?', re.I)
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
# and its search answers nothing at all for "Shameless (US)". Matched by
# trailing_tag, not a regex (see there).
COUNTRY_TAG_RE = re.compile(r'^[A-Z]{2,3}$')
RATING_KEY_SAFE_RE = re.compile(r'[^a-zA-Z0-9_-]')
# An HTML tag. Not "<[^>]+>": on text with many "<" and no ">" that one
# scans to the end from every "<", which takes quadratic time.
TAG_RE = re.compile(r'<[^<>]+>')
# A cap on any one match hint, well past any title or file path. Plex
# never sends more, but anything on the network can post to the provider.
MAX_HINT = 1024


def trailing_tag(text):
    """A bracketed tag ending `text` -> (where the name before it ends,
    the tag's text), or None. "Shameless (US) " -> (9, 'US').

    Brackets may be round or square, and the tag holds no bracket. Plain
    string work rather than r'\\s*[(\\[]([^()\\[\\]]*)[)\\]]\\s*$': that
    pattern, searched over a long run of spaces, backtracks through the
    whole run from every position (quadratic time; CodeQL
    py/polynomial-redos).
    """
    text = text_of(text).rstrip()
    if not text or text[-1] not in ')]':
        return None
    body = text[:-1]
    opener = max(body.rfind('('), body.rfind('['))
    if opener < 0:
        return None
    inner = body[opener + 1:]
    if ')' in inner or ']' in inner:
        return None
    return len(body[:opener].rstrip()), inner


def ampersand_as(text, word=''):
    """"Captain Caveman & Son" with "&" as `word` ("and"), or as a space
    when `word` is empty, and the spaces around it as one.

    Not re.sub(r'\\s*&\\s*', ...): with no "&" in a long run of spaces,
    that scans the rest of the run from every position (quadratic time;
    CodeQL py/polynomial-redos). Splitting on whitespace is linear, and
    the other runs of spaces it also closes up don't matter to a name.
    """
    text = text_of(text)
    if '&' not in text:
        return text
    return ' '.join(text.replace('&', ' %s ' % word if word else ' ')
                    .split())


def bounded(hints):
    """Match hints with every string cut to MAX_HINT characters."""
    if not isinstance(hints, dict):
        return hints
    return {k: v[:MAX_HINT] if isinstance(v, str) else v
            for k, v in hints.items()}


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
    text = re.sub(r'</p>\s*<p[^<>]*>', '\n\n', text, flags=re.I)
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


def guid_values(hints):
    """Every guid the hints carry, as strings."""
    return list(_guid_values(hints))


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


_FILE_EXT_RE = re.compile(r'\.[A-Za-z0-9]{2,4}$')


def looks_like_path(text):
    """A file path rather than a title with a slash in it.

    "Love/Hate" and "Dark/Web" are titles: cutting them at the slash
    searched for "Hate" and "Web". A backslash, two or more slashes, or a
    slash and a file extension make it a path. From TheTVDB-Provider.
    """
    text = text_of(text)
    if '\\' in text or text.count('/') >= 2:
        return True
    return '/' in text and bool(_FILE_EXT_RE.search(text))


def clean_title(text):
    """A searchable show title out of a title or filename hint."""
    text = text_of(text)
    if config.strip_path and looks_like_path(text):
        text = re.split(r'[\\/]', text)[-1]
    text = re.sub(r'\.(mkv|mp4|avi|m4v|ts|mov|wmv|flv|mpg)$', '', text,
                  flags=re.I)
    for pattern in ALL_HINT_RES:
        text = pattern.sub(' ', text)
    text = re.sub(r'[(\[](19\d{2}|20\d{2})[)\]]', ' ', text)
    text = text.strip()
    while True:
        tag = trailing_tag(text)
        if not tag or not tag[0] or not COUNTRY_TAG_RE.match(tag[1]):
            break
        text = text[:tag[0]]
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
            if name.strip() and ' ' not in name.strip():
                found = file_title_year(name)[1]
                if found:
                    return found
    return None


_RELEASE_TAG_RE = re.compile(
    r'^(?:\d{3,4}p|4k|uhd|bluray|blu-ray|bdrip|brrip|web-?dl|webrip|web|'
    r'hdtv|dvdrip|remux|hdr|x26[45]|h\.?26[45]|hevc|proper|repack|extended|'
    r'unrated|remastered|s\d{1,2}e\d{1,3}|s\d{1,2})$', re.I)


def file_title_year(path):
    """(title words, year) from a release-style file name, year or None.

    The year is the last year-like word before the first release tag
    (S01E01, 1080p, WEB-DL...), so The.Expanse.2015.S01E01 is "The
    Expanse" from 2015, 2001.Nights.2023.S01E01 is "2001 Nights" from
    2023, and a name that is only a year before its tags (1923.S01E01)
    is a title with no year. From TheTVDB-Provider: the first year-like
    word was taken before, so a show named with a year got that year.
    """
    name = re.split(r'[\\/]', text_of(path))[-1]
    name = _FILE_EXT_RE.sub('', name)
    words = [w for w in re.split(r'[\s._]+', name) if w]
    for i, word in enumerate(words):
        if i and _RELEASE_TAG_RE.match(word.strip('()[]')):
            words = words[:i]
            break
    year = None
    if len(words) > 1 and YEAR_RE.fullmatch(words[-1].strip('()[]')):
        year = words.pop().strip('()[]')
    return ' '.join(words), year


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


_IMDB_ID_RE = re.compile(r'^tt\d+$')


def external_guids(show, settings=None):
    """Plex Guid entries from a show's externals: imdb:// and tvdb://.

    Seerr reads ids only from this list, and Kometa, Tautulli and the like
    read it too (TheTVDB-Provider #21). A value that isn't a valid id is
    left out. Each source has its own TVMAZE_GUID_* switch, read from
    `settings` (the caller's config) when given. TVmaze has no TMDB ids.
    """
    settings = settings or config
    ext = (show or {}).get('externals') or {}
    out = []
    imdb = text_of(ext.get('imdb')).strip()
    if settings.guid_imdb and _IMDB_ID_RE.match(imdb):
        out.append({'id': 'imdb://%s' % imdb})
    tvdb = text_of(ext.get('thetvdb')).strip()
    if settings.guid_tvdb and tvdb.isdigit():
        out.append({'id': 'tvdb://%s' % tvdb})
    return out
