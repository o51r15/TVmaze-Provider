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


LEADING_ARTICLE_RE = re.compile(r'^\s*(?:the|a|an)\s+', re.I)


def spellings(text):
    """A name as written, without a leading "The"/"A"/"An", and with "&"
    read as "and": folders write "Fall Guy" and "Captain Caveman & Son"
    for "The Fall Guy" and "Captain Caveman and Son". From
    TheTVDB-Provider."""
    text = mapping.text_of(text)
    anded = re.sub(r'\s*&\s*', ' and ', text)
    return {text, anded, LEADING_ARTICLE_RE.sub('', text),
            LEADING_ARTICLE_RE.sub('', anded)}


# A German specialty: "ä", "ö", "ü" may be written "ae", "oe", "ue" (and
# "ß" as "ss", which casefold() already does). It is still the accepted
# spelling wherever the letters are unavailable, which for a long time
# included file and folder names, so "Loewenzahn" is TVmaze's
# "Löwenzahn". comparable() drops accents ("Lowenzahn"), so a name with
# umlauts gets both forms. From TheTVDB-Provider 1.4.5 (#23); TVmaze's
# search already finds the show either way, so only the comparison is
# needed here.
UMLAUT_FOLD = str.maketrans({'ä': 'ae', 'ö': 'oe', 'ü': 'ue',
                             'Ä': 'Ae', 'Ö': 'Oe', 'Ü': 'Ue'})


def _written_forms(text):
    """A name and its tag-less form, without the article and "&"
    spellings, each also with its umlauts written out."""
    bare = strip_known(text)[0]
    forms = set()
    for name in (text, bare):
        forms.add(comparable(name))
        written = unicodedata.normalize('NFC', mapping.text_of(name))
        if written.translate(UMLAUT_FOLD) != written:
            forms.add(comparable(written.translate(UMLAUT_FOLD)))
    forms.discard('')
    return forms


def name_forms(text):
    """The comparable forms of a name: as it is, without its trailing year
    and country tags (checked apart), and each of those without a leading
    article and with "&" as "and"."""
    forms = set()
    for spelling in spellings(text):
        forms |= _written_forms(spelling)
    return forms


def named_as_written(query, name):
    """Named as the query is written, not only once a leading article is
    added or dropped or "&" read as "and": "Ghost Game" is a show called
    "Ghost Game" before it is one called "The Ghost Game"."""
    wanted = _written_forms(query)
    return bool(wanted) and bool(wanted & _written_forms(name))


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


def year_bucket(show, year):
    """0 within a year of the asked year (or no year asked), 1 when TVmaze
    has no year for the show, 2 further out. The same lines match_scores
    draws, so ranking never puts a show it scores lower ahead."""
    if not year:
        return 0
    found = show_year(show)
    if not found.isdigit():
        return 1
    return 0 if abs(int(found) - int(year)) <= 1 else 2


def _year_distance(show, year):
    found = show_year(show)
    if not year or not found.isdigit():
        return 99
    return abs(int(found) - int(year))


def wrong_country(show, country):
    """A "(US)" tag that the show's country rules out. A show with no
    country on TVmaze (most streaming shows) isn't ruled out."""
    found = show_country(show)
    return bool(country) and bool(found) and found != country


def _country_rank(show, country):
    """0 the tag's country, 1 no country on TVmaze, 2 another country;
    all 0 when there's no tag."""
    if not country:
        return 0
    found = show_country(show)
    if not found:
        return 1
    return 0 if found == country else 2


# Named as written before named only through an article or "&", at the
# same year line or the next: "Ghost Game" (2024) is a show called "Ghost
# Game", not "The Ghost Game" (2025). From TheTVDB-Provider.
_TIERS = {(True, 0): 0, (True, 1): 1, (False, 0): 2, (False, 1): 3,
          (True, 2): 4, (False, 2): 5}


def rank(results, wanted, year=None, country=None, query=None):
    """Search rows with the show Plex means first, for the show match.

    TVmaze ranks by how well the text matches, so a different show with
    the same name, or a longer name that contains it, can come first; and
    Plex's automatic match takes the top result. Shows with the name come
    first. Among them: within a year of the asked year, then with no year,
    then further out (match_scores' lines; ranking by the exact year alone
    put a same-named show from the asked year ahead of the one a year off
    that the folder meant); named as written ahead of named only with an
    article; the country in a "(US)" tag; the nearer year. Otherwise
    TVmaze's order is kept.
    """
    rows = [r for r in results or [] if isinstance(r, dict)]
    order = {id(r): i for i, r in enumerate(rows)}

    def key(show):
        named = bool(has_name(show, wanted))
        written = bool(query) and named_as_written(query, show.get('name'))
        return (not named, _TIERS[(written or not query,
                                   year_bucket(show, year))],
                _country_rank(show, country), _year_distance(show, year),
                order[id(show)])
    return sorted(rows, key=key)


# Match scores. Plex takes the top result of an automatic match only when
# it scores high enough; the line isn't documented for custom providers,
# and Plex's older agents used roughly 80. A guess (a show that isn't
# named like the title, or is years off) stays well under it, so a show
# TVmaze doesn't have is left unmatched rather than matched wrong. Fix
# Match still lists every result. Same numbers as TheTVDB-Provider.
SCORE_SURE, SCORE_FLOOR = 100, 82
SCORE_NO_YEAR, SCORE_YEARS_OFF, SCORE_GUESS = 75, 60, 50


def match_scores(rows, wanted, year=None, country=None, trusted=()):
    """A score per row, in the rows' order, never rising.

    Named like the query and within a year of the asked year (or no year
    asked): 100, then 98, ... down to 82. Named, with no year on TVmaze:
    75. Named but further out, or from another country than a "(US)" tag
    says: 60. Anything else is a guess: 50 and down. `trusted` holds the
    ids of shows a narrower search already vouched for; they count as
    named.
    """
    out, last, seen = [], SCORE_SURE, {}
    for row in rows:
        named = show_id(row) in trusted or bool(has_name(row, wanted))
        found = show_year(row)
        if not named:
            base, floor = SCORE_GUESS, 1
        elif wrong_country(row, country):
            base, floor = SCORE_YEARS_OFF, 51
        elif not year or (found.isdigit() and
                          abs(int(found) - int(year)) <= 1):
            base, floor = SCORE_SURE, SCORE_FLOOR
        elif not found.isdigit():
            base, floor = SCORE_NO_YEAR, 61
        else:
            base, floor = SCORE_YEARS_OFF, 51
        step = seen.get(base, 0)
        seen[base] = step + 1
        score = min(last, max(floor, base - 2 * step))
        out.append(score)
        last = score
    return out


def fits(show, hints, akas=None):
    """Does a show an id pointed at agree with the item Plex is matching?

    Plex sends the ids an item already carries, and keeps them after an
    Unmatch, so a wrong match came straight back with the next match: the
    ids it left behind pointed at the wrong show again. An id from a guid
    must fit: within a year of the item's year, or, with no year to
    compare, named like its title. With neither a year nor a title there
    is nothing to disagree with. From TheTVDB-Provider.
    """
    year = mapping.hint_year(hints)
    found = show_year(show)
    if year and found.isdigit():
        return abs(int(found) - int(year)) <= 1
    query = mapping.clean_title(mapping.hint(hints, mapping.TITLE_KEYS))
    wanted = name_forms(query)
    if not wanted:
        return True
    return bool(has_name(show, wanted, akas))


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
