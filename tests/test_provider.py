"""Config, mapping, client and provider tests.

Upstream is stubbed; no network and no API key needed:

    python3 tests/test_provider.py

The provider tests carry over every Plex behaviour the TheTVDB provider
had a test for, against Firefly-shaped TVmaze data.
"""
import os
import sys
import unittest
from contextlib import contextmanager
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from tvmaze_provider import config as config_mod  # noqa: E402
from tvmaze_provider.config import config, truthy  # noqa: E402
from tvmaze_provider import cache_core, fanart, mapping, series, tvmaze  # noqa: E402,E501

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


if __name__ == '__main__':
    unittest.main(verbosity=2)
