"""Is this TVmaze show the one Plex means? Names, years and country tags.

Shared by the show match (ranking) and the season match's title fallback
(picking one show or none). Ported from TheTVDB-Provider 1.3.1 (#16), with
what TVmaze needs on top:

* Plex and folder names tell same-named shows apart with a trailing tag:
  "The Office (US)", "Doctor Who (2005)". TVmaze's names carry no tag, and
  its search answers nothing at all for "Shameless (US)", so the tag comes
  off before searching and is used to choose instead.
* Names compare in any script, without accents ("Shogun" is "Shōgun") and
  with TVmaze's "×" read as an x ("Spy x Family" is "Spy×Family").
* A search row only has the show's main name. Other names (a Japanese
  title, a translation) are TVmaze's akas, one call per show, so they are
  only fetched when no row has the name.
"""
import re
import unicodedata

from . import mapping

TRAILING_TAG_RE = re.compile(r'\s*[(\[]([^()\[\]]*)[)\]]\s*$')
BRACKET_YEAR_RE = re.compile(r'^(19\d{2}|20\d{2})$')
# Country tags as Plex, Sonarr and TheTVDB write them, to TVmaze's codes.
COUNTRY_ALIASES = {'UK': 'GB', 'USA': 'US', 'ENG': 'GB'}
COUNTRY_RE = re.compile(r'^[A-Z]{2,3}$')

# How many search rows get their akas fetched when none has the name. The
# right show is near the top of TVmaze's own ranking when it is there.
AKA_ROWS = 5


def comparable(text):
    """A name reduced to letters and digits, for 'is this the same name'.

    Any script counts: a Japanese name stays Japanese rather than reducing
    to '' and equalling every other non-Latin name. Accents come off Latin
    letters only, so kana keep their marks.
    """
    text = unicodedata.normalize('NFKC', mapping.text_of(text))
    text = text.replace('×', 'x')   # Spy×Family
    out = []
    for ch in unicodedata.normalize('NFKD', text):
        if unicodedata.combining(ch) and out and out[-1].isascii():
            continue
        out.append(ch)
    text = unicodedata.normalize('NFC', ''.join(out)).casefold()
    return re.sub(r'[\W_]+', '', text)


def strip_known(text):
    """"Shameless (US) (2011)" -> ("Shameless", "2011", "US").

    Only trailing year and country tags come off. Any other bracket is
    part of the name: "Prison Break (Proof of Innocence)" is not
    "Prison Break".
    """
    text = mapping.text_of(text).strip()
    year = country = None
    while True:
        found = TRAILING_TAG_RE.search(text)
        if not found or not text[:found.start()].strip():
            break
        tag = found.group(1).strip()
        if BRACKET_YEAR_RE.match(tag) and not year:
            year = tag
        elif COUNTRY_RE.match(tag) and not country:
            country = COUNTRY_ALIASES.get(tag, tag)
        else:
            break
        text = text[:found.start()].rstrip()
    return text, year, country


def name_forms(text):
    """The comparable forms of a name: as it is, and without its trailing
    year and country tags, which are checked apart."""
    bare = strip_known(text)[0]
    forms = {comparable(text), comparable(bare)}
    forms.discard('')
    return forms


def show_country(show):
    """The country code of a show's network or streaming service."""
    for field in ('network', 'webChannel'):
        value = (show or {}).get(field)
        if isinstance(value, dict):
            code = ((value.get('country') or {}).get('code') or '').upper()
            if code:
                return code
    return ''


def show_year(show):
    return mapping.text_of(mapping.year_of(show) or '')


def show_id(show):
    found = mapping.text_of((show or {}).get('id'))
    return found if found.isdigit() else ''


def has_name(show, wanted, akas=None):
    """-> 'own' if the show's own name is one of `wanted`, 'aka' if only
    one of its other names is, else ''."""
    if not wanted:
        return ''
    if name_forms((show or {}).get('name')) & wanted:
        return 'own'
    for row in akas or []:
        name = row.get('name') if isinstance(row, dict) else row
        if name_forms(name) & wanted:
            return 'aka'
    return ''


def rank(results, wanted, year=None, country=None):
    """Search rows with the show Plex means first, for the show match.

    TVmaze ranks by how well the text matches, so a different show with
    the same name, or a longer name that contains it, can come first; and
    Plex's automatic match takes the top result. Shows with the name come
    first; among them the one with the year, then the one from the
    country in the title's tag. Otherwise TVmaze's order is kept.
    """
    def key(show):
        named = bool(has_name(show, wanted))
        right_year = bool(year) and show_year(show) == year
        right_country = bool(country) and show_country(show) == country
        return (not named, not right_year, not right_country)
    return sorted(results or [], key=key)


def pick(results, wanted, year=None, country=None, akas_of=None, log=None):
    """One show id for a season whose show is known only by its title, or
    None. TheTVDB-Provider #16, as fixed in its 1.3.1.

    Only a show with the name counts (its own name, or one of its akas when
    no row has it as its own). A country tag rules out shows from another
    country. The year picks between shows with the name, allowing a year
    either way when only one is near it. After that, a show whose own name
    it is beats one that only has it as an aka. With no such show, or a
    tie nothing settles, there is no match: an unmatched season can be
    repaired, but a season filed under another show (a remake, a reboot)
    puts that show's episodes on the files.
    """
    rows = [r for r in results or [] if isinstance(r, dict) and show_id(r)]
    named = []      # (id, year, own name?)
    for show in rows:
        how = has_name(show, wanted)
        if how:
            named.append((show_id(show), show_year(show), True,
                          show_country(show)))
    if not named and akas_of:
        for show in rows[:AKA_ROWS]:
            how = has_name(show, wanted, akas_of(show_id(show)))
            if how:
                named.append((show_id(show), show_year(show), how == 'own',
                              show_country(show)))
    if country:
        # A show from another country is a different show ("The Office"
        # US and UK). One with no country on TVmaze stays in.
        named = [n for n in named if not n[3] or n[3] == country]

    def near(y):
        return y.isdigit() and abs(int(y) - int(year)) <= 1

    best = None
    if year:
        same = [n for n in named if n[1] == year]
        close = [n for n in named if near(n[1])]
        if len(same) == 1:
            best = same[0][0]
        elif not same and len(close) == 1:
            # TVmaze's year is the premiere; a folder's can be off by one.
            # Further out is another show, such as a remake TVmaze lacks.
            best = close[0][0]
        pool = same or close
    else:
        if len(named) == 1:
            best = named[0][0]
        pool = named
    if not best:
        own = [n for n in pool if n[2]]
        if len(own) == 1:
            best = own[0][0]
    return best
