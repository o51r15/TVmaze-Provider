"""Config, mapping, client and provider tests.

Upstream is stubbed; no network and no API key needed:

    python3 tests/test_provider.py

The provider tests carry over every Plex behaviour the TheTVDB provider
had a test for, against Firefly-shaped TVmaze data.
"""
import io
import os
import sys
import unittest
from contextlib import contextmanager
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from tvmaze_provider import config as config_mod  # noqa: E402
from tvmaze_provider.config import config, truthy  # noqa: E402
from tvmaze_provider import cache_core, fanart, mapping, matching, series, tvmaze  # noqa: E402,E501

ID = 'tv.plex.agents.custom.tvmaze'


@contextmanager
def setting(**values):
    old = {k: getattr(config, k) for k in values}
    for k, v in values.items():
        setattr(config, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(config, k, v)


# ------------------------------------------------------------------ fixtures

def ep(eid, season, number, name, airdate='2002-10-01', kind='regular',
       airstamp=None):
    return {'id': eid, 'season': season, 'number': number, 'name': name,
            'type': kind, 'airdate': airdate, 'airstamp': airstamp,
            'runtime': 60, 'summary': '<p>%s &amp; more</p>' % name,
            'image': {'medium': 'm%s' % eid, 'original': 'o%s' % eid},
            '_links': {'show': {'href': 'https://api.tvmaze.com/shows/180'}}}


# Firefly as TVmaze has it: Serenity aired 11th, the last three unaired.
AIRED = [ep(12995 + i, 1, i + 1, 'Ep%d' % (i + 1)) for i in range(10)]
AIRED.append(ep(13005, 1, 11, 'Serenity', '2002-12-20'))
AIRED += [ep(13007 + i, 1, 12 + i, 'Late%d' % i, '') for i in range(3)]
AIRED.append(ep(20001, 1, None, 'Done the Impossible', '2006-07-01',
                'significant_special', '2006-07-01T00:00:00+00:00'))
AIRED.append(ep(20002, 1, None, 'Recap', '2002-09-01',
                'insignificant_special'))
EP_BY_ID = {e['id']: e for e in AIRED}


def alt_entry(season, number, eid):
    return {'id': eid * 10, 'season': season, 'number': number,
            '_embedded': {'episodes': [EP_BY_ID[eid]]}}


# DVD order: Serenity first, then the rest in production order.
DVD = [alt_entry(1, 1, 13005)] + [
    alt_entry(1, n + 2, eid) for n, eid in
    enumerate([e['id'] for e in AIRED
               if e['type'] == 'regular' and e['id'] != 13005])]
# A partial order missing a released episode (Ep1).
PARTIAL = [alt_entry(1, n + 1, e['id']) for n, e in
           enumerate([e for e in AIRED if e['type'] == 'regular'][1:])]

LISTS = {
    180: [
        {'id': 1, 'dvd_release': True},
        {'id': 2, 'broadcast_premiere': True,
         'network': {'name': 'BBC Two'}},
        {'id': 3, 'verbatim_order': True},       # exists but is empty
    ],
}
ALT = {'1': DVD, '2': PARTIAL, '3': []}

SHOW = {'id': 180, 'name': 'Firefly', 'premiered': '2002-09-20',
        'status': 'Ended', 'averageRuntime': 64, 'genres': ['Drama'],
        'network': {'name': 'FOX', 'country': {'name': 'United States'}},
        'externals': {'thetvdb': 78874, 'imdb': 'tt0303461'},
        'image': {'medium': 'pm', 'original': 'po'},
        'summary': '<p>Five hundred years in the future.</p>'}


# What TVmaze embeds in every episode record here.
GUESTS = {
    'guestcast': [{'person': {'name': 'Mark Sheppard'},
                   'character': {'name': 'Badger'}}],
    'guestcrew': [{'guestCrewType': 'Writer',
                   'person': {'name': 'Joss Whedon'}},
                  {'guestCrewType': 'Director',
                   'person': {'name': 'Joss Whedon'}}],
}


def stub_client(**override):
    funcs = {
        'show': lambda sid: SHOW if str(sid) == '180' else None,
        'cast': lambda sid: [{'person': {'name': 'Nathan Fillion',
                                         'image': {'original': 'nf'}},
                              'character': {'name': 'Mal'}}],
        'crew': lambda sid: [{'type': 'Creator',
                              'person': {'name': 'Joss Whedon'}},
                             {'type': 'Casting',
                              'person': {'name': 'Amy Britt'}}],
        'images': lambda sid: [],
        'seasons': lambda sid: [{'number': 1, 'image': {'original': 's1'},
                                 'name': '', 'premiereDate': '2002-09-20',
                                 'summary': '<p>Mal and his crew.</p>'}],
        'theme_url': lambda tvdb_id: 'theme-%s' % tvdb_id
        if str(tvdb_id) == '78874' else None,
        'episodes': lambda sid: list(AIRED) if str(sid) == '180' else None,
        'alternate_lists': lambda sid: LISTS.get(int(sid), []),
        'alternate_episodes': lambda lid: ALT.get(str(lid)),
        'episode': lambda eid: dict(
            EP_BY_ID[int(eid)], _embedded={'show': SHOW, **GUESTS})
        if int(eid) in EP_BY_ID else None,
        'search': lambda q: [dict(SHOW, _score=10)],
        'lookup': lambda thetvdb=None, imdb=None: SHOW
        if str(thetvdb) == '78874' or imdb == 'tt0303461' else None,
    }
    funcs.update(override)
    return mock.patch.multiple(tvmaze, **funcs)


# -------------------------------------------------------------------- config

class ConfigTest(unittest.TestCase):
    def test_one_truthy_definition(self):
        for value in ('1', 'true', 'True', 'YES', 'on'):
            self.assertTrue(truthy(value))
        for value in ('0', 'false', '', 'off', None):
            self.assertFalse(truthy(value))

    def test_bad_int_falls_back_instead_of_crashing(self):
        with mock.patch.dict(os.environ, {'X_TEST_INT': 'abc'}), \
                mock.patch('sys.stderr'):
            self.assertEqual(config_mod._int('X_TEST_INT', 7), 7)

    def test_key_is_optional(self):
        self.assertEqual(config_mod.Config.api_key, os.environ.get(
            'TVMAZE_API_KEY', ''))
        with setting(api_user='', api_key=''):
            self.assertFalse(tvmaze.auth_configured())
            self.assertIsNone(tvmaze._auth_tuple())
        with setting(api_user='me', api_key='k'):
            self.assertTrue(tvmaze.auth_configured())


# ------------------------------------------------------------------- mapping

class MappingTest(unittest.TestCase):
    def test_html_is_stripped(self):
        self.assertEqual(
            mapping.clean_html('<p>A <i>ship</i> &amp; crew.</p><p>Two</p>'),
            'A ship & crew.\n\nTwo')
        self.assertEqual(mapping.clean_html(None), '')

    def test_external_ids_from_every_guid_form(self):
        cases = [
            ({'guid': 'tvdb://78874'}, ('thetvdb', '78874')),
            ({'guid': 'com.plexapp.agents.thetvdb://78874?lang=en'},
             ('thetvdb', '78874')),
            ({'guid': 'tv.plex.agents.custom.tvdb://show/show-78874'},
             ('thetvdb', '78874')),
            ({'Guid': [{'id': 'imdb://tt0303461'}]}, ('imdb', 'tt0303461')),
            ({'title': 'Firefly {tvmaze-180}'}, ('tvmaze', '180')),
            ({'title': 'Firefly (2002) {tvdb-78874}'}, ('thetvdb', '78874')),
            ({'filename': '/tv/Firefly {imdb-tt0303461}/x.mkv'},
             ('imdb', 'tt0303461')),
            # HAMA, including its alternate numbering modes.
            ({'guid': 'com.plexapp.agents.hama://tvdb-78874?lang=en'},
             ('thetvdb', '78874')),
            ({'guid': 'com.plexapp.agents.hama://tvdb3-78874'},
             ('thetvdb', '78874')),
            # A bare id with no scheme, as typed into Fix Match.
            ({'guid': 'tvdb-78874'}, ('thetvdb', '78874')),
        ]
        for hints, expected in cases:
            self.assertIn(expected, mapping.external_ids(hints, ID), hints)
        # plex:// carries no outside id; HAMA's anidb ids aren't TheTVDB's.
        for guid in ('plex://show/66472d53', 'com.plexapp.agents.hama://'
                     'anidb-1234'):
            self.assertEqual(mapping.external_ids({'guid': guid}, ID), [])

    def test_own_guid_wins(self):
        hints = {'guid': ID + '://show/show-180', 'title': '{tvdb-1}'}
        self.assertEqual(mapping.external_ids(hints, ID)[0],
                         ('tvmaze', '180'))
        self.assertEqual(mapping.own_guid_id(
            {'guid': ID + '://season/season-180-alt1-2'}, ID), '180')

    def test_clean_title_and_year(self):
        hints = {'title': 'Firefly (2002) {tvmaze-180}'}
        self.assertEqual(mapping.clean_title(hints['title']), 'Firefly')
        self.assertEqual(mapping.hint_year(hints), '2002')

    def test_clean_title_keeps_dots_in_a_real_title(self):
        # Searched as "S H I E L D", TVmaze finds nothing.
        self.assertEqual(
            mapping.clean_title("Marvel's Agents of S.H.I.E.L.D."),
            "Marvel's Agents of S.H.I.E.L.D.")
        self.assertEqual(mapping.clean_title('Mr. Robot (2015)'), 'Mr. Robot')
        # A dotted release name still splits.
        self.assertEqual(
            mapping.clean_title('/tv/The.Office.US.S01E01.720p.mkv'),
            'The Office US 720p')

    def test_images_poster_first_only_poster_and_background(self):
        rows = [
            {'type': 'background', 'main': False, 'resolutions': {
                'original': {'url': 'bg-small', 'width': 10, 'height': 10}}},
            {'type': 'background', 'main': False, 'resolutions': {
                'original': {'url': 'bg-big', 'width': 99, 'height': 99}}},
            {'type': 'typography', 'main': True, 'resolutions': {
                'original': {'url': 'logo'}}},
            {'type': 'banner', 'main': True, 'resolutions': {
                'original': {'url': 'banner'}}},
            {'type': None, 'main': False, 'resolutions': {
                'original': {'url': 'untyped', 'width': 960, 'height': 960}}},
            {'type': 'poster', 'main': True, 'resolutions': {
                'original': {'url': 'poster'}}},
        ]
        got = [(i['type'], i['url']) for i in mapping.images_for({}, rows)]
        # Typography is a flat JPG, not a transparent logo, banners are
        # dropped by Plex, and untyped images could be anything.
        self.assertEqual(got, [('coverPoster', 'poster'),
                               ('background', 'bg-big'),
                               ('background', 'bg-small')])

    def test_people_split_by_job(self):
        cast = [{'person': {'name': 'P%d' % i}} for i in range(5)]
        crew = [{'type': 'Creator', 'person': {'name': 'Joss'}},
                {'type': 'Executive Producer', 'person': {'name': 'Tim'}},
                {'type': 'Producer', 'person': {'name': 'Gareth'}},
                {'type': 'Casting', 'person': {'name': 'Amy'}},
                {'type': 'Associate Producer', 'person': {'name': 'Lisa'}}]
        with setting(max_cast=3):
            out = mapping.people_by_job(cast, crew)
        # The cap is the cast's only; crew never lands in the cast.
        self.assertEqual([r['tag'] for r in out['Role']], ['P0', 'P1', 'P2'])
        self.assertEqual(out['Writer'],
                         [{'tag': 'Joss', 'order': 1, 'role': 'Creator'}])
        self.assertEqual(out['Producer'],
                         [{'tag': 'Tim', 'order': 1,
                           'role': 'Executive Producer'},
                          {'tag': 'Gareth', 'order': 2}])
        # Jobs with no Plex heading are left out.
        self.assertNotIn('Amy', str(out))
        self.assertNotIn('Lisa', str(out))
        with setting(include_crew=False):
            self.assertEqual(sorted(mapping.people_by_job(cast, crew)),
                             ['Role'])
        with setting(include_cast=False):
            self.assertNotIn('Role', mapping.people_by_job(cast, crew))

    def test_guest_crew_and_two_characters(self):
        cast = [{'person': {'name': 'Nathan'}, 'character': {'name': 'Mal'}},
                {'person': {'name': 'Nathan'}, 'character': {'name': 'Twin'}}]
        crew = [{'guestCrewType': 'Writer', 'person': {'name': 'Joss'}},
                {'guestCrewType': 'Director', 'person': {'name': 'Joss'}},
                {'guestCrewType': 'Writer', 'person': {'name': 'Joss'}}]
        out = mapping.people_by_job(cast, crew)
        self.assertEqual(out['Role'], [{'tag': 'Nathan', 'order': 1,
                                        'role': 'Mal / Twin'}])
        self.assertEqual(out['Writer'], [{'tag': 'Joss', 'order': 1}])
        self.assertEqual(out['Director'], [{'tag': 'Joss', 'order': 1}])

    def test_network_and_country(self):
        self.assertEqual(mapping.network_and_country(SHOW),
                         {'Network': [{'tag': 'FOX'}],
                          'Country': [{'tag': 'United States'}]})
        streaming = {'network': None, 'webChannel': {
            'name': 'Apple TV', 'country': None}}
        self.assertEqual(mapping.network_and_country(streaming),
                         {'Network': [{'tag': 'Apple TV'}]})


# ---------------------------------------------------------------------- keys

class KeyTest(unittest.TestCase):
    def test_round_trip(self):
        self.assertEqual(series.parse_key(series.season_key(180, 2, 'alt1')),
                         ('season', '180', 2, 'alt1'))
        self.assertEqual(series.parse_key(series.episode_key(13005, 'alt1')),
                         ('episode', '13005', None, 'alt1'))
        self.assertEqual(series.parse_key('show-180'),
                         ('show', '180', None, 'aired'))

    def test_keys_without_order_are_aired(self):
        self.assertEqual(series.parse_key('season-180-1'),
                         ('season', '180', 1, 'aired'))
        self.assertEqual(series.parse_key('ep-13005'),
                         ('episode', '13005', None, 'aired'))

    def test_bad_keys(self):
        for key in ('season-180', 'show-', 'ep-', 'nonsense', 'season-x-1',
                    'ep-1-dvd'):
            self.assertEqual(series.parse_key(key), series.NO_KEY, key)

    def test_plex_order_ids(self):
        self.assertEqual(series.to_plex_order('aired'), 'tvmazeAiring')
        self.assertEqual(series.to_plex_order('alt12'), 'tvmazeAlt12')
        self.assertEqual(series.from_plex_order('tvmazeAlt12'), 'alt12')
        for other in ('tvdbAiring', 'tmdbAiring', 'tvmazeAiring', 'aired'):
            self.assertEqual(series.from_plex_order(other), 'aired')
        self.assertEqual(series.from_plex_order('tvdbDvd'), 'dvd')
        self.assertIsNone(series.from_plex_order('tvdbAbsolute'))

    def test_list_labels(self):
        self.assertEqual(series.list_label({'dvd_release': True}),
                         ('dvd', 'DVD Release'))
        self.assertEqual(series.list_label(
            {'country_premiere': True, 'network': {'name': 'BBC One'}}),
            ('country', 'Country Premiere (BBC One)'))


# -------------------------------------------------------------------- client

class FakeResp(object):
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        return self._body


class ClientTest(unittest.TestCase):
    def setUp(self):
        tvmaze.cache_clear()
        tvmaze._auth['disabled'] = False
        self.sleep = mock.patch('time.sleep').start()
        self.addCleanup(mock.patch.stopall)

    def session(self, *responses):
        sess = mock.Mock()
        sess.get.side_effect = list(responses)
        mock.patch.object(tvmaze, '_session', return_value=sess).start()
        return sess

    def test_429_is_waited_out_and_not_cached(self):
        sess = self.session(FakeResp(429, headers={'Retry-After': '2'}),
                            FakeResp(200, {'id': 1}))
        self.assertEqual(tvmaze.get_json('shows/1'), {'id': 1})
        self.assertEqual(sess.get.call_count, 2)
        self.sleep.assert_any_call(2.0)

    def test_429_that_never_clears_is_a_failure_not_a_miss(self):
        self.session(*[FakeResp(429)] * 5, FakeResp(200, {'id': 1}))
        with setting(retries=2):
            self.assertIsNone(tvmaze.get_json('shows/1'))
            # Not cached as absent: the next call goes upstream again.
            self.assertEqual(tvmaze.get_json('shows/1'), None)

    def test_404_is_remembered(self):
        sess = self.session(FakeResp(404))
        self.assertIsNone(tvmaze.get_json('shows/9'))
        self.assertIsNone(tvmaze.get_json('shows/9'))
        self.assertEqual(sess.get.call_count, 1)

    def test_bad_optional_credentials_do_not_break_requests(self):
        sess = self.session(FakeResp(401), FakeResp(200, {'id': 1}))
        with setting(api_user='me', api_key='wrong'):
            self.assertEqual(tvmaze.get_json('shows/1'), {'id': 1})
        self.assertEqual(sess.get.call_args_list[0][1]['auth'],
                         ('me', 'wrong'))
        self.assertIsNone(sess.get.call_args_list[1][1]['auth'])

    def test_search_failure_is_none_not_empty(self):
        self.session(*[FakeResp(503)] * 3)
        self.assertIsNone(tvmaze.search('firefly'))

    def test_pacer_limits_calls(self):
        pacer = tvmaze.Pacer()
        times = iter([0.0] * 3 + [0.0, 10.5, 10.5])
        with setting(rate_limit=3, rate_window=10), \
                mock.patch('time.monotonic', side_effect=lambda: next(times)):
            for _ in range(4):
                pacer.wait()
        self.assertTrue(self.sleep.called)


class CacheTest(unittest.TestCase):
    def test_bounded_and_negative_distinct(self):
        cache = cache_core.Cache(max_entries=2)
        for k in 'abc':
            cache.put(k, k)
        self.assertIs(cache.get('a', 60), cache_core.MISSING)
        cache.put('n', cache_core.NEGATIVE)
        self.assertIs(cache.get('n', 60), cache_core.NEGATIVE)


# ------------------------------------------------------------------ provider

class ProviderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = stub_client()
        cls.stub.start()
        from tvmaze_provider import app as app_mod
        cls.client = app_mod.create_app().test_client()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def get(self, path, status=200):
        resp = self.client.get('/tvmaze' + path)
        self.assertEqual(resp.status_code, status, resp.get_json())
        return resp.get_json()

    def items(self, path):
        return self.get(path)['MediaContainer']['Metadata']

    def order_ids(self):
        show = self.items('/library/metadata/show-180')[0]
        return [t['id'] for t in show.get('SeasonType', [])]

    def test_show_lists_orders_aired_first(self):
        self.assertEqual(self.order_ids(),
                         ['tvmazeAiring', 'tvmazeAlt1', 'tvmazeAlt2'])
        show = self.items('/library/metadata/show-180')[0]
        self.assertEqual(show['summary'], 'Five hundred years in the future.')
        self.assertIn({'id': 'tvdb://78874'}, show['Guid'])

    def test_empty_list_never_offered(self):
        self.assertNotIn('tvmazeAlt3', self.order_ids())

    def test_partial_hidden_when_strict(self):
        with setting(full_orders_only=True):
            self.assertEqual(self.order_ids(), ['tvmazeAiring', 'tvmazeAlt1'])

    def test_unaired_and_specials_not_required_when_strict(self):
        # DVD has the unaired three but no specials; still complete.
        with setting(full_orders_only=True):
            self.assertIn('tvmazeAlt1', self.order_ids())

    def test_no_order_is_aired(self):
        seasons = self.items('/library/metadata/show-180/children')
        self.assertTrue(all('-aired-' in s['ratingKey'] for s in seasons))

    def test_both_parameter_spellings_switch_order(self):
        for name in ('episodeOrder', 'episodeOrdering'):
            seasons = self.items('/library/metadata/show-180/children?%s='
                                 'tvmazeAlt1' % name)
            self.assertEqual(seasons[0]['ratingKey'], 'season-180-alt1-1')

    def test_order_survives_down_the_tree(self):
        eps = self.items('/library/metadata/season-180-alt1-1/children')
        self.assertEqual(eps[0]['title'], 'Serenity')
        self.assertEqual(eps[0]['ratingKey'], 'ep-13005-alt1')
        self.assertEqual(eps[0]['parentRatingKey'], 'season-180-alt1-1')

    def test_single_episode_renumbered_for_its_order(self):
        aired = self.items('/library/metadata/ep-13005-aired')[0]
        dvd = self.items('/library/metadata/ep-13005-alt1')[0]
        self.assertEqual((aired['parentIndex'], aired['index']), (1, 11))
        self.assertEqual((dvd['parentIndex'], dvd['index']), (1, 1))
        self.assertEqual(dvd['summary'], 'Serenity & more')

    def test_order_show_lacks_returns_no_seasons(self):
        data = self.get('/library/metadata/show-180/children?episodeOrder='
                        'tvdbAbsolute')
        self.assertEqual(data['MediaContainer']['Metadata'], [])

    def test_other_providers_orders_carry_over(self):
        seasons = self.items('/library/metadata/show-180/children?'
                             'episodeOrder=tvdbDvd')
        self.assertEqual(seasons[0]['ratingKey'], 'season-180-alt1-1')
        seasons = self.items('/library/metadata/show-180/children?'
                             'episodeOrder=tvdbAiring')
        self.assertEqual(seasons[-1]['ratingKey'], 'season-180-aired-1')

    def test_specials_in_season_zero(self):
        seasons = self.items('/library/metadata/show-180/children')
        self.assertEqual([s['index'] for s in seasons], [0, 1])
        specials = self.items('/library/metadata/season-180-aired-0/children')
        self.assertEqual([e['title'] for e in specials],
                         ['Done the Impossible'])
        with setting(insignificant_specials=True):
            specials = self.items(
                '/library/metadata/season-180-aired-0/children')
            # Air-date order: the 2002 recap first.
            self.assertEqual([e['title'] for e in specials],
                             ['Recap', 'Done the Impossible'])
        with setting(include_specials=False):
            seasons = self.items('/library/metadata/show-180/children')
            self.assertEqual([s['index'] for s in seasons], [1])

    def test_upstream_failure_is_never_an_empty_200(self):
        with mock.patch.object(tvmaze, 'episodes', lambda sid: None):
            self.get('/library/metadata/show-180/children', 503)
            self.get('/library/metadata/season-180-aired-1/children', 503)
            self.get('/library/metadata/show-180/grandchildren', 503)

    def test_failed_search_is_503_not_no_match(self):
        with mock.patch.object(tvmaze, 'search', lambda q: None):
            resp = self.client.post('/tvmaze/library/metadata/matches',
                                    json={'type': 2, 'title': 'Firefly'})
            self.assertEqual(resp.status_code, 503)

    def test_season_match_honours_order_and_includes_children(self):
        resp = self.client.post('/tvmaze/library/metadata/matches', json={
            'type': 3, 'parentGuid': ID + '://show/show-180', 'index': 1,
            'includeChildren': 1, 'episodeOrder': 'tvmazeAlt1'})
        season = resp.get_json()['MediaContainer']['Metadata'][0]
        self.assertEqual(season['ratingKey'], 'season-180-alt1-1')
        self.assertIsInstance(season['Children'], dict)
        self.assertEqual(season['Children']['Metadata'][0]['title'],
                         'Serenity')

    def test_match_by_legacy_tvdb_guid(self):
        resp = self.client.post('/tvmaze/library/metadata/matches', json={
            'type': 2, 'title': 'Something Else',
            'guid': 'com.plexapp.agents.thetvdb://78874?lang=en'})
        show = resp.get_json()['MediaContainer']['Metadata'][0]
        self.assertEqual((show['ratingKey'], show['score']), ('show-180', 100))

    # Season matches whose show id can't be read (TheTVDB-Provider #16).

    def season_match(self, body, rows, status=200):
        """POST a season match with search stubbed. Returns
        (season ratingKey or None, episode count, queries searched)."""
        searched = []

        def fake_search(query):
            searched.append(query)
            return None if rows is None else [dict(r) for r in rows]
        with mock.patch.object(tvmaze, 'search', fake_search):
            resp = self.client.post(
                '/tvmaze/library/metadata/matches',
                json=dict({'type': 3, 'index': 1, 'includeChildren': 1},
                          **body))
        self.assertEqual(resp.status_code, status)
        if status != 200:
            return None, 0, searched
        items = resp.get_json()['MediaContainer']['Metadata']
        if not items:
            return None, 0, searched
        kids = (items[0].get('Children') or {}).get('Metadata', [])
        return items[0]['ratingKey'], len(kids), searched

    FIREFLY_ROWS = [
        # A different show first, as a fuzzy search ranks it: the name
        # that matches the title must still win.
        {'id': 500, 'name': 'Firefly Lane', 'premiered': '2021-02-03'},
        {'id': 180, 'name': 'Firefly', 'premiered': '2002-09-20'},
    ]

    def test_season_with_plex_parent_guid_found_by_title(self):
        # A library that was on Plex's own agent: the parent is a plex://
        # id, which used to mean no match and a season of placeholders.
        key, episodes, searched = self.season_match(
            {'parentGuid': 'plex://show/66472d53d2b7492ad1c5101a',
             'parentTitle': 'Firefly'}, self.FIREFLY_ROWS)
        self.assertEqual(key, 'season-180-aired-1')
        self.assertEqual(episodes, 14)
        self.assertEqual(searched, ['Firefly'])

    def test_season_with_only_a_file_path_uses_the_show_folder(self):
        key, _, searched = self.season_match(
            {'filename': 'TV\\Firefly (2002)\\Season 1\\'
                         'Firefly - S01E01 - Serenity.mkv'},
            self.FIREFLY_ROWS)
        self.assertEqual(key, 'season-180-aired-1')
        self.assertEqual(searched, ['Firefly'])
        self.assertEqual(series.show_folder('Firefly/Firefly S01E01.mkv'),
                         'Firefly')

    def test_season_title_search_ignores_punctuation(self):
        rows = [{'id': 500, 'name': 'Something Else'},
                {'id': 180, 'name': 'Harry Potter: Wizards of Baking'}]
        key, _, _ = self.season_match(
            {'parentTitle': 'Harry Potter - Wizards of Baking'}, rows)
        self.assertEqual(key, 'season-180-aired-1')

    def test_season_title_search_prefers_the_folder_year(self):
        # TVmaze search takes no year, so two shows with one name are told
        # apart by premiere year.
        rows = [{'id': 999, 'name': 'Firefly', 'premiered': '1990-01-01'},
                {'id': 180, 'name': 'Firefly', 'premiered': '2002-09-20'}]
        key, _, _ = self.season_match(
            {'filename': '/tv/Firefly (2002)/Season 1/x.mkv'}, rows)
        self.assertEqual(key, 'season-180-aired-1')

    def test_season_with_an_id_does_not_search(self):
        for guid in ('tvdb-78874', 'tvdb://78874',
                     'com.plexapp.agents.hama://tvdb2-78874'):
            key, _, searched = self.season_match(
                {'parentGuid': guid, 'parentTitle': 'Firefly'},
                self.FIREFLY_ROWS)
            self.assertEqual(key, 'season-180-aired-1', guid)
            self.assertEqual(searched, [], guid)

    def test_season_with_nothing_to_go_on_is_no_match(self):
        key, _, searched = self.season_match(
            {'parentGuid': 'plex://show/abc'}, self.FIREFLY_ROWS)
        self.assertIsNone(key)
        self.assertEqual(searched, [])

    def test_season_title_search_failing_is_503_not_no_match(self):
        # No match would leave placeholders for good; a 503 Plex retries.
        self.season_match({'parentTitle': 'Firefly'}, None, status=503)

    def test_paging_reads_query_parameters(self):
        page = self.get('/library/metadata/season-180-aired-1/children?'
                        'X-Plex-Container-Start=2&X-Plex-Container-Size=3')
        mc = page['MediaContainer']
        self.assertEqual((mc['offset'], mc['size'], mc['totalSize']),
                         (2, 3, 14))
        self.assertEqual(mc['Metadata'][0]['index'], 3)

    def test_show_children_inline_are_an_object(self):
        show = self.items('/library/metadata/show-180?includeChildren=1')[0]
        self.assertIsInstance(show['Children'], dict)
        self.assertEqual(show['Children']['size'], 2)

    def test_images_always_a_container(self):
        data = self.get('/library/metadata/show-999/images')
        self.assertEqual(data['MediaContainer']['Image'], [])
        self.get('/library/metadata/bogus/images', 404)

    def test_unknown_show_is_404(self):
        self.get('/library/metadata/show-999', 404)
        self.get('/library/metadata/show-999/children', 404)

    def test_orders_endpoint(self):
        resp = self.client.get('/orders?show=180')
        data = resp.get_json()
        self.assertEqual([o['id'] for o in data['orders']],
                         ['tvmazeAiring', 'tvmazeAlt1', 'tvmazeAlt2'])
        self.assertEqual(self.client.get('/orders').status_code, 400)

    def test_health_never_shows_credentials(self):
        with setting(api_user='someone', api_key='secret-key'):
            body = self.client.get('/health').get_data(as_text=True)
        self.assertNotIn('secret-key', body)
        self.assertNotIn('someone', body)

    # ---- 1.2.0: theme, network, crew, season details, episode people

    def test_show_theme_network_country_and_crew(self):
        show = self.items('/library/metadata/show-180')[0]
        self.assertEqual(show['theme'], 'theme-78874')
        self.assertEqual(show['Network'], [{'tag': 'FOX'}])
        self.assertEqual(show['Country'], [{'tag': 'United States'}])
        self.assertEqual(show['Writer'], [{'tag': 'Joss Whedon',
                                           'order': 1, 'role': 'Creator'}])
        self.assertEqual([r['tag'] for r in show['Role']],
                         ['Nathan Fillion'])
        self.assertNotIn('Amy Britt', str(show))

    def test_no_theme_switch(self):
        with setting(theme_music=False), \
                mock.patch.object(tvmaze, 'theme_url',
                                  wraps=lambda tvdb_id: None):
            show = self.items('/library/metadata/show-180')[0]
        self.assertNotIn('theme', show)

    def test_season_details_in_aired_order_only(self):
        season = self.items('/library/metadata/season-180-aired-1')[0]
        self.assertEqual(season['title'], 'Season 1')
        self.assertEqual(season['summary'], 'Mal and his crew.')
        self.assertEqual(season['originallyAvailableAt'], '2002-09-20')
        self.assertEqual(season['year'], 2002)
        self.assertEqual(season['thumb'], 's1')
        alt = self.items('/library/metadata/season-180-alt1-1')[0]
        for field in ('summary', 'originallyAvailableAt', 'thumb'):
            self.assertNotIn(field, alt)
        children = self.items('/library/metadata/show-180/children')
        one = [c for c in children if c['index'] == 1][0]
        self.assertEqual(one['summary'], 'Mal and his crew.')

    def test_named_season_keeps_its_name(self):
        named = [{'number': 1, 'name': 'Book One: Water', 'summary': '',
                  'premiereDate': None, 'image': None}]
        with mock.patch.object(tvmaze, 'seasons', lambda sid: named):
            season = self.items('/library/metadata/season-180-aired-1')[0]
        self.assertEqual(season['title'], 'Book One: Water')
        self.assertNotIn('summary', season)
        self.assertNotIn('originallyAvailableAt', season)

    def test_single_episode_has_guests(self):
        ep = self.items('/library/metadata/ep-13005-aired')[0]
        self.assertEqual(ep['Role'], [{'tag': 'Mark Sheppard', 'order': 1,
                                       'role': 'Badger'}])
        self.assertEqual(ep['Writer'], [{'tag': 'Joss Whedon', 'order': 1}])
        self.assertEqual(ep['Director'],
                         [{'tag': 'Joss Whedon', 'order': 1}])

    def test_episode_lists_get_guests_only_when_asked(self):
        path = '/library/metadata/season-180-aired-1/children'
        calls = []

        def counted(eid):
            calls.append(eid)
            return dict(EP_BY_ID[int(eid)], _embedded=dict(GUESTS))

        with mock.patch.object(tvmaze, 'episode', counted):
            plain = self.items(path)
            self.assertNotIn('Role', plain[0])
            self.assertEqual(calls, [])
            with setting(episode_people=True):
                rich = self.items(path)
        self.assertEqual(rich[0]['Role'][0]['tag'], 'Mark Sheppard')
        self.assertEqual(len(calls), len(rich))

    def test_failed_episode_people_call_never_fails_the_list(self):
        path = '/library/metadata/season-180-aired-1/children'
        with mock.patch.object(tvmaze, 'episode', lambda eid: None), \
                setting(episode_people=True):
            items = self.items(path)
        self.assertTrue(items)
        self.assertNotIn('Role', items[0])


class ThemeTest(unittest.TestCase):
    def setUp(self):
        tvmaze.cache_clear()
        self.sess = mock.Mock()
        patcher = mock.patch.object(tvmaze, '_session',
                                    return_value=self.sess)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Off by default since 1.2.1; these are about the checks.
        on = mock.patch.object(config, 'theme_music', True)
        on.start()
        self.addCleanup(on.stop)

    def test_off_by_default(self):
        # tvthemes.plexapp.com answers a Cloudflare block page (1.2.1).
        self.assertIs(config_mod.Config.theme_music, False)
        with setting(theme_music=False):
            self.assertIsNone(tvmaze.theme_url(78874))
        self.sess.head.assert_not_called()

    def test_block_page_is_no_theme_and_pauses_the_checks(self):
        # As seen from the Optiplex on 2026-12-10: 403, text/html.
        self.sess.head.return_value = FakeResp(
            403, headers={'Content-Type': 'text/html; charset=UTF-8'})
        with self.assertLogs('tvmaze_provider.tvmaze', 'WARNING') as logs:
            self.assertIsNone(tvmaze.theme_url(78874))
            self.assertIsNone(tvmaze.theme_url(81189))
            self.assertIsNone(tvmaze.theme_url(78874))
        # One refused request, not one per show, and one warning.
        self.assertEqual(self.sess.head.call_count, 1)
        self.assertEqual(len(logs.output), 1)
        self.assertIn('HTTP 403', logs.output[0])

    def test_html_answered_with_200_is_not_a_theme(self):
        self.sess.head.return_value = FakeResp(
            200, headers={'Content-Type': 'text/html'})
        with self.assertLogs('tvmaze_provider.tvmaze', 'WARNING'):
            self.assertIsNone(tvmaze.theme_url(78874))
        # Not remembered as "this show has a theme".
        self.assertNotIn(('theme', 'https://tvthemes.plexapp.com/78874.mp3'),
                         tvmaze._cache._data)

    def test_checks_resume_after_the_pause(self):
        self.sess.head.return_value = FakeResp(403)
        with self.assertLogs('tvmaze_provider.tvmaze', 'WARNING'):
            tvmaze.theme_url(78874)
        tvmaze._theme_down['until'] = 0.0
        self.sess.head.return_value = FakeResp(
            200, headers={'Content-Type': 'audio/mpeg'})
        self.assertEqual(tvmaze.theme_url(78874),
                         'https://tvthemes.plexapp.com/78874.mp3')

    def test_found_is_remembered(self):
        self.sess.head.return_value = FakeResp(200)
        url = 'https://tvthemes.plexapp.com/78874.mp3'
        self.assertEqual(tvmaze.theme_url(78874), url)
        self.assertEqual(tvmaze.theme_url(78874), url)
        self.assertEqual(self.sess.head.call_count, 1)

    def test_missing_is_remembered(self):
        self.sess.head.return_value = FakeResp(404)
        self.assertIsNone(tvmaze.theme_url(1))
        self.assertIsNone(tvmaze.theme_url(1))
        self.assertEqual(self.sess.head.call_count, 1)

    def test_error_is_not_remembered(self):
        import requests
        self.sess.head.side_effect = requests.ConnectionError('down')
        self.assertIsNone(tvmaze.theme_url(2))
        self.assertIsNone(tvmaze.theme_url(2))
        self.assertEqual(self.sess.head.call_count, 2)

    def test_no_id_or_switched_off_asks_nothing(self):
        self.assertIsNone(tvmaze.theme_url(''))
        with setting(theme_music=False):
            self.assertIsNone(tvmaze.theme_url(78874))
        self.sess.head.assert_not_called()


# ------------------------------------------------------------------ fanart.tv

# fanart.tv's record for Firefly, trimmed.
FANART = {
    'tvposter': [{'url': 'fa-poster-de', 'lang': 'de', 'likes': '9'},
                 {'url': 'fa-poster-en', 'lang': 'en', 'likes': '1'}],
    'showbackground': [{'url': 'fa-bg-en', 'lang': 'en', 'likes': '5'},
                       {'url': 'fa-bg-00', 'lang': '', 'likes': '0'}],
    'hdtvlogo': [{'url': 'fa-logo', 'lang': 'en', 'likes': '3'}],
    'clearlogo': [{'url': 'fa-logo-old', 'lang': 'en', 'likes': '1'}],
    'tvsquare': [{'url': 'fa-square', 'lang': '00', 'likes': '0'}],
    'seasonposter': [{'url': 'fa-s1', 'lang': 'en', 'season': '1'},
                     {'url': 'fa-s2', 'lang': 'en', 'season': '2'}],
    'tvbanner': [{'url': 'fa-banner', 'lang': 'en'}],
}


class FanartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = stub_client()
        cls.stub.start()
        from tvmaze_provider import app as app_mod
        cls.client = app_mod.create_app().test_client()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def setUp(self):
        fanart._cache.clear()
        fanart._down_until[0] = 0.0
        # Only this patch: stopall would also stop the class's TVmaze stub.
        patcher = mock.patch.object(fanart, '_fetch', return_value=FANART)
        self.fetch = patcher.start()
        self.addCleanup(patcher.stop)

    def art(self, key):
        resp = self.client.get('/tvmaze/library/metadata/%s/images' % key)
        self.assertEqual(resp.status_code, 200)
        return [(i['type'], i['url'])
                for i in resp.get_json()['MediaContainer']['Image']]

    def test_no_key_adds_nothing_and_asks_nothing(self):
        with setting(fanart_api_key=''):
            self.assertEqual(self.art('show-180'), [('coverPoster', 'po')])
        self.fetch.assert_not_called()

    def test_show_art_after_tvmaze_with_logo_and_square(self):
        with setting(fanart_api_key='k'):
            got = self.art('show-180')
        # TVmaze's poster stays first, so it stays the default. English
        # before German, textless backgrounds first, both logo kinds, the
        # square art, and no banner.
        self.assertEqual(got, [
            ('coverPoster', 'po'),
            ('coverPoster', 'fa-poster-en'),
            ('background', 'fa-bg-00'), ('background', 'fa-bg-en'),
            ('clearLogo', 'fa-logo'), ('clearLogo', 'fa-logo-old'),
            ('backgroundSquare', 'fa-square')])
        self.fetch.assert_called_once_with('tv/78874')

    def test_show_metadata_carries_the_art_too(self):
        with setting(fanart_api_key='k'):
            resp = self.client.get('/tvmaze/library/metadata/show-180')
        show = resp.get_json()['MediaContainer']['Metadata'][0]
        types = [i['type'] for i in show['Image']]
        self.assertIn('clearLogo', types)
        self.assertIn('backgroundSquare', types)
        self.assertEqual(show['thumb'], 'po')

    def test_season_art_in_aired_order_only(self):
        with setting(fanart_api_key='k'):
            self.assertEqual(self.art('season-180-aired-1'),
                             [('coverPoster', 's1'),
                              ('coverPoster', 'fa-s1')])
            # fanart.tv numbers seasons by aired order; in another order
            # its season 1 art could belong to a different season.
            self.assertEqual(self.art('season-180-alt1-1'), [])

    def test_fanart_down_is_fast_and_remembered(self):
        self.fetch.return_value = None
        with setting(fanart_api_key='k'):
            self.assertEqual(self.art('show-180'), [('coverPoster', 'po')])
            self.assertEqual(self.art('show-180'), [('coverPoster', 'po')])
        self.assertEqual(self.fetch.call_count, 1)

    def test_fanart_miss_is_cached(self):
        self.fetch.return_value = {}
        with setting(fanart_api_key='k'):
            self.art('show-180')
            self.art('show-180')
        self.assertEqual(self.fetch.call_count, 1)

    def test_health_never_shows_the_fanart_key(self):
        with setting(fanart_api_key='fanart-secret',
                     fanart_client_key='client-secret'):
            body = self.client.get('/health').get_data(as_text=True)
        self.assertNotIn('fanart-secret', body)
        self.assertNotIn('client-secret', body)
        self.assertIn('"enabled":true', body.replace(' ', ''))


class FanartClientTest(unittest.TestCase):
    def setUp(self):
        self.sleep = mock.patch('time.sleep').start()
        self.addCleanup(mock.patch.stopall)

    def session(self, *responses):
        sess = mock.Mock()
        sess.get.side_effect = list(responses)
        mock.patch.object(fanart, '_session', sess).start()
        return sess

    def test_one_retry_at_most(self):
        sess = self.session(*[FakeResp(503)] * 5)
        with setting(fanart_api_key='k'):
            self.assertIsNone(fanart._fetch('tv/1'))
        self.assertEqual(sess.get.call_count, 2)

    def test_404_is_nothing_not_an_error(self):
        self.session(FakeResp(404))
        with setting(fanart_api_key='k'):
            self.assertEqual(fanart._fetch('tv/1'), {})

    def test_key_sent_as_header(self):
        sess = self.session(FakeResp(200, {'name': 'x'}))
        with setting(fanart_api_key='k', fanart_client_key='c'):
            self.assertEqual(fanart._fetch('tv/1'), {'name': 'x'})
        headers = sess.get.call_args[1]['headers']
        self.assertEqual((headers['api-key'], headers['client-key']),
                         ('k', 'c'))


# ------------------------------------------- 1.2.1: matching (TheTVDB #16)

def row(sid, name, year, country=None, web=False):
    """A TVmaze search row, as /search/shows answers (show part only)."""
    out = {'id': sid, 'name': name,
           'premiered': '%s-01-01' % year if year else None}
    if country is not None:
        place = {'name': country, 'country': {'code': country}}
        out['webChannel' if web else 'network'] = place
    return out


# Real TVmaze answers, trimmed, as searched on 2026-12-10.
RAYEARTH = [row(94494, 'Magic Knight Rayearth', 2026, 'JP'),
            row(26374, 'Magic Knight Rayearth', 1994, 'JP')]
DOCTOR_WHO = [row(210, 'Doctor Who', 2005, 'GB'),
              row(72724, 'Doctor Who', 2023, 'GB'),
              row(766, 'Doctor Who', 1963, 'GB'),
              row(26765, 'Doctor Who: Dreamland', 2009, 'GB'),
              row(8430, 'Doctor Who Confidential', 2005, 'GB')]
THE_OFFICE = [row(526, 'The Office', 2005, 'US'),
              row(1292, 'The Office', 2001, 'GB'),
              row(69044, 'The Office', 2024),
              row(57704, 'The Office', 2019, 'IN'),
              row(57168, 'The Office', 1995, 'US'),
              row(80108, 'The Office Movers', 2024, 'CA')]
SHAMELESS = [row(746, 'Shameless', 2004, 'GB'),
             row(150, 'Shameless', 2011, 'US')]
NINETEEN23 = [row(60550, '1923', 2022, 'US', web=True),
              row(28551, '1993', 2017, 'IT'),
              row(18604, '1943', 2009, 'UA')]
TITAN = [row(919, 'Attack on Titan', 2013, 'JP'),
         row(19225, 'Attack on Titan: Smoke Signal of Fight Back', 2015,
             'JP')]
TITAN_AKAS = {'919': [{'name': 'Shingeki no Kyojin'},
                      {'name': '進撃の巨人'}],
              '19225': [{'name': 'Shingeki no Kyojin: Hangeki no Noroshi'}]}
SHOGUN = [row(37336, 'Shōgun', 2024, 'US'), row(10460, 'Shōgun', 1980, 'US'),
          row(74033, 'Abarenbô Shôgun', 1978, 'JP')]


class MatchingTest(unittest.TestCase):
    def test_names_in_any_script_are_not_all_the_same(self):
        c = matching.comparable
        # 1.2.0 reduced both to '' and so called them equal.
        self.assertNotEqual(c('魔法騎士レイアース'), c('進撃の巨人'))
        self.assertEqual(c('進撃の巨人'), '進撃の巨人')
        self.assertEqual(c('Harry Potter: Wizards of Baking'),
                         c('harry potter - wizards of baking'))
        self.assertEqual(c(None), '')

    def test_accents_and_the_times_sign(self):
        c = matching.comparable
        self.assertEqual(c('Shōgun'), c('Shogun'))
        self.assertEqual(c('Pokémon'), c('POKEMON'))
        self.assertEqual(c('Spy×Family'), c('Spy x Family'))
        # Kana keep their marks: ガ is not カ.
        self.assertNotEqual(c('ガ'), c('カ'))

    def test_trailing_year_and_country_tags(self):
        s = matching.strip_known
        self.assertEqual(s('Shameless (US)'), ('Shameless', None, 'US'))
        self.assertEqual(s('Shameless (US) (2011)'),
                         ('Shameless', '2011', 'US'))
        self.assertEqual(s('The Office (UK)'), ('The Office', None, 'GB'))
        self.assertEqual(s('Doctor Who [2005]'), ('Doctor Who', '2005', None))
        # Other brackets are part of the name, and a title isn't a tag.
        self.assertEqual(s('Prison Break (Proof of Innocence)'),
                         ('Prison Break (Proof of Innocence)', None, None))
        self.assertEqual(s('(2005)'), ('(2005)', None, None))
        self.assertEqual(s('1923'), ('1923', None, None))
        self.assertIn('doctorwho', matching.name_forms('Doctor Who (2005)'))
        self.assertNotIn('prisonbreak',
                         matching.name_forms('Prison Break (Proof of '
                                             'Innocence)'))

    def pick(self, rows, title, year=None, country=None, akas=None):
        asked = []

        def akas_of(sid):
            asked.append(sid)
            return (akas or {}).get(sid, [])
        got = matching.pick(rows, matching.name_forms(title), year,
                            country, akas_of)
        return got, asked

    def test_year_picks_between_same_names(self):
        self.assertEqual(self.pick(RAYEARTH, 'Magic Knight Rayearth',
                                   '1994')[0], '26374')
        self.assertEqual(self.pick(RAYEARTH, 'Magic Knight Rayearth',
                                   '2026')[0], '94494')
        self.assertEqual(self.pick(DOCTOR_WHO, 'Doctor Who', '1963')[0],
                         '766')
        self.assertEqual(self.pick(DOCTOR_WHO, 'Doctor Who', '2023')[0],
                         '72724')

    def test_same_names_without_a_year_are_no_match(self):
        # 1.2.0 took the first: the 2026 remake, the 2005 Doctor Who.
        self.assertIsNone(self.pick(RAYEARTH, 'Magic Knight Rayearth')[0])
        self.assertIsNone(self.pick(DOCTOR_WHO, 'Doctor Who')[0])

    def test_a_year_off_by_one_is_allowed_further_is_not(self):
        rows = [row(180, 'Firefly', 2002, 'US'),
                row(41101, 'Firefly Lane', 2021, 'US')]
        self.assertEqual(self.pick(rows, 'Firefly', '2003')[0], '180')
        self.assertEqual(self.pick(rows, 'Firefly', '2001')[0], '180')
        # A remake TVmaze doesn't have yet is not the old show.
        self.assertIsNone(self.pick(rows, 'Firefly', '2030')[0])

    def test_off_by_one_between_two_is_no_match(self):
        rows = [row(1, 'Twin', 2010), row(2, 'Twin', 2012)]
        self.assertIsNone(self.pick(rows, 'Twin', '2011')[0])

    def test_no_row_with_the_name_is_no_match(self):
        # 1.2.0 took TVmaze's first row whatever its name.
        rows = [row(41101, 'Firefly Lane', 2021, 'US'),
                row(91069, 'Firefly Wedding', 2026)]
        self.assertEqual(self.pick(rows, 'Firefly'), (None, ['41101',
                                                             '91069']))

    def test_country_tag_rules_out_another_country(self):
        self.assertEqual(self.pick(SHAMELESS, 'Shameless', None, 'US')[0],
                         '150')
        self.assertEqual(self.pick(SHAMELESS, 'Shameless', None, 'GB')[0],
                         '746')
        self.assertEqual(self.pick(THE_OFFICE, 'The Office', '2005', 'US')[0],
                         '526')
        self.assertEqual(self.pick(THE_OFFICE, 'The Office', '2001', 'GB')[0],
                         '1292')
        # The US has two, and a show with no country stays in: no guess.
        self.assertIsNone(self.pick(THE_OFFICE, 'The Office', None, 'US')[0])

    def test_a_title_that_is_a_number(self):
        self.assertEqual(self.pick(NINETEEN23, '1923')[0], '60550')

    def test_other_names_only_when_no_row_has_the_name(self):
        got, asked = self.pick(TITAN, '進撃の巨人', akas=TITAN_AKAS)
        self.assertEqual(got, '919')
        self.assertEqual(asked, ['919', '19225'])
        got, asked = self.pick(DOCTOR_WHO, 'Doctor Who', '2005')
        self.assertEqual((got, asked), ('210', []))

    def test_other_names_are_fetched_for_the_top_rows_only(self):
        rows = [row(i, 'Other %d' % i, 2000) for i in range(1, 12)]
        got, asked = self.pick(rows, 'Nothing Like It')
        self.assertIsNone(got)
        self.assertEqual(len(asked), matching.AKA_ROWS)

    def test_own_name_beats_another_name(self):
        rows = [row(5, 'Luciole', 2002, 'FR'), row(180, 'Firefly', 2002)]
        akas = {'5': [{'name': 'Firefly'}]}
        # Without the year both have the name; the one it belongs to wins.
        named = matching.pick(rows, {'firefly'}, None, None,
                              lambda sid: akas.get(sid, []))
        self.assertEqual(named, '180')

    def test_accented_names_match(self):
        self.assertEqual(self.pick(SHOGUN, 'Shogun', '2024')[0], '37336')
        self.assertEqual(self.pick(SHOGUN, 'Shogun', '1980')[0], '10460')
        self.assertEqual(self.pick([row(59698, 'Spy×Family', 2022, 'JP')],
                                   'Spy x Family')[0], '59698')

    def test_show_match_ranking(self):
        r = matching.rank
        ids = [s['id'] for s in r(DOCTOR_WHO, {'doctorwho'}, '2005')]
        # The name first, then the year: the 2023 Doctor Who above
        # Doctor Who Confidential (2005), which 1.2.0 put second.
        self.assertEqual(ids[:4], [210, 72724, 766, 8430])
        ids = [s['id'] for s in r(THE_OFFICE, {'theoffice'}, None, 'GB')]
        self.assertEqual(ids[0], 1292)
        ids = [s['id'] for s in r(THE_OFFICE, {'theoffice'}, None, 'US')]
        self.assertEqual(ids[:2], [526, 57168])
        self.assertEqual(ids[-1], 80108)


class TitleYearTest(unittest.TestCase):
    def test_country_tag_comes_off_the_search(self):
        # TVmaze answers [] for "Shameless (US)" and "House of Cards (US)".
        self.assertEqual(mapping.clean_title('Shameless (US)'), 'Shameless')
        self.assertEqual(mapping.clean_title('House of Cards (US) (2013)'),
                         'House of Cards')
        self.assertEqual(mapping.clean_title('The Office (UK)'),
                         'The Office')
        self.assertEqual(mapping.clean_title('Doctor Who [2005]'),
                         'Doctor Who')
        # Only a trailing uppercase tag.
        self.assertEqual(mapping.clean_title('Prison Break (Proof of '
                                             'Innocence)'),
                         'Prison Break (Proof of Innocence)')
        self.assertEqual(mapping.clean_title('(US)'), '(US)')

    def test_bare_number_in_a_title_is_not_a_year(self):
        self.assertIsNone(mapping.hint_year({'title': '1923'}))
        self.assertIsNone(mapping.hint_year({'title': '2001 Nights'}))
        self.assertEqual(mapping.hint_year({'title': '1923 (2022)'}), '2022')
        self.assertEqual(mapping.hint_year({'title': 'Firefly',
                                            'year': 2002}), '2002')

    def test_release_name_year_still_counts(self):
        self.assertEqual(mapping.hint_year(
            {'filename': '/tv/Firefly.2002.S01E01.mkv'}), '2002')
        self.assertEqual(mapping.hint_year(
            {'filename': '/tv/Firefly (2002)/Season 1/x.mkv'}), '2002')
        self.assertIsNone(mapping.hint_year(
            {'filename': '/tv/1923/Season 1/1923 - S01E01.mkv'}))
        self.assertIsNone(mapping.hint_year(
            {'filename': '/tv/1923.S01E01.mkv'}))


class SeasonTitleMatchTest(unittest.TestCase):
    """Season matches found by title, through the provider (TheTVDB #16)."""

    @classmethod
    def setUpClass(cls):
        cls.stub = stub_client()
        cls.stub.start()
        from tvmaze_provider import app as app_mod
        cls.client = app_mod.create_app().test_client()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def match(self, body, rows, akas=None, status=200):
        """-> (show id the season went to, or None; searches; akas asked)."""
        searched, asked = [], []

        def fake_search(query):
            searched.append(query)
            return None if rows is None else [dict(r) for r in rows]

        def fake_akas(sid):
            asked.append(str(sid))
            return (akas or {}).get(str(sid), [])

        def fake_show(sid):
            for r in rows or []:
                if str(r['id']) == str(sid):
                    return dict(SHOW, id=r['id'], name=r['name'])
            return None

        def fake_episodes(sid):
            return [dict(e, _links={}) for e in AIRED]
        with mock.patch.multiple(tvmaze, search=fake_search, akas=fake_akas,
                                 show=fake_show, episodes=fake_episodes,
                                 alternate_lists=lambda sid: []):
            resp = self.client.post(
                '/tvmaze/library/metadata/matches',
                json=dict({'type': 3, 'index': 1, 'includeChildren': 1},
                          **body))
        self.assertEqual(resp.status_code, status)
        if status != 200:
            return None, searched, asked
        items = resp.get_json()['MediaContainer']['Metadata']
        found = items[0]['parentRatingKey'][len('show-'):] if items else None
        return found, searched, asked

    PLEX = {'parentGuid': 'plex://show/5d9c086c46115600200aa2fe'}

    def test_rayearth_goes_to_the_series_of_its_year(self):
        # Live 2026-12-10: 1.2.0 sent this to the 2026 remake (94494).
        got = self.match(dict(self.PLEX, parentTitle='Magic Knight Rayearth',
                              parentYear=1994), RAYEARTH)
        self.assertEqual(got[0], '26374')
        got = self.match(dict(self.PLEX, parentTitle='Magic Knight Rayearth',
                              parentYear=2026), RAYEARTH)
        self.assertEqual(got[0], '94494')

    def test_doctor_who_1963(self):
        # Live 2026-12-10: 1.2.0 sent this to the 2005 series (210).
        got = self.match(dict(self.PLEX, parentTitle='Doctor Who',
                              parentYear=1963), DOCTOR_WHO)
        self.assertEqual(got[0], '766')

    def test_same_name_and_no_year_is_left_unmatched(self):
        got = self.match(dict(self.PLEX, parentTitle='Doctor Who'),
                         DOCTOR_WHO)
        self.assertIsNone(got[0])

    def test_the_seasons_own_year_is_not_the_shows(self):
        # `year` on a season can be the season's; only parentYear is the
        # show's. Season 5 of the 2005 Doctor Who is from 2010.
        got = self.match(dict(self.PLEX, parentTitle='Doctor Who',
                              year=2010, parentYear=2005), DOCTOR_WHO)
        self.assertEqual(got[0], '210')
        got = self.match(dict(self.PLEX, parentTitle='Doctor Who',
                              year=2005), DOCTOR_WHO)
        self.assertIsNone(got[0])

    def test_folder_year_in_brackets(self):
        got = self.match({'filename': 'TV\\Magic Knight Rayearth (2026)\\'
                          'Season 1\\Magic Knight Rayearth (2026) - S01E09.mkv'},
                         RAYEARTH)
        self.assertEqual(got[:2], ('94494', ['Magic Knight Rayearth']))

    def test_country_tag_in_the_title(self):
        # Live: TVmaze answers [] when the tag is left in the search.
        got = self.match(dict(self.PLEX, parentTitle='Shameless (US)'),
                         SHAMELESS)
        self.assertEqual(got[:2], ('150', ['Shameless']))
        got = self.match({'filename': '/tv/Shameless (US) (2011)/Season 1/'
                                      'Shameless (US) - S01E01.mkv'},
                         SHAMELESS)
        self.assertEqual(got[:2], ('150', ['Shameless']))

    def test_1923_is_a_title_not_a_year(self):
        got = self.match(dict(self.PLEX, parentTitle='1923'), NINETEEN23)
        self.assertEqual(got[:2], ('60550', ['1923']))

    def test_japanese_title_found_through_other_names(self):
        got = self.match(dict(self.PLEX, parentTitle='進撃の巨人'), TITAN,
                         TITAN_AKAS)
        self.assertEqual(got[0], '919')
        self.assertEqual(got[2], ['919', '19225'])

    def test_unrelated_results_are_no_match(self):
        # 1.2.0 took the first result.
        rows = [row(41101, 'Firefly Lane', 2021, 'US')]
        got = self.match(dict(self.PLEX, parentTitle='Firefly',
                              parentYear=2002), rows)
        self.assertIsNone(got[0])

    def test_imdb_parent_is_looked_up_not_searched(self):
        # Plex sends the show's IMDb id as the season's parent for a show
        # matched elsewhere (TheTVDB-Provider 1.3.1, Chicago Med).
        with mock.patch.object(tvmaze, 'search',
                               side_effect=AssertionError('searched')):
            resp = self.client.post('/tvmaze/library/metadata/matches', json={
                'type': 3, 'index': 1, 'parentGuid': 'imdb://tt0303461',
                'parentTitle': 'Firefly'})
        item = resp.get_json()['MediaContainer']['Metadata'][0]
        self.assertEqual(item['parentRatingKey'], 'show-180')

    def test_show_not_answering_is_503_not_no_match(self):
        # A matched id whose show record times out used to be an empty 200:
        # Plex keeps that, and the season stays placeholders for good.
        tvmaze.cache_clear()
        for body in ({'type': 3, 'index': 1,
                      'parentGuid': ID + '://show/show-180'},
                     {'type': 2, 'guid': ID + '://show/show-180'}):
            with mock.patch.object(tvmaze, 'show', lambda sid: None):
                resp = self.client.post('/tvmaze/library/metadata/matches',
                                        json=body)
            self.assertEqual(resp.status_code, 503, body)

    def test_show_tvmaze_has_not_got_is_no_match(self):
        tvmaze.cache_clear()
        tvmaze._cache.put(('shows/999', ()), cache_core.NEGATIVE)
        with mock.patch.object(tvmaze, 'show', lambda sid: None):
            resp = self.client.post('/tvmaze/library/metadata/matches',
                                    json={'type': 3, 'index': 1,
                                          'parentGuid':
                                          ID + '://show/show-999'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['MediaContainer'].get('Metadata',
                                                               []), [])
        tvmaze.cache_clear()

    def test_dashed_title_searched_again_without_the_dash(self):
        # Live 2026-12-10: TVmaze answers [] for the dashed folder spelling.
        searched = []

        def fake_search(query):
            searched.append(query)
            if '-' in query:
                return []
            return [row(79839, 'Harry Potter: Wizards of Baking', 2024,
                        'US')]
        with mock.patch.object(tvmaze, 'search', fake_search), \
                mock.patch.multiple(tvmaze,
                                    show=lambda sid: dict(SHOW, id=int(sid)),
                                    episodes=lambda sid: list(AIRED),
                                    alternate_lists=lambda sid: []):
            resp = self.client.post('/tvmaze/library/metadata/matches', json={
                'type': 3, 'index': 1, 'parentGuid': 'plex://show/x',
                'parentTitle': 'Harry Potter - Wizards of Baking'})
        self.assertEqual(searched, ['Harry Potter - Wizards of Baking',
                                    'Harry Potter Wizards of Baking'])
        item = resp.get_json()['MediaContainer']['Metadata'][0]
        self.assertEqual(item['parentRatingKey'], 'show-79839')
        with mock.patch.object(tvmaze, 'search', lambda q: []):
            self.assertEqual(series.search_title('A - B'), [])
        with mock.patch.object(tvmaze, 'search', lambda q: None):
            self.assertIsNone(series.search_title('A - B'))

    def test_failed_search_is_still_503(self):
        self.match(dict(self.PLEX, parentTitle='Firefly'), None, status=503)


class ShowMatchRankTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = stub_client()
        cls.stub.start()
        from tvmaze_provider import app as app_mod
        cls.client = app_mod.create_app().test_client()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def match(self, body, rows):
        searched = []

        def fake_search(query):
            searched.append(query)
            return [dict(r) for r in rows]
        with mock.patch.object(tvmaze, 'search', fake_search):
            resp = self.client.post('/tvmaze/library/metadata/matches',
                                    json=dict({'type': 2}, **body))
        items = resp.get_json()['MediaContainer']['Metadata']
        return [i['ratingKey'] for i in items], searched

    def test_exact_name_before_a_right_year_with_another_name(self):
        keys, _ = self.match({'title': 'Doctor Who', 'year': 2005},
                             DOCTOR_WHO)
        self.assertEqual(keys[:4], ['show-210', 'show-72724', 'show-766',
                                    'show-8430'])

    def test_country_tag_searched_without_it_and_used_to_rank(self):
        keys, searched = self.match({'title': 'Shameless (US)'}, SHAMELESS)
        self.assertEqual(searched, ['Shameless'])
        self.assertEqual(keys[0], 'show-150')
        keys, _ = self.match({'title': 'The Office (UK)'}, THE_OFFICE)
        self.assertEqual(keys[0], 'show-1292')

    def test_number_title_is_not_ranked_as_a_year(self):
        rows = [row(28551, '1993', 2017, 'IT'),
                row(60550, '1923', 2022, 'US')]
        keys, _ = self.match({'title': '1923'}, rows)
        self.assertEqual(keys[0], 'show-60550')


class SeasonPosterTest(unittest.TestCase):
    """Seasons carry their posters as an Image array (TheTVDB 1.3.1)."""

    @classmethod
    def setUpClass(cls):
        cls.stub = stub_client()
        cls.stub.start()
        from tvmaze_provider import app as app_mod
        cls.client = app_mod.create_app().test_client()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def setUp(self):
        fanart._cache.clear()
        fanart._down_until[0] = 0.0
        data = dict(FANART, seasonthumb=[
            {'url': 'fa-thumb-s1', 'lang': 'en', 'season': '1'}])
        patcher = mock.patch.object(fanart, '_fetch', return_value=data)
        self.fetch = patcher.start()
        self.addCleanup(patcher.stop)

    def get(self, path):
        resp = self.client.get('/tvmaze' + path)
        self.assertEqual(resp.status_code, 200)
        return resp.get_json()['MediaContainer']

    def images(self, item):
        return [(i['type'], i['url']) for i in item.get('Image', [])]

    def test_season_metadata_has_an_image_array(self):
        season = self.get('/library/metadata/season-180-aired-1')[
            'Metadata'][0]
        self.assertEqual(self.images(season), [('coverPoster', 's1')])
        self.assertEqual(season['thumb'], 's1')

    def test_fanart_season_posters_follow_but_not_its_thumbnails(self):
        with setting(fanart_api_key='k'):
            season = self.get('/library/metadata/season-180-aired-1')[
                'Metadata'][0]
            art = self.get('/library/metadata/season-180-aired-1/images')
        self.assertEqual(self.images(season), [('coverPoster', 's1'),
                                               ('coverPoster', 'fa-s1')])
        # The 500x281 seasonthumb is offered under Edit, never applied.
        self.assertEqual([(i['type'], i['url']) for i in art['Image']],
                         [('coverPoster', 's1'), ('coverPoster', 'fa-s1'),
                          ('background', 'fa-thumb-s1')])

    def test_every_place_a_season_is_sent(self):
        with setting(fanart_api_key='k'):
            inline = self.client.get(
                '/tvmaze/library/metadata/show-180?includeChildren=1'
            ).get_json()['MediaContainer']['Metadata'][0]['Children'][
                'Metadata']
            children = self.get('/library/metadata/show-180/children')[
                'Metadata']
            match = self.client.post(
                '/tvmaze/library/metadata/matches',
                json={'type': 3, 'index': 1,
                      'parentGuid': ID + '://show/show-180'}
            ).get_json()['MediaContainer']['Metadata']
        for where, items in (('inline', inline), ('children', children),
                             ('match', match)):
            one = [s for s in items if s['index'] == 1][0]
            self.assertEqual(self.images(one)[0], ('coverPoster', 's1'),
                             where)
            self.assertNotIn('background', [t for t, _ in self.images(one)],
                             where)

    def test_fanart_poster_when_tvmaze_has_none(self):
        bare = [{'number': 1, 'image': None, 'name': '',
                 'premiereDate': None, 'summary': None}]
        with setting(fanart_api_key='k'), \
                mock.patch.object(tvmaze, 'seasons', lambda sid: bare):
            season = self.get('/library/metadata/season-180-aired-1')[
                'Metadata'][0]
        self.assertEqual(season['thumb'], 'fa-s1')

    def test_alternate_order_gets_no_season_art(self):
        with setting(fanart_api_key='k'):
            season = self.get('/library/metadata/season-180-alt1-1')[
                'Metadata'][0]
            art = self.get('/library/metadata/season-180-alt1-1/images')
        self.assertNotIn('Image', season)
        self.assertNotIn('thumb', season)
        self.assertEqual(art['Image'], [])

    def test_episode_still_is_one_snapshot_everywhere(self):
        ep_ = self.get('/library/metadata/ep-13005-aired')['Metadata'][0]
        art = self.get('/library/metadata/ep-13005-aired/images')['Image']
        self.assertEqual(self.images(ep_), [('snapshot', 'o13005')])
        self.assertEqual([(i['type'], i['url']) for i in art],
                         [('snapshot', 'o13005')])


class RematchToolTest(unittest.TestCase):
    """tools/rematch_unmatched.py, against a fake Plex. Ported with the
    script from TheTVDB-Provider 1.3.1."""

    AGENT = ID

    class FakePlex(object):
        def __init__(self, data):
            self.data, self.puts = data, []

        def get(self, path, params=None):
            return self.data.get(path.split('?')[0], {})

        def all_items(self, path, key='Metadata'):
            return self.get(path).get(key) or []

        def put(self, path, params=None, timeout=None):
            self.puts.append((path, params))

    class FakeProvider(object):
        def __init__(self, shows=None):
            self.shows = {'526': ('The Office', 2005)} if shows is None \
                else shows
            self.asked = []

        def show(self, show_id):
            self.asked.append(show_id)
            return self.shows.get(show_id)

    @classmethod
    def setUpClass(cls):
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            '..', 'tools', 'rematch_unmatched.py')
        spec = importlib.util.spec_from_file_location('rematch', path)
        cls.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.tool)

    def run_tool(self, plex, *args, **kwargs):
        out = io.StringIO()
        rc = self.tool.main(['--token', 'x', '--pause', '0', '--wait', '0']
                            + list(args), plex=plex, out=out,
                            provider=kwargs.get('provider') or
                            self.FakeProvider())
        return rc, out.getvalue()

    def plex(self):
        own = self.AGENT + '://'
        return self.FakePlex({
            '/library/sections': {'Directory': [
                {'key': '1', 'title': 'TV', 'type': 'show',
                 'agent': self.AGENT},
                {'key': '2', 'title': 'Other', 'type': 'show',
                 'agent': 'tv.plex.agents.series'}]},
            '/library/sections/1/all': {'Metadata': [
                {'ratingKey': '10', 'title': 'Fine',
                 'guid': own + 'show/show-1'},
                {'ratingKey': '20', 'title': 'Firefly',
                 'guid': own + 'show/show-180'},
                {'ratingKey': '30', 'title': 'Unmatched show',
                 'guid': 'local://30'},
                {'ratingKey': '50', 'title': 'The Office (US)',
                 'year': 2005, 'guid': 'plex://show/5d9c08ff'}]},
            '/library/metadata/10/children': {'Metadata': [
                {'type': 'season', 'guid': own + 'season/season-1-aired-1'}]},
            '/library/metadata/10/allLeaves': {'Metadata': [
                {'guid': own + 'episode/ep-1-aired'}]},
            '/library/metadata/20/children': {'Metadata': [
                {'type': 'season', 'guid': own + 'season/season-180-aired-1'},
                {'type': 'season', 'guid': 'local://21'}]},
            '/library/metadata/20/allLeaves': {'Metadata': [
                {'guid': own + 'episode/ep-12995-aired'},
                {'guid': 'local://22'}]},
            '/library/metadata/50/children': {'Metadata': [
                {'type': 'season',
                 'guid': own + 'season/season-526-alt3-1'}]},
            '/library/metadata/50/allLeaves': {'Metadata': [
                {'guid': 'local://51'}]},
        })

    def test_series_from_guid_reads_every_season_key(self):
        own = self.AGENT + '://'
        f = self.tool.series_from_guid
        self.assertEqual(f(own + 'show/show-180', self.AGENT), '180')
        self.assertEqual(f(own + 'season/season-180-aired-1', self.AGENT),
                         '180')
        self.assertEqual(f(own + 'season/season-180-alt12-2', self.AGENT),
                         '180')
        self.assertEqual(f(own + 'season/season-180-1', self.AGENT), '180')
        self.assertIsNone(f(own + 'episode/ep-13005-aired', self.AGENT))
        self.assertIsNone(f('tv.plex.agents.custom.tvdb://show/show-78874',
                            self.AGENT))

    def test_list_only_changes_nothing(self):
        plex = self.plex()
        rc, text = self.run_tool(plex)
        self.assertEqual((rc, plex.puts), (0, []))
        self.assertIn('2 shows this script can re-match', text)
        self.assertIn('[TV] Firefly: 1 season, 1 episode unmatched', text)
        # A "(US)" tag in Plex's title still agrees with TVmaze's name.
        self.assertIn('[TV] The Office (US): 0 seasons, 1 episode unmatched '
                      '(show itself not matched; will match it to '
                      'show/show-526)', text)
        self.assertIn('[TV] Unmatched show', text)

    def test_apply(self):
        plex = self.plex()
        rc, text = self.run_tool(plex, '--apply')
        self.assertEqual(plex.puts, [
            ('/library/metadata/20/match',
             {'guid': self.AGENT + '://show/show-180', 'name': 'Firefly'}),
            ('/library/metadata/50/match',
             {'guid': self.AGENT + '://show/show-526',
              'name': 'The Office (US)'})])
        self.assertEqual(rc, 1)   # the fake Plex never changes

    def test_plex_show_not_moved_to_a_show_from_another_year(self):
        plex = self.plex()
        provider = self.FakeProvider({'526': ('The Office', 2001)})
        rc, text = self.run_tool(plex, '--apply', provider=provider)
        self.assertEqual([p for p, _ in plex.puts],
                         ['/library/metadata/20/match'])
        self.assertIn('seasons on TVmaze show 526, but the TVmaze show is '
                      'from 2001, the show in Plex from 2005', text)

    def test_plex_show_not_moved_without_the_provider(self):
        plex = self.plex()
        rc, text = self.run_tool(plex, '--apply',
                                 provider=self.FakeProvider({}))
        self.assertNotIn('/library/metadata/50/match',
                         [p for p, _ in plex.puts])
        self.assertIn("the provider couldn't look the TVmaze show up", text)

    def test_accented_title_agrees(self):
        self.assertEqual(self.tool.looks_like(
            {'title': 'Shogun', 'year': 2024}, ('Shōgun', 2024)), '')

    def test_no_library_on_the_agent(self):
        plex = self.FakePlex({'/library/sections': {'Directory': [
            {'key': '2', 'title': 'TV Shows', 'type': 'show',
             'agent': 'tv.plex.agents.series'}]}})
        rc, text = self.run_tool(plex)
        self.assertEqual(rc, 2)
        self.assertIn('No TV library uses the agent ' + self.AGENT, text)
        self.assertIn('TVMAZE_IDENTIFIER', text)

    def test_provider_address_default_and_env(self):
        seen = []

        class Recorder(object):
            def __init__(self, base, timeout=30):
                seen.append(base)

            def show(self, show_id):
                return None
        empty = self.FakePlex({'/library/sections': {'Directory': []}})
        with mock.patch.object(self.tool, 'Provider', Recorder), \
                mock.patch.dict(os.environ):
            os.environ.pop('TVMAZE_PROVIDER_URL', None)
            self.tool.main(['--token', 'x'], plex=empty, out=io.StringIO())
            os.environ['TVMAZE_PROVIDER_URL'] = 'http://nas:8082/tvmaze'
            self.tool.main(['--token', 'x'], plex=empty, out=io.StringIO())
        self.assertEqual(seen, ['http://127.0.0.1:8082/tvmaze',
                                'http://nas:8082/tvmaze'])

    def test_bad_token_says_so(self):
        import urllib.error
        plex = self.plex()

        def reject(path, params=None):
            raise urllib.error.HTTPError(path, 401, 'Unauthorized', {}, None)
        plex.get = reject
        rc, text = self.run_tool(plex)
        self.assertEqual(rc, 2)
        self.assertIn('Plex rejected the token (HTTP 401)', text)


if __name__ == '__main__':
    unittest.main(verbosity=2)
