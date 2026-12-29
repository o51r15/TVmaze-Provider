"""Config, mapping, client and provider tests.

Upstream is stubbed; no network and no API key needed:

    python3 tests/test_provider.py

The provider tests carry over every Plex behaviour the TheTVDB provider
had a test for, against Firefly-shaped TVmaze data.
"""
import io
import re
import time
import json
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

    def test_the_wait_is_passed_on(self):
        self.session(*[FakeResp(429, headers={'Retry-After': '20'})] * 9)
        with setting(retries=2):
            self.assertIsNone(tvmaze.get_json('shows/1'))
        self.assertIn(tvmaze.busy_for(), (20, 21))
        # The last refusal isn't slept through as well.
        self.assertEqual(self.sleep.call_count, 1)
        tvmaze.cache_clear()
        self.assertEqual(tvmaze.busy_for(), 0)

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

    def test_search_tvmaze_refused_is_no_results_not_a_failure(self):
        # A 414 (query too long) or 400 can't change on a retry; as a
        # failure it became a 503 that callers retried for ever.
        for status in (400, 414):
            tvmaze.cache_clear()
            sess = self.session(FakeResp(status))
            self.assertEqual(tvmaze.search('firefly'), [])
            self.assertEqual(sess.get.call_count, 1)

    def test_long_search_is_cut_at_a_word(self):
        sess = self.session(FakeResp(200, []))
        long_name = ('Some Show 2019 S01 1080p WEB-DL DDP5.1 H.264 ' * 20)
        tvmaze.search(long_name)
        sent = sess.get.call_args[1]['params']['q']
        self.assertLessEqual(len(sent), tvmaze.MAX_QUERY)
        self.assertTrue(long_name.startswith(sent))
        self.assertFalse(sent.endswith(' '))
        self.assertTrue(long_name[len(sent)] == ' ', sent[-10:])
        self.assertEqual(tvmaze.search_text('Firefly'), 'Firefly')
        self.assertEqual(len(tvmaze.search_text('x' * 500)), tvmaze.MAX_QUERY)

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

    def setUp(self):
        # These are about each episode's own people; the main cast on
        # every episode has its own tests (MainCastTest).
        off = mock.patch.object(config, 'episode_main_cast', False)
        off.start()
        self.addCleanup(off.stop)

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

    def test_season_match_with_a_garbage_index_is_no_season(self):
        # It used to become season 0, the specials.
        resp = self.client.post('/tvmaze/library/metadata/matches', json={
            'type': 3, 'parentGuid': ID + '://show/show-180', 'index': 'x'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['MediaContainer']['size'], 0)

    def test_match_by_legacy_tvdb_guid(self):
        # The id a library carries over from TheTVDB is used when the show
        # fits the item: its title, or its year.
        for body in ({'title': 'Firefly'},
                     {'title': 'Serenity Valley', 'year': 2002}):
            resp = self.client.post(
                '/tvmaze/library/metadata/matches', json=dict(
                    body, type=2,
                    guid='com.plexapp.agents.thetvdb://78874?lang=en'))
            show = resp.get_json()['MediaContainer']['Metadata'][0]
            self.assertEqual((show['ratingKey'], show['score']),
                             ('show-180', 100), body)

    def test_leftover_guid_that_does_not_fit_is_not_used(self):
        # Plex keeps an item's ids after an Unmatch, so a wrong match came
        # straight back. An id from a guid must fit: here the item is a
        # 2019 show called Something Else, and Firefly is neither.
        for body in ({'title': 'Something Else'},
                     {'title': 'Something Else', 'year': 2019}):
            resp = self.client.post(
                '/tvmaze/library/metadata/matches', json=dict(
                    body, type=2, guid='tvdb://78874'))
            items = resp.get_json()['MediaContainer']['Metadata']
            self.assertNotIn('show-180', [i['ratingKey'] for i in items
                                          if i['score'] >= 82], body)

    def test_id_in_the_folder_name_is_trusted(self):
        # An id written into the folder or file name was put there on
        # purpose, so it doesn't have to fit.
        resp = self.client.post('/tvmaze/library/metadata/matches', json={
            'type': 2, 'title': 'Something Else {tvdb-78874}'})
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
        # A show TVmaze says it hasn't got: an empty list, not a 404 Plex
        # retries hard.
        tvmaze.cache_clear()
        tvmaze._cache.put(('shows/999', ()), cache_core.NEGATIVE)
        data = self.get('/library/metadata/show-999/images')
        self.assertEqual(data['MediaContainer']['Image'], [])
        self.get('/library/metadata/bogus/images', 404)

    def test_images_when_tvmaze_is_down_are_503_not_empty(self):
        # An empty list could be taken as final; a 503 is tried again.
        tvmaze.cache_clear()
        with mock.patch.object(tvmaze, 'show', lambda sid: None), \
                mock.patch.object(tvmaze, 'episode', lambda eid: None):
            for key in ('show-180', 'season-180-aired-1', 'ep-13005-aired'):
                self.get('/library/metadata/%s/images' % key, 503)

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

        tvmaze.cache_clear()
        with mock.patch.object(tvmaze, 'episode', counted):
            with setting(episode_people=False):
                plain = self.items(path)
            self.assertNotIn('Role', plain[0])
            self.assertEqual(calls, [])
            # On by default from 1.3.0.
            rich = self.items(path)
        self.assertEqual(rich[0]['Role'][0]['tag'], 'Mark Sheppard')
        self.assertEqual(len(calls), len(rich))

    def test_a_client_can_leave_episode_people_out(self):
        calls = []

        def counted(eid):
            calls.append(eid)
            return dict(EP_BY_ID[int(eid)], _embedded=dict(GUESTS))

        for path in ('/library/metadata/season-180-aired-1/children',
                     '/library/metadata/show-180/grandchildren'):
            tvmaze.cache_clear()
            with mock.patch.object(tvmaze, 'episode', counted):
                plain = self.items(path + '?episodePeople=0')
                self.assertEqual(calls, [])
                rich = self.items(path + '?episodePeople=1')
            self.assertNotIn('Role', plain[0])
            self.assertIn('Role', rich[0])
            self.assertEqual([i['ratingKey'] for i in plain],
                             [i['ratingKey'] for i in rich])
            calls.clear()

    def test_extras_only_for_a_client_that_asks(self):
        asked = []
        show = dict(tvmaze.show('180'), officialSite='https://x.test/f',
                    language='English',
                    webChannel=None, schedule={'days': ['Friday'],
                                               'time': '20:00'})
        art = [{'type': 'typography', 'resolutions': {'original': {
                   'url': 'https://t.test/l.jpg', 'width': 800,
                   'height': 310}}},
               {'type': 'poster', 'resolutions': {'original': {
                   'url': 'https://t.test/p.jpg'}}},
               {'type': 'banner', 'resolutions': {}}]

        def akas(sid):
            asked.append(sid)
            return [{'name': 'Vagalume', 'country': {'code': 'BR'}},
                    {'name': 'Firefly 1', 'country': None}, {'name': ''}]

        with mock.patch.object(tvmaze, 'show', lambda sid: show), \
                mock.patch.object(tvmaze, 'akas', akas), \
                mock.patch.object(tvmaze, 'images', lambda sid: art):
            plain = self.items('/library/metadata/show-180')[0]
            self.assertNotIn('TVmaze', plain)
            self.assertEqual(asked, [])
            rich = self.items('/library/metadata/show-180?extras=1')[0]
        more = rich.pop('TVmaze')
        self.assertEqual(rich, plain)
        self.assertEqual(more['officialSite'], 'https://x.test/f')
        self.assertEqual(more['schedule'], {'days': ['Friday'],
                                            'time': '20:00'})
        self.assertEqual(more['akas'], [
            {'name': 'Vagalume', 'country': 'BR'},
            {'name': 'Firefly 1', 'country': ''}])
        self.assertIn('Creator', [c['job'] for c in more['crew']])
        self.assertEqual(more['images'], [
            {'type': 'typography', 'url': 'https://t.test/l.jpg',
             'width': 800, 'height': 310}])
        self.assertNotIn('webChannel', more)

    def test_episode_people_stop_at_the_time_limit(self):
        # TVmaze allows about two calls a second, so a long season can't
        # fetch every episode's people inside the ~90 s Plex waits.
        # Cached episodes always get them; past the limit, the rest go
        # out without people and fill in on a later refresh.
        path = '/library/metadata/season-180-aired-1/children'
        tvmaze.cache_clear()
        calls = []

        def counted(eid):
            calls.append(eid)
            return dict(EP_BY_ID[int(eid)], _embedded=dict(GUESTS))

        def cached(eid):
            return counted(eid) if str(eid) == '12996' else None

        with mock.patch.object(tvmaze, 'episode', counted), \
                mock.patch.object(tvmaze, 'episode_cached', cached), \
                setting(episode_people_budget=0):
            items = self.items(path)
        with_people = [i['title'] for i in items if 'Role' in i]
        # No time at all: only the one cached episode has people, and no
        # uncached episode was fetched.
        self.assertEqual(with_people, ['Ep2'])
        self.assertEqual(calls, ['12996'])
        self.assertEqual(len(items), 14)

    def test_failed_episode_people_call_never_fails_the_list(self):
        path = '/library/metadata/season-180-aired-1/children'
        with mock.patch.object(tvmaze, 'episode', lambda eid: None), \
                setting(episode_people=True):
            items = self.items(path)
        self.assertTrue(items)
        self.assertNotIn('Role', items[0])


class MainCastTest(unittest.TestCase):
    """The show's main cast on every episode, before its guest stars, as
    Plex's own TV agent lists them (TVMAZE_EPISODE_MAIN_CAST, from
    TheTVDB-Provider)."""

    @classmethod
    def setUpClass(cls):
        cls.stub = stub_client()
        cls.stub.start()
        from tvmaze_provider import app as app_mod
        cls.client = app_mod.create_app().test_client()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    get = ProviderTest.get
    items = ProviderTest.items

    def roles(self, item):
        return [(r['tag'], r.get('role'), r['order'])
                for r in item.get('Role', [])]

    def test_on_by_default(self):
        self.assertIs(config_mod.Config.episode_main_cast, True)

    def test_regulars_first_then_guests(self):
        ep = self.items('/library/metadata/ep-13005-aired')[0]
        self.assertEqual(self.roles(ep), [('Nathan Fillion', 'Mal', 1),
                                          ('Mark Sheppard', 'Badger', 2)])

    def test_episodes_without_their_own_people_still_get_the_regulars(self):
        with setting(episode_people=False):
            eps = self.items('/library/metadata/season-180-aired-1/children')
        self.assertTrue(eps)
        for ep in eps:
            self.assertEqual(self.roles(ep), [('Nathan Fillion', 'Mal', 1)])

    def test_switched_off_gives_guests_only(self):
        with setting(episode_main_cast=False):
            ep = self.items('/library/metadata/ep-13005-aired')[0]
        self.assertEqual(self.roles(ep), [('Mark Sheppard', 'Badger', 1)])

    def test_guests_keep_their_place_under_the_cast_cap(self):
        # A soap has more regulars than TVMAZE_MAX_CAST; the episode's
        # guests are what is particular to it.
        with setting(max_cast=1):
            ep = self.items('/library/metadata/ep-13005-aired')[0]
        self.assertEqual(self.roles(ep), [('Mark Sheppard', 'Badger', 1)])

    def test_no_cast_at_all_when_cast_is_off(self):
        with setting(include_cast=False):
            ep = self.items('/library/metadata/ep-13005-aired')[0]
        self.assertNotIn('Role', ep)


class ThemeTest(unittest.TestCase):
    def setUp(self):
        tvmaze.cache_clear()
        self.sess = mock.Mock()
        patcher = mock.patch.object(tvmaze, '_session',
                                    return_value=self.sess)
        patcher.start()
        self.addCleanup(patcher.stop)
        # These are about the plain checks, which only run against a
        # theme host other than Plex's (see
        # test_plain_checks_only_for_another_theme_host).
        for name, value in (('theme_music', True),
                            ('theme_base', 'https://themes.example')):
            on = mock.patch.object(config, name, value)
            on.start()
            self.addCleanup(on.stop)

    def test_plain_checks_only_for_another_theme_host(self):
        # tvthemes.plexapp.com answers a Cloudflare block page (1.2.1), so
        # Plex's own library comes through PLEX_TOKEN (enrich.theme) and
        # is never checked plainly. On by default again from 1.3.0.
        self.assertIs(config_mod.Config.theme_music, True)
        with setting(theme_base='https://tvthemes.plexapp.com'):
            self.assertIsNone(tvmaze.theme_url(78874))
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
        self.assertNotIn(('theme', 'https://themes.example/78874.mp3'),
                         tvmaze._cache._data)

    def test_checks_resume_after_the_pause(self):
        self.sess.head.return_value = FakeResp(403)
        with self.assertLogs('tvmaze_provider.tvmaze', 'WARNING'):
            tvmaze.theme_url(78874)
        tvmaze._theme_down['until'] = 0.0
        self.sess.head.return_value = FakeResp(
            200, headers={'Content-Type': 'audio/mpeg'})
        self.assertEqual(tvmaze.theme_url(78874),
                         'https://themes.example/78874.mp3')

    def test_found_is_remembered(self):
        self.sess.head.return_value = FakeResp(200)
        url = 'https://themes.example/78874.mp3'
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
        # Fix Match lists every result, best first.
        keys, _ = self.match({'title': 'Doctor Who', 'year': 2005,
                              'manual': 1}, DOCTOR_WHO)
        self.assertEqual(keys[:4], ['show-210', 'show-72724', 'show-766',
                                    'show-8430'])
        # An automatic match gets only the sure one.
        keys, _ = self.match({'title': 'Doctor Who', 'year': 2005},
                             DOCTOR_WHO)
        self.assertEqual(keys, ['show-210'])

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


class SureMatchTest(unittest.TestCase):
    """Match scores, sure-only automatic matches, ranking and the wider
    search, ported from TheTVDB-Provider (1.3.2 and after)."""

    @classmethod
    def setUpClass(cls):
        cls.stub = stub_client()
        cls.stub.start()
        from tvmaze_provider import app as app_mod
        cls.client = app_mod.create_app().test_client()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def match(self, body, answers):
        """POST a show match. `answers` maps a search text to its rows
        (anything else finds nothing). -> (items, texts searched)."""
        searched = []

        def fake_search(query):
            searched.append(query)
            return [dict(r) for r in answers.get(query, [])]
        with mock.patch.object(tvmaze, 'search', fake_search):
            resp = self.client.post('/tvmaze/library/metadata/matches',
                                    json=dict({'type': 2}, **body))
        self.assertEqual(resp.status_code, 200)
        return resp.get_json()['MediaContainer']['Metadata'], searched

    def scores(self, items):
        return [(i['ratingKey'], i['score']) for i in items]

    def test_scores_never_rise_and_only_names_are_sure(self):
        got = matching.match_scores(DOCTOR_WHO, {'doctorwho'}, '2005')
        self.assertEqual(got[0], 100)
        self.assertTrue(all(s < matching.SCORE_FLOOR for s in got[1:]), got)
        self.assertEqual(got, sorted(got, reverse=True))
        # The 2023 and 1963 Doctor Who: named, years off.
        self.assertTrue(all(51 <= s <= 60 for s in got[1:3]), got)
        # Doctor Who Confidential: a guess.
        self.assertLessEqual(got[4], 50)

    def test_show_tvmaze_lacks_is_left_unmatched(self):
        # Plex applies the top result of an automatic match whatever its
        # score, so a title TVmaze doesn't have used to become whatever
        # came first. Fix Match still lists it, scored as a guess.
        answers = {'Yellow Mirror': [row(305, 'Black Mirror', 2011, 'GB')]}
        items, _ = self.match({'title': 'Yellow Mirror', 'year': 2026},
                              answers)
        self.assertEqual(items, [])
        items, _ = self.match({'title': 'Yellow Mirror', 'year': 2026,
                               'manual': 1}, answers)
        self.assertEqual(self.scores(items), [('show-305', 50)])

    def test_a_written_out_umlaut_is_the_same_name(self):
        # German allows "ae", "oe", "ue" for the umlauts, and file names
        # from ASCII-only days are written that way. TVmaze's search finds
        # the show, but the name compared as different, so it scored as a
        # guess and stayed unmatched (TheTVDB-Provider #23).
        answers = {'Loewenzahn': [row(23246, 'Löwenzahn', 1981, 'DE')],
                   'Tuerkisch fuer Anfaenger': [
                       row(7804, 'Türkisch für Anfänger', 2006, 'DE')],
                   'Grossstadtrevier': [
                       row(3, 'Großstadtrevier', 1986, 'DE')]}
        for title, want in (('Loewenzahn', 'show-23246'),
                            ('Tuerkisch fuer Anfaenger', 'show-7804'),
                            ('Grossstadtrevier', 'show-3')):
            items, _ = self.match({'title': title}, answers)
            self.assertEqual(self.scores(items), [(want, 100)], title)

    def test_umlauts_dropped_or_written_out_both_match(self):
        for title in ('Löwenzahn', 'Lowenzahn', 'Loewenzahn', 'LOEWENZAHN'):
            self.assertTrue(matching.has_name(
                {'name': 'Löwenzahn'}, matching.name_forms(title)), title)
        # A name without umlauts compares as before.
        self.assertEqual(matching.name_forms('Blue Bloods'), {'bluebloods'})
        self.assertTrue(matching.has_name({'name': 'Blue Bloods'},
                                          matching.name_forms('Blue Bloods')))

    def test_match_body_that_is_not_an_object_is_400_not_500(self):
        for body in ([1, 2], 'Firefly', 5):
            resp = self.client.post('/tvmaze/library/metadata/matches',
                                    json=body)
            self.assertEqual(resp.status_code, 400, body)

    def test_year_a_year_off_ranks_ahead_of_same_name_years_away(self):
        # A folder says 2023 for a show that premiered in 2024; the 2005
        # show of the same name used to come first.
        answers = {'Avatar - The Last Airbender': [
            row(1, 'Avatar: The Last Airbender', 2005, 'US'),
            row(2, 'Avatar: The Last Airbender', 2024, 'US', web=True)]}
        items, _ = self.match(
            {'title': 'Avatar - The Last Airbender (2023)', 'manual': 1},
            answers)
        self.assertEqual(items[0]['ratingKey'], 'show-2')
        self.assertEqual(items[0]['score'], 100)
        self.assertLess(items[1]['score'], matching.SCORE_FLOOR)

    def test_named_as_written_before_named_with_an_article(self):
        answers = {'Ghost Game': [row(1, 'The Ghost Game', 2025, 'JP'),
                                  row(2, 'Ghost Game', 2024, 'JP')]}
        items, _ = self.match({'title': 'Ghost Game', 'year': 2024},
                              answers)
        self.assertEqual(items[0]['ratingKey'], 'show-2')

    def test_title_without_its_article_is_searched(self):
        show = row(9, 'Fresh Prince of Bel-Air', 1990, 'US')
        items, searched = self.match(
            {'title': 'The Fresh Prince of Bel-Air'},
            {'Fresh Prince of Bel-Air': [show]})
        self.assertIn('Fresh Prince of Bel-Air', searched)
        self.assertEqual(self.scores(items), [('show-9', 100)])

    def test_title_without_its_last_words_is_searched(self):
        show = row(7, 'Wait Till Your Father Gets Home', 1972, 'US')
        items, searched = self.match(
            {'title': 'Wait Till Your Father Gets Home'},
            {'Wait Till Your Father Gets': [show]})
        self.assertEqual(self.scores(items), [('show-7', 100)])
        # But only a show named like the whole title counts.
        items, _ = self.match(
            {'title': 'Wait Till Your Father Gets Home'},
            {'Wait Till Your Father': [row(8, 'Wait Till Your Father',
                                           2010, 'US')]})
        self.assertEqual(items, [])

    def test_title_pieces_must_all_be_in_the_name(self):
        # "Marine: Earning the Title" searched as "Marine" found Marine
        # Life (TheTVDB-Provider).
        items, searched = self.match(
            {'title': 'Marine: Earning the Title', 'manual': 1},
            {'Marine': [row(3, 'Marine Life', 2015, 'US')]})
        self.assertIn('Marine', searched)
        self.assertEqual(items, [])

    def test_country_tag_other_country_is_not_sure(self):
        # "The Office (US)" when TVmaze only answers the UK show.
        answers = {'The Office': [row(1292, 'The Office', 2001, 'GB')]}
        items, _ = self.match({'title': 'The Office (US)'}, answers)
        self.assertEqual(items, [])
        items, _ = self.match({'title': 'The Office (US)', 'manual': 1},
                              answers)
        self.assertEqual(self.scores(items), [('show-1292', 60)])

    def test_country_tag_prefers_the_country_over_no_country(self):
        ids = [s['id'] for s in matching.rank(
            THE_OFFICE, {'theoffice'}, None, 'US', 'The Office')]
        self.assertEqual(ids[:2], [526, 57168])

    def test_match_results_carry_guids_with_switches(self):
        items, _ = self.match({'title': 'Firefly'},
                              {'Firefly': [SHOW]})
        self.assertEqual(items[0]['Guid'], [{'id': 'imdb://tt0303461'},
                                            {'id': 'tvdb://78874'}])
        with setting(guid_imdb=False):
            items, _ = self.match({'title': 'Firefly'},
                                  {'Firefly': [SHOW]})
        self.assertEqual(items[0]['Guid'], [{'id': 'tvdb://78874'}])
        with setting(guid_imdb=False, guid_tvdb=False):
            items, _ = self.match({'title': 'Firefly'},
                                  {'Firefly': [SHOW]})
        self.assertNotIn('Guid', items[0])
        # The show's own metadata too.
        with setting(guid_tvdb=False):
            show = self.client.get('/tvmaze/library/metadata/show-180'
                                   ).get_json()['MediaContainer'][
                                       'Metadata'][0]
        self.assertEqual(show['Guid'], [{'id': 'imdb://tt0303461'}])

    def test_bad_external_ids_are_left_out(self):
        self.assertEqual(mapping.external_guids(
            {'externals': {'imdb': 'nm0001', 'thetvdb': 'x'}}), [])

    def test_automatic_matches_capped_and_paged_with_true_size(self):
        many = [row(100 + n, 'Firefly', 2002, 'US') for n in range(5)]
        with setting(max_results=3):
            items, _ = self.match({'title': 'Firefly'}, {'Firefly': many})
        self.assertEqual(len(items), 3)


class HintCleanupTest(unittest.TestCase):
    """Titles and years out of Plex's hints (TheTVDB-Provider's review)."""

    def test_a_slash_in_a_title_is_not_a_path(self):
        self.assertEqual(mapping.clean_title('Love/Hate'), 'Love/Hate')
        self.assertEqual(mapping.clean_title('Dark/Web'), 'Dark/Web')
        self.assertEqual(
            mapping.clean_title('/tv/Firefly (2002)/Firefly S01E01.mkv'),
            'Firefly')
        self.assertEqual(mapping.clean_title('Season 1\\Firefly.mkv'),
                         'Firefly')

    def test_release_file_year_is_the_last_before_the_tags(self):
        def year(name):
            return mapping.hint_year({'filename': '/tv/x/' + name})
        self.assertEqual(year('The.Expanse.2015.S01E01.1080p.mkv'), '2015')
        self.assertEqual(year('2001.Nights.2023.S01E01.mkv'), '2023')
        self.assertIsNone(year('1923.S01E01.mkv'))
        self.assertEqual(year('Firefly.2002.S01E01.mkv'), '2002')

    def test_identifier_problems(self):
        from tvmaze_provider import app as app_mod
        self.assertEqual(app_mod.identifier_problems(), [])
        for bad in ('tvmaze', 'tv.plex.agents.custom.', 'tv.plex.agents.'
                    'custom.tv maze'):
            with setting(identifier=bad):
                self.assertEqual(len(app_mod.identifier_problems()), 1, bad)


class StoreTest(unittest.TestCase):
    """The optional SQLite file (TVMAZE_CACHE_FILE) on its own."""

    def setUp(self):
        import shutil
        import tempfile
        from tvmaze_provider import cache_store
        self.mod = cache_store
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, 'cache.db')
        self.stores = []
        self.addCleanup(shutil.rmtree, self.dir, True)

    def tearDown(self):
        for store in self.stores:
            store.close()

    def store(self, path=None, **kwargs):
        store = self.mod.Store(path or self.path, **kwargs)
        self.stores.append(store)
        return store

    KEY = ('series/78874/episodes/default', (('page', 0),))

    def test_put_then_get(self):
        s = self.store()
        self.assertTrue(s.enabled)
        s.put('tvmaze', self.KEY, {'episodes': [{'id': 1}]})
        s.put('tvmaze', ('theme', 'u'), 'https://x/1.mp3')
        self.assertEqual(s.get('tvmaze', self.KEY, 60)[1],
                         {'episodes': [{'id': 1}]})
        self.assertEqual(s.get('tvmaze', ('theme', 'u'), 60)[1],
                         'https://x/1.mp3')
        self.assertIsNone(s.get('tvmaze', ('nothing',), 60))

    def test_survives_a_restart_with_its_age(self):
        s = self.store()
        s.put('tvmaze', self.KEY, [1, 2], stored_at=time.time() - 100)
        s.close()
        again = self.store()
        self.assertIsNone(again.get('tvmaze', self.KEY, 50))   # too old
        stored_at, value = again.get('tvmaze', self.KEY, 200)
        self.assertEqual(value, [1, 2])
        self.assertLess(stored_at, time.time() - 99)

    def test_negative_entries_kept(self):
        s = self.store()
        s.put('tvmaze', self.KEY, cache_core.NEGATIVE)
        self.assertIs(s.get('tvmaze', self.KEY, 60)[1], cache_core.NEGATIVE)

    def test_namespaces_kept_apart(self):
        s = self.store()
        s.put('tvmaze', ('k',), 'tvdb value')
        s.put('fanart', ('k',), 'fanart value')
        self.assertEqual(s.get('tvmaze', ('k',), 60)[1], 'tvdb value')
        self.assertEqual(s.get('fanart', ('k',), 60)[1], 'fanart value')
        s.clear('fanart')
        self.assertIsNone(s.get('fanart', ('k',), 60))
        self.assertEqual(s.get('tvmaze', ('k',), 60)[1], 'tvdb value')

    def test_value_that_will_not_serialise_is_skipped(self):
        s = self.store()
        s.put('tvmaze', ('k',), object())
        self.assertIsNone(s.get('tvmaze', ('k',), 60))
        self.assertEqual(s.skipped, 1)
        self.assertTrue(s.enabled)

    @staticmethod
    def noise(n, size=20000):
        """Values that don't compress away, so sizes mean something."""
        import random
        rnd = random.Random(n)
        return ''.join(rnd.choice('abcdefghijklmnop') for _ in range(size))

    def test_size_cap_drops_oldest_and_gives_space_back(self):
        s = self.store(max_bytes=200000)
        for n in range(40):                 # ~12 KB each compressed
            s.put('tvmaze', ('k', n), self.noise(n),
                  stored_at=1000000000 + n)
        stored = s._stored_bytes()
        self.assertLessEqual(stored, 200000)
        self.assertIsNotNone(s.get('tvmaze', ('k', 39), 10 ** 10))
        self.assertIsNone(s.get('tvmaze', ('k', 0), 10 ** 10))
        s._conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        # The file itself stays near the cap, not at its peak (~480 KB).
        self.assertLess(os.path.getsize(self.path), 330000)

    def test_entries_are_compressed(self):
        s = self.store()
        value = {'episodes': [{'id': n, 'name': 'Episode %d' % n,
                               'overview': 'Same words again. ' * 10}
                              for n in range(500)]}
        s.put('tvmaze', ('k',), value)
        plain = len(json.dumps(value))
        packed = s._stored_bytes()
        self.assertLess(packed * 10, plain)
        self.assertEqual(s.get('tvmaze', ('k',), 60)[1], value)

    def test_plain_text_entries_from_format_1_are_not_misread(self):
        s = self.store()
        s.put('tvmaze', ('k',), 1)
        s._conn.execute("UPDATE entries SET value=?", ('{"plain": 1}',))
        self.assertIsNone(s.get('tvmaze', ('k',), 60))

    def test_startup_drops_what_no_ttl_could_use(self):
        s = self.store()
        s.put('tvmaze', ('old',), 1, stored_at=time.time() - 1000)
        s.put('tvmaze', ('new',), 2)
        s.close()
        again = self.store(max_age=500)
        self.assertEqual(again.rows(), 1)

    def test_other_format_version_starts_over(self):
        s = self.store()
        s.put('tvmaze', ('k',), 1)
        s._conn.execute("UPDATE meta SET value='1' WHERE name='format'")
        s.close()
        again = self.store()
        self.assertTrue(again.enabled)
        self.assertEqual(again.rows(), 0)
        again.put('tvmaze', ('k',), 2)
        self.assertEqual(again.get('tvmaze', ('k',), 60)[1], 2)
        self.assertEqual(again._conn.execute('PRAGMA auto_vacuum')
                         .fetchone()[0], 2)          # incremental

    def test_damaged_file_is_set_aside(self):
        with open(self.path, 'wb') as fh:
            fh.write(b'this is not a database' * 100)
        with self.assertLogs('tvmaze_provider.cache_store', 'WARNING'):
            s = self.store()
        self.assertTrue(s.enabled)
        self.assertTrue(os.path.exists(self.path + '.bad'))
        s.put('tvmaze', ('k',), 1)
        self.assertEqual(s.get('tvmaze', ('k',), 60)[1], 1)

    def test_unusable_path_means_memory_only(self):
        blocker = os.path.join(self.dir, 'afile')
        with open(blocker, 'w') as fh:
            fh.write('x')
        with self.assertLogs('tvmaze_provider.cache_store', 'WARNING'):
            s = self.store(os.path.join(blocker, 'cache.db'))
        self.assertFalse(s.enabled)
        self.assertIn('cannot use', s.error)
        s.put('tvmaze', ('k',), 1)            # no exception
        self.assertIsNone(s.get('tvmaze', ('k',), 60))
        self.assertFalse(s.stats()['enabled'])

    @unittest.skipIf(os.name == 'nt' or os.geteuid() == 0,
                     'folder permissions mean something only for non-root '
                     'on Linux')
    def test_read_only_folder_says_what_to_fix(self):
        folder = os.path.join(self.dir, 'ro')
        os.mkdir(folder)
        os.chmod(folder, 0o555)
        self.addCleanup(os.chmod, folder, 0o755)
        with self.assertLogs('tvmaze_provider.cache_store', 'WARNING'):
            s = self.store(os.path.join(folder, 'cache.db'))
        self.assertFalse(s.enabled)
        self.assertIn('is not writable by uid', s.error)

    def test_failure_while_running_turns_it_off(self):
        s = self.store()
        s._conn.close()                     # anything SQLite might throw
        with self.assertLogs('tvmaze_provider.cache_store', 'WARNING'):
            s.put('tvmaze', ('k',), 1)
        self.assertFalse(s.enabled)
        self.assertIn('write failed', s.error)
        self.assertIsNone(s.get('tvmaze', ('k',), 60))

    def test_threads(self):
        import threading
        s = self.store()
        errors = []

        def work(t):
            try:
                for n in range(200):
                    s.put('tvmaze', ('k', t, n), {'n': n})
                    got = s.get('tvmaze', ('k', t, n), 60)
                    if got is None or got[1] != {'n': n}:
                        errors.append((t, n, got))
            except Exception as exc:        # pragma: no cover
                errors.append(exc)
        threads = [threading.Thread(target=work, args=(t,))
                   for t in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertTrue(s.enabled)
        self.assertEqual(s.rows(), 1600)

    def test_stats(self):
        s = self.store()
        s.put('tvmaze', ('k',), 1)
        s.get('tvmaze', ('k',), 60)
        stats = s.stats()
        self.assertEqual((stats['enabled'], stats['entries'],
                          stats['writes'], stats['diskHits']),
                         (True, 1, 1, 1))
        self.assertGreater(stats['bytes'], 0)
        self.assertNotIn('error', stats)


class CacheFileTest(StoreTest.__base__):
    """The memory cache with the file behind it (TVMAZE_CACHE_FILE)."""

    setUp = StoreTest.setUp
    tearDown = StoreTest.tearDown
    store = StoreTest.store

    def cache(self, store):
        return cache_core.Cache(max_entries=50, store=store)

    def restart(self):
        """What a container restart leaves: the file, nothing in memory."""
        for s in self.stores:
            s.close()
        return self.cache(self.store())

    def test_off_by_default(self):
        from tvmaze_provider import cache_store, fanart
        self.assertEqual(tvmaze.config.cache_file, '')
        self.assertIsNone(tvmaze._cache.store)
        self.assertIsNone(fanart._cache.store)
        self.assertIsNone(cache_store.shared(tvmaze.config))

    def test_one_shared_file_two_namespaces(self):
        from tvmaze_provider import cache_store, fanart
        self.assertEqual((tvmaze._cache.namespace, fanart._cache.namespace),
                         ('tvmaze', 'fanart'))
        cfg = mock.Mock(cache_file=self.path, cache_file_max_mb=3,
                        cache_ttl=1, theme_cache_ttl=2, episode_cache_ttl=3,
                        negative_cache_ttl=4, fanart_cache_ttl=5)
        with mock.patch.dict(cache_store._shared, clear=True):
            first = cache_store.shared(cfg)
            self.stores.append(first)
            self.assertIs(cache_store.shared(cfg), first)
            self.assertEqual(first.max_age, 5)
            self.assertEqual(first.max_bytes, 3 * 1024 * 1024)

    def test_entry_survives_a_restart(self):
        c = self.cache(self.store())
        c.put(('series/78874', ()), {'name': 'Firefly'})
        c = self.restart()
        self.assertEqual(c.get(('series/78874', ()), 60), {'name': 'Firefly'})
        self.assertEqual((c.hits, c.misses), (1, 0))
        # Now in memory: the second read doesn't touch the file.
        disk = self.stores[-1].disk_hits
        self.assertEqual(c.get(('series/78874', ()), 60), {'name': 'Firefly'})
        self.assertEqual(self.stores[-1].disk_hits, disk)

    def test_restart_does_not_make_anything_younger(self):
        s = self.store()
        s.put('tvmaze', ('k',), 'v', stored_at=time.time() - 100)
        c = self.restart()
        self.assertIs(c.get(('k',), 50), cache_core.MISSING)
        self.assertEqual(c.get(('k',), 200), 'v')
        # Copied into memory with its first-stored time, not now.
        self.assertLess(c._data[('k',)][0], time.time() - 99)
        self.assertIs(c.get(('k',), 50), cache_core.MISSING)

    def test_known_missing_survives_a_restart(self):
        c = self.cache(self.store())
        c.put(('series/1', ()), cache_core.NEGATIVE)
        c = self.restart()
        self.assertIs(c.get(('series/1', ()), 60), cache_core.NEGATIVE)
        self.assertEqual(c.negative_hits, 1)

    def test_clear_empties_the_file_too(self):
        s = self.store()
        s.put('fanart', ('tv/1',), {'x': 1})
        c = self.cache(s)
        c.put(('k',), 1)
        c.clear()
        self.assertIsNone(s.get('tvmaze', ('k',), 60))
        self.assertIsNotNone(s.get('fanart', ('tv/1',), 60))

    def test_file_failing_leaves_memory_working(self):
        s = self.store()
        c = self.cache(s)
        s._conn.close()
        with self.assertLogs('tvmaze_provider.cache_store', 'WARNING'):
            c.put(('k',), 1)
        self.assertFalse(s.enabled)
        self.assertEqual(c.get(('k',), 60), 1)
        self.assertIs(c.get(('other',), 60), cache_core.MISSING)

    def test_client_skips_tvmaze_after_a_restart(self):
        # Through the real get_json path: fetched once, then a restart,
        # then served from the file with no call to TVmaze, which would
        # otherwise spend the rate limit fetching it all again.
        class Resp(object):
            status_code = 200
            headers = {}

            def json(self):
                return {'id': 180, 'name': 'Firefly'}
        session = mock.Mock()
        session.get.return_value = Resp()
        with mock.patch.object(tvmaze, '_session', lambda: session), \
                mock.patch.object(tvmaze, '_cache', self.cache(self.store())):
            self.assertEqual(tvmaze.show(180)['name'], 'Firefly')
            self.assertEqual(session.get.call_count, 1)
            tvmaze._cache = self.restart()
            self.assertEqual(tvmaze.show(180)['name'], 'Firefly')
            self.assertEqual(session.get.call_count, 1)
            self.assertEqual(tvmaze._cache.upstream_calls, 0)

    def health(self, cache):
        from tvmaze_provider import app as app_mod
        with mock.patch.object(tvmaze, '_cache', cache):
            with self.assertLogs('tvmaze_provider.app', 'INFO') as logs:
                client = app_mod.create_app().test_client()
            body = client.get('/health').get_json()
        return body['cache']['file'], '\n'.join(logs.output)

    def test_health_says_off_by_default(self):
        info, logs = self.health(cache_core.Cache())
        self.assertEqual(info, {'enabled': False})
        self.assertNotIn('cache file', logs)
        self.assertNotIn('TVMAZE_CACHE_FILE', logs)

    def test_health_and_startup_with_the_file(self):
        s = self.store()
        s.put('tvmaze', ('k',), 1)
        info, logs = self.health(self.cache(s))
        self.assertTrue(info['enabled'])
        self.assertEqual((info['entries'], info['path']), (1, s.path))
        self.assertGreater(info['bytes'], 0)
        self.assertIn('cache file %s: 1 entries' % s.path, logs)

    def test_health_and_startup_say_why_it_is_off(self):
        blocker = os.path.join(self.dir, 'afile')
        with open(blocker, 'w') as fh:
            fh.write('x')
        with self.assertLogs('tvmaze_provider.cache_store', 'WARNING'):
            s = self.store(os.path.join(blocker, 'cache.db'))
        info, logs = self.health(self.cache(s))
        self.assertFalse(info['enabled'])
        self.assertIn('cannot use', info['error'])
        self.assertIn('TVMAZE_CACHE_FILE is set but not in use', logs)

    def test_windows_puts_a_plain_name_next_to_the_exe(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            'launcher', os.path.join(os.path.dirname(__file__), '..',
                                     'windows', 'launcher.py'))
        launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launcher)
        exe = os.path.abspath(self.dir)
        elsewhere = os.path.join(exe, 'other', 'c.db')
        for value, want in (('tvmaze-cache.db',
                             os.path.join(exe, 'tvmaze-cache.db')),
                            (elsewhere, elsewhere), ('', '')):
            with mock.patch.dict(os.environ, {'TVMAZE_CACHE_FILE': value}):
                launcher.resolve_cache_file(exe)
                self.assertEqual(os.environ['TVMAZE_CACHE_FILE'], want, value)
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop('TVMAZE_CACHE_FILE', None)
            launcher.resolve_cache_file(exe)
            self.assertNotIn('TVMAZE_CACHE_FILE', os.environ)
        # The template the exe writes mentions the setting once.
        template = os.path.join(self.dir, 'tvmaze-provider.env')
        launcher.write_template(template)
        with open(template, encoding='utf-8') as fh:
            self.assertEqual(fh.read().count('#TVMAZE_CACHE_FILE='), 1)


# ------------------------------------------------- Plex and TMDB (1.3.0)

class Resp(object):
    def __init__(self, status, body=None):
        self.status_code, self.body = status, body

    def json(self):
        return self.body


class FakeHttp(object):
    """A requests.Session stand-in answering from a test's methods, and
    keeping every call (method, url, params or json, headers)."""

    def __init__(self, test, name):
        self.test, self.name = test, name

    def get(self, url, params=None, headers=None, timeout=None):
        self.test.calls.append((self.name, 'GET', url, dict(params or {}),
                                dict(headers or {})))
        return getattr(self.test, self.name + '_get')(url, params or {})

    def post(self, url, params=None, json=None, headers=None, timeout=None):
        self.test.calls.append((self.name, 'POST', url, dict(json or {}),
                                dict(headers or {})))
        return getattr(self.test, self.name + '_post')(json or {})


PLEX_SHOW_KEY = '5d9c086c7d06d9001ffd27aa'
PLEX_SEASON_KEY = '5d9c09de08fddd001f2afb4c'
PLEX_EP_KEY = '5d9c127e4eefaa001f6449c2'
ID = 'tv.plex.agents.custom.tvmaze'


def plex_show(title='Yellow Mirror', year=2026, guids=None):
    return {'ratingKey': PLEX_SHOW_KEY, 'type': 'show',
            'key': '/library/metadata/%s/children' % PLEX_SHOW_KEY,
            'guid': 'plex://show/%s' % PLEX_SHOW_KEY, 'title': title,
            'year': year, 'summary': 'A show.',
            'Guid': guids if guids is not None else [{'id': 'tmdb://9001'}],
            'Similar': [{'tag': 'x'}], 'userState': True}


# TMDB's answers for a show TVmaze doesn't have, trimmed.
TMDB_SHOW = {
    'id': 9001, 'name': 'Yellow Mirror', 'original_name': 'Yellow Mirror',
    'first_air_date': '2026-03-01', 'overview': 'Stories.',
    'tagline': 'Look closer.', 'vote_average': 7.84, 'vote_count': 12,
    'networks': [{'name': 'Channel 9'}], 'genres': [{'name': 'Drama'}],
    'origin_country': ['GB'], 'episode_run_time': [45],
    'external_ids': {'imdb_id': 'tt9000001', 'tvdb_id': 400001},
    'content_ratings': {'results': [{'iso_3166_1': 'US', 'rating': 'TV-MA'},
                                    {'iso_3166_1': 'GB', 'rating': '15'}]},
    'aggregate_credits': {'cast': [{'name': 'Ann Actor', 'roles': [
        {'character': 'Ada'}]}]},
    'credits': {'crew': [{'name': 'Wes Writer', 'job': 'Writer'}]},
    'poster_path': '/p.jpg', 'backdrop_path': '/b.jpg',
    'images': {'posters': [{'file_path': '/p.jpg'}],
               'backdrops': [{'file_path': '/b.jpg'}], 'logos': []},
    'seasons': [{'season_number': 1, 'name': 'Season 1',
                 'episode_count': 2, 'air_date': '2026-03-01'}],
}
TMDB_SEASON = {'name': 'Season 1', 'episodes': [
    {'episode_number': 1, 'name': 'Pilot', 'air_date': '2026-03-01',
     'vote_average': 8.1, 'vote_count': 5,
     'guest_stars': [{'name': 'Gus Guest', 'character': 'Mo'}]},
    {'episode_number': 2, 'name': 'Two', 'air_date': '2026-03-08',
     'vote_average': 0, 'vote_count': 0}]}
# Firefly on TMDB: its tagline, rating, and an episode's.
TMDB_FIREFLY = {'id': 1437, 'name': 'Firefly', 'tagline': 'Shiny.',
                'vote_average': 8.3, 'vote_count': 2000}
TMDB_FIREFLY_S1 = {'episodes': [
    {'episode_number': 1, 'air_date': '2002-10-01', 'vote_average': 7.6,
     'vote_count': 40},
    {'episode_number': 11, 'air_date': '2002-12-21', 'vote_average': 8.9,
     'vote_count': 40}]}


class SourcesTest(unittest.TestCase):
    """Plex's and TMDB's sessions faked; TVmaze stubbed with Firefly."""

    def setUp(self):
        from tvmaze_provider import app as app_mod, enrich, plexmeta, \
            tmdbmeta
        self.enrich, self.plexmeta, self.tmdbmeta = enrich, plexmeta, tmdbmeta
        self.calls = []
        self.tvmaze_rows = []
        for cache in (enrich, tmdbmeta):
            cache._cache.clear()
        stub = stub_client(search=lambda q: [dict(r) for r in
                                             self.tvmaze_rows])
        patches = [
            stub,
            mock.patch.object(plexmeta, '_session', FakeHttp(self, 'plex')),
            mock.patch.object(tmdbmeta, '_session', FakeHttp(self, 'tmdb')),
            mock.patch.multiple(config, plex_token='tok', tmdb_key='key',
                                fallback_order=['tmdb', 'plex'],
                                rating_sources=['plex', 'tmdb'],
                                episode_main_cast=False),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        plexmeta._warned.clear()
        tmdbmeta._warned.clear()
        self.client = app_mod.create_app().test_client()

    # Plex's service, as far as these tests need it.
    plex_records = {}

    def plex_post(self, body):
        if body.get('guid') in self.plex_records:
            return Resp(200, {'MediaContainer': {'Metadata': [
                {'guid': 'plex://show/%s' % PLEX_SHOW_KEY}]}})
        if body.get('title') == 'Yellow Mirror':
            return Resp(200, {'MediaContainer': {'Metadata': [plex_show()]}})
        if body.get('type') == 3:
            return Resp(200, {'MediaContainer': {'Metadata': [{
                'ratingKey': PLEX_SEASON_KEY, 'type': 'season', 'index': 1,
                'guid': 'plex://season/%s' % PLEX_SEASON_KEY,
                'parentGuid': 'plex://show/%s' % PLEX_SHOW_KEY,
                'parentKey': '/library/metadata/%s' % PLEX_SHOW_KEY}]}})
        return Resp(200, {'MediaContainer': {'Metadata': []}})

    def plex_get(self, url, params):
        if url.endswith('/library/metadata/%s' % PLEX_SHOW_KEY):
            record = next(iter(self.plex_records.values()), None) or \
                plex_show()
            return Resp(200, {'MediaContainer': {
                'identifier': 'tv.plex.provider.metadata',
                'librarySectionID': 'home', 'Metadata': [record]}})
        if url.endswith('/children'):
            return Resp(200, {'MediaContainer': {'size': 1, 'Metadata': [
                {'ratingKey': PLEX_SEASON_KEY,
                 'key': '/library/metadata/%s/children' % PLEX_SEASON_KEY,
                 'parentRatingKey': PLEX_SHOW_KEY}]}})
        return Resp(404, {})

    # TMDB, likewise.
    def tmdb_post(self, body):
        return Resp(405)

    def tmdb_get(self, url, params):
        path = url.split('/3/', 1)[-1]
        if path == 'search/tv' and params.get('query') == 'Yellow Mirror':
            return Resp(200, {'results': [{
                'id': 9001, 'name': 'Yellow Mirror',
                'first_air_date': '2026-03-01', 'overview': 'Stories.'}]})
        if path == 'search/tv':
            return Resp(200, {'results': []})
        if path == 'tv/9001':
            return Resp(200, TMDB_SHOW)
        if path == 'tv/9001/season/1':
            return Resp(200, TMDB_SEASON)
        if path == 'find/78874' and \
                params.get('external_source') == 'tvdb_id':
            return Resp(200, {'tv_results': [{'id': 1437}]})
        if path == 'tv/1437':
            return Resp(200, TMDB_FIREFLY)
        if path == 'tv/1437/season/1':
            return Resp(200, TMDB_FIREFLY_S1)
        return Resp(404, {})

    def post(self, status=200, **hints):
        r = self.client.post('/tvmaze/library/metadata/matches', json=hints)
        self.assertEqual(r.status_code, status, r.get_json())
        return r.get_json()['MediaContainer']['Metadata']

    def get(self, path, status=200):
        r = self.client.get('/tvmaze' + path)
        self.assertEqual(r.status_code, status, r.get_json())
        return r.get_json()

    def sent(self, source=None, method=None):
        return [c for c in self.calls
                if (source is None or c[0] == source) and
                (method is None or c[1] == method)]


class FallbackTest(SourcesTest):
    """Fix Match lists TMDB's and Plex's results for a show TVmaze doesn't
    have (TVMAZE_FALLBACK), and such a show is served from there. From
    TheTVDB-Provider 1.4.0."""

    def keys(self, items):
        return [(i['ratingKey'], i['score']) for i in items]

    def test_fix_match_lists_tmdb_then_plex_below_a_sure_tvmaze_match(self):
        # TVmaze offers only Black Mirror, a guess.
        self.tvmaze_rows = [row(305, 'Black Mirror', 2011, 'GB')]
        found = self.post(type=2, title='Yellow Mirror', year=2026, manual=1)
        # TMDB first (81), then Plex's same show left out: it carries the
        # same TMDB id. TVmaze's guess last.
        self.assertEqual(self.keys(found), [('tmdbs-9001', 81),
                                            ('show-305', 50)])
        self.assertTrue(found[0]['summary'].startswith('[From TMDB] '))
        with mock.patch.object(config, 'fallback_order', ['plex', 'tmdb']):
            found = self.post(type=2, title='Yellow Mirror', year=2026,
                              manual=1)
        self.assertEqual(self.keys(found)[0], ('plex-' + PLEX_SHOW_KEY, 81))
        self.assertTrue(found[0]['summary'].startswith('[From Plex] '))
        self.assertNotIn('Similar', found[0])
        self.assertEqual(found[0]['guid'],
                         '%s://show/plex-%s' % (ID, PLEX_SHOW_KEY))

    def test_never_in_an_automatic_match(self):
        self.tvmaze_rows = [row(305, 'Black Mirror', 2011, 'GB')]
        self.assertEqual(self.post(type=2, title='Yellow Mirror', year=2026),
                         [])
        self.assertEqual(self.calls, [])

    def test_not_when_tvmaze_has_a_sure_match(self):
        self.tvmaze_rows = [row(77, 'Yellow Mirror', 2026, 'GB')]
        found = self.post(type=2, title='Yellow Mirror', year=2026, manual=1)
        self.assertEqual([i['ratingKey'] for i in found], ['show-77'])
        self.assertEqual(self.sent('plex', 'POST'), [])
        self.assertEqual([c for c in self.sent('tmdb')
                          if 'search' in c[2]], [])

    def test_off_or_without_keys_lists_nothing_extra(self):
        for patch in ({'fallback_order': []}, {'plex_token': '',
                                               'tmdb_key': ''}):
            self.calls.clear()
            with mock.patch.multiple(config, **patch):
                found = self.post(type=2, title='Yellow Mirror', year=2026,
                                  manual=1)
            self.assertEqual(found, [], patch)
            self.assertEqual([c for c in self.calls if 'search' in c[2] or
                              c[1] == 'POST'], [], patch)

    def test_leftover_ids_are_not_sent_to_plex(self):
        with mock.patch.object(config, 'fallback_order', ['plex']):
            self.post(type=2, title='Yellow Mirror', year=2026, manual=1,
                      guid='imdb://tt0087167')
        body = self.sent('plex', 'POST')[-1][3]
        self.assertNotIn('guid', body)
        self.assertEqual(body['title'], 'Yellow Mirror')

    def test_a_tmdb_show_is_served_from_tmdb(self):
        show = self.get('/library/metadata/tmdbs-9001?X-Plex-Country=GB')[
            'MediaContainer']['Metadata'][0]
        self.assertEqual(show['guid'], '%s://show/tmdbs-9001' % ID)
        self.assertEqual(show['title'], 'Yellow Mirror')
        self.assertEqual(show['contentRating'], 'gb/15')
        self.assertEqual(show['tagline'], 'Look closer.')
        self.assertIn({'id': 'tmdb://9001'}, show['Guid'])
        self.assertEqual(show['Rating'], [{
            'image': 'themoviedb://image.rating', 'type': 'audience',
            'value': 7.8}])
        seasons = self.get('/library/metadata/tmdbs-9001/children')[
            'MediaContainer']['Metadata']
        self.assertEqual([s['ratingKey'] for s in seasons], ['tmdbs-9001-s1'])
        eps = self.get('/library/metadata/tmdbs-9001-s1/children')[
            'MediaContainer']['Metadata']
        self.assertEqual([(e['ratingKey'], e['title']) for e in eps],
                         [('tmdbs-9001-s1-e1', 'Pilot'),
                          ('tmdbs-9001-s1-e2', 'Two')])
        self.assertEqual(eps[0]['Rating'][0]['value'], 8.1)
        self.assertNotIn('Rating', eps[1])
        self.assertEqual(eps[0]['Role'][0]['tag'], 'Gus Guest')
        art = self.get('/library/metadata/tmdbs-9001/images')[
            'MediaContainer']['Image']
        self.assertIn('coverPoster', [a['type'] for a in art])
        self.get('/library/metadata/tmdbs-404', 404)

    def test_season_and_episode_of_a_tmdb_show_come_from_tmdb(self):
        parent = '%s://show/tmdbs-9001' % ID
        season = self.post(type=3, index=1, parentGuid=parent)
        self.assertEqual(self.keys(season), [('tmdbs-9001-s1', 100)])
        ep = self.post(type=4, index=1, parentIndex=1,
                       grandparentGuid=parent)
        self.assertEqual(self.keys(ep), [('tmdbs-9001-s1-e1', 100)])

    def test_rematch_by_our_tmdb_guid_only_if_it_fits(self):
        guid = '%s://show/tmdbs-9001' % ID
        self.assertEqual(self.keys(self.post(type=2, title='Yellow Mirror',
                                             year=2026, guid=guid)),
                         [('tmdbs-9001', 100)])
        # The guid an earlier match left on an item that isn't this show.
        self.tvmaze_rows = [row(180, 'Firefly', 2002, 'US')]
        self.assertEqual(self.post(type=2, title='Firefly', year=2002,
                                   guid=guid)[0]['ratingKey'], 'show-180')

    def test_a_plex_show_is_served_from_plex_with_keys_pointing_here(self):
        mc = self.get('/library/metadata/plex-%s?X-Plex-Language=en-US'
                      % PLEX_SHOW_KEY)['MediaContainer']
        self.assertEqual(mc['identifier'], ID)
        self.assertNotIn('librarySectionID', mc)
        self.assertEqual(mc['Metadata'][0]['ratingKey'],
                         'plex-' + PLEX_SHOW_KEY)
        # The token goes in a header, never in the URL.
        call = self.sent('plex', 'GET')[-1]
        self.assertEqual(call[3], {'X-Plex-Language': 'en-US'})
        self.assertEqual(call[4].get('X-Plex-Token'), 'tok')
        season = self.get('/library/metadata/plex-%s/children'
                          % PLEX_SHOW_KEY)['MediaContainer']['Metadata'][0]
        self.assertEqual(season['ratingKey'], 'plex-' + PLEX_SEASON_KEY)
        self.assertEqual(season['key'], '/library/metadata/plex-%s/children'
                         % PLEX_SEASON_KEY)
        self.get('/library/metadata/plex-%s' % ('0' * 24), 404)

    def test_season_of_a_plex_show_comes_from_plex(self):
        found = self.post(type=3, index=1,
                          parentGuid='%s://show/plex-%s' % (ID, PLEX_SHOW_KEY))
        body = self.sent('plex', 'POST')[-1][3]
        self.assertEqual(body['parentGuid'], 'plex://show/' + PLEX_SHOW_KEY)
        self.assertEqual(found[0]['ratingKey'], 'plex-' + PLEX_SEASON_KEY)
        self.assertEqual(found[0]['parentGuid'],
                         '%s://show/plex-%s' % (ID, PLEX_SHOW_KEY))

    def test_rematch_by_our_plex_guid_only_if_it_fits(self):
        guid = '%s://show/plex-%s' % (ID, PLEX_SHOW_KEY)
        self.assertEqual(self.keys(self.post(type=2, title='Yellow Mirror',
                                             year=2026, guid=guid)),
                         [('plex-' + PLEX_SHOW_KEY, 100)])
        self.tvmaze_rows = [row(180, 'Firefly', 2002, 'US')]
        self.assertEqual(self.post(type=2, title='Firefly', year=2002,
                                   guid=guid)[0]['ratingKey'], 'show-180')

    def test_the_keys_are_never_in_a_url_or_a_log_line(self):
        import logging
        import requests

        class Broken(object):
            def get(self, url, params=None, headers=None, timeout=None):
                full = requests.Request('GET', url, params=params).prepare()
                raise requests.ConnectionError('failed: %s' % full.url)

            def post(self, url, params=None, json=None, headers=None,
                     timeout=None):
                full = requests.Request('POST', url, params=params).prepare()
                raise requests.ConnectionError('failed: %s' % full.url)
        with mock.patch.object(self.plexmeta, '_session', Broken()), \
                mock.patch.object(self.tmdbmeta, '_session', Broken()), \
                mock.patch.object(config, 'tmdb_key', 'sekrit'), \
                self.assertLogs('tvmaze_provider', level=logging.DEBUG) \
                as logs:
            self.assertEqual(self.plexmeta.get('/library/metadata/x',
                                               {'X-Plex-Token': 'other'}),
                             (503, None))
            self.assertEqual(self.plexmeta.match(
                {'type': 2, 'title': 'Yellow Mirror'}, ID), [])
            self.assertIsNone(self.tmdbmeta.get('tv/1'))
        text = '\n'.join(logs.output)
        self.assertNotIn('tok', text.replace('Token', ''))
        self.assertNotIn('other', text)
        self.assertNotIn('sekrit', text)

    def test_a_refused_key_is_one_warning(self):
        import logging
        self.plex_post = lambda body: Resp(401, {})
        with self.assertLogs('tvmaze_provider.plexmeta', logging.INFO) as logs:
            self.plexmeta.match({'type': 2, 'title': 'A'}, ID)
            self.plexmeta.match({'type': 2, 'title': 'B'}, ID)
        self.assertEqual(len([l for l in logs.output
                              if l.startswith('WARNING')]), 1)


class EnrichTest(SourcesTest):
    """Ratings, taglines and theme songs for TVmaze's own shows, from Plex
    and TMDB (from TheTVDB-Provider's :dev)."""

    def setUp(self):
        super().setUp()
        # Plex's record for Firefly, found by its TheTVDB id.
        self.plex_records = {'tvdb://78874': {
            'guid': 'plex://show/%s' % PLEX_SHOW_KEY, 'title': 'Firefly',
            'Guid': [{'id': 'tvdb://78874'}, {'id': 'imdb://tt0303461'}],
            'theme': 'https://tvthemes.plexapp.com/x.mp3?verify=1',
            'Rating': [
                {'image': 'imdb://image.rating', 'type': 'audience',
                 'value': 8.94},
                {'image': 'rottentomatoes://image.rating.ripe',
                 'type': 'critic', 'value': 7.6},
                {'image': 'someone://else', 'type': 'audience',
                 'value': 1}]}}

    def show(self):
        return self.get('/library/metadata/show-180')['MediaContainer'][
            'Metadata'][0]

    def test_plex_ratings_theme_and_tmdb_tagline(self):
        show = self.show()
        self.assertEqual(show['Rating'], [
            {'image': 'imdb://image.rating', 'type': 'audience',
             'value': 8.9},
            {'image': 'rottentomatoes://image.rating.ripe',
             'type': 'critic', 'value': 7.6}])
        self.assertEqual(show['theme'],
                         'https://tvthemes.plexapp.com/x.mp3?verify=1')
        self.assertEqual(show['tagline'], 'Shiny.')
        # Plex was asked by the TheTVDB id alone, never by title.
        body = self.sent('plex', 'POST')[0][3]
        self.assertEqual(body, {'type': 2, 'guid': 'tvdb://78874'})

    def test_tmdb_rating_when_plex_has_none(self):
        self.plex_records = {}
        show = self.show()
        self.assertEqual(show['Rating'], [{
            'image': 'themoviedb://image.rating', 'type': 'audience',
            'value': 8.3}])
        with mock.patch.object(config, 'rating_sources', ['plex']):
            self.enrich.cache_clear()
            self.assertNotIn('Rating', self.show())

    def test_plex_record_must_list_the_same_id(self):
        # A near miss: Plex's top answer for the id is another show.
        self.plex_records = {'tvdb://78874': {
            'guid': 'plex://show/%s' % PLEX_SHOW_KEY, 'title': 'Serenity',
            'Guid': [{'id': 'tvdb://99999'}], 'theme': 'https://x/y.mp3'}}
        show = self.show()
        self.assertNotEqual(show.get('theme'), 'https://x/y.mp3')

    def test_each_switch_turns_its_part_off(self):
        with mock.patch.multiple(config, theme_music=False,
                                 rating_sources=[], tmdb_taglines=False):
            show = self.show()
        for field in ('Rating', 'tagline'):
            self.assertNotIn(field, show)
        self.assertNotIn('tvthemes', show.get('theme', ''))

    def test_without_keys_nothing_is_asked(self):
        with mock.patch.multiple(config, plex_token='', tmdb_key=''):
            show = self.show()
            self.get('/library/metadata/season-180-aired-1/children')
        self.assertEqual(self.calls, [])
        self.assertNotIn('Rating', show)
        self.assertNotIn('tagline', show)

    def test_episode_rating_only_when_tmdb_aired_it_the_same_day(self):
        eps = {e['index']: e for e in self.get(
            '/library/metadata/season-180-aired-1/children')[
            'MediaContainer']['Metadata']}
        self.assertEqual(eps[1]['Rating'], [{
            'image': 'themoviedb://image.rating', 'type': 'audience',
            'value': 7.6}])
        # TMDB's episode 11 aired a day after TVmaze's Serenity.
        self.assertNotIn('Rating', eps[11])
        # Another order: TMDB numbers episodes in aired order only.
        dvd = self.get('/library/metadata/season-180-alt1-1/children')[
            'MediaContainer']['Metadata']
        self.assertFalse(any('Rating' in e for e in dvd))

    def test_a_failing_source_never_fails_the_show(self):
        import requests

        class Broken(object):
            def get(self, *a, **k):
                raise requests.ConnectionError('down')
            post = get
        with mock.patch.object(self.plexmeta, '_session', Broken()), \
                mock.patch.object(self.tmdbmeta, '_session', Broken()):
            show = self.show()
        self.assertEqual(show['ratingKey'], 'show-180')
        self.assertNotIn('Rating', show)


class SlowPatternTest(unittest.TestCase):
    """Code scanning (CodeQL py/polynomial-redos) found patterns that take
    quadratic time on input built for it: a long run of spaces with no
    "&", no bracket, no ":" after it, or many "<" with no ">". Anything on
    the network can post a match. The replacements must give the same
    answers on real titles and stay fast on hostile ones."""

    TITLES = ['Shameless (US)', 'Shameless (US) (2011)', 'Doctor Who (2005)',
              'The Office [UK]', 'Prison Break (Proof of Innocence)',
              'Firefly', 'Firefly ()', '(US)', 'Foo (US) ', 'A (B) (US)',
              'Mixed [US)', 'Odd (a(b)', 'Captain Caveman & Son', '&',
              'Sex&Drugs&Rock&Roll', 'Tom  &  Jerry', 'M*A*S*H',
              'Star Wars: The Clone Wars', 'Avatar - The Last Airbender',
              'Harry Potter: Wizards of Baking', 'A:B', 'Spy x Family',
              'Love/Hate', '1923', 'Shogun (1980) (JP)']

    OLD_TRAILING = re.compile(r'\s*[(\[]([^()\[\]]*)[)\]]\s*$')
    OLD_COUNTRY = re.compile(r'\s*[(\[][A-Z]{2,3}[)\]]\s*$')

    def test_trailing_tag_answers_as_the_old_pattern(self):
        for title in self.TITLES:
            found = self.OLD_TRAILING.search(title)
            want = (found.start(), found.group(1)) if found else None
            self.assertEqual(mapping.trailing_tag(title), want, title)

    def test_country_tags_come_off_as_before(self):
        def old(text):
            text = text.strip()
            while self.OLD_COUNTRY.search(text) and \
                    self.OLD_COUNTRY.sub('', text):
                text = self.OLD_COUNTRY.sub('', text).rstrip()
            return text
        for title in self.TITLES:
            self.assertEqual(mapping.clean_title(title).strip(),
                             mapping.clean_title(old(title)).strip(), title)
        self.assertEqual(mapping.clean_title('Shameless (US)'), 'Shameless')

    def test_ampersand_spellings(self):
        self.assertEqual(mapping.ampersand_as('Captain Caveman & Son', 'and'),
                         'Captain Caveman and Son')
        self.assertEqual(mapping.ampersand_as('Sex&Drugs&Rock&Roll'),
                         'Sex Drugs Rock Roll')
        self.assertEqual(mapping.ampersand_as('Tom  &  Jerry', 'and'),
                         'Tom and Jerry')
        self.assertEqual(mapping.ampersand_as('No ampersand  here'),
                         'No ampersand  here')
        self.assertIn('captaincavemanandson',
                      matching.name_forms('Captain Caveman & Son'))

    def test_title_pieces_as_before(self):
        self.assertEqual(series._title_parts('Star Wars: The Clone Wars'),
                         ['The Clone Wars', 'Star Wars'])
        self.assertEqual(series._title_parts('Avatar - The Last Airbender'),
                         ['The Last Airbender', 'Avatar'])
        self.assertEqual(series._title_parts('Avatar  \u2013  The  Last'),
                         ['The Last', 'Avatar'])
        self.assertEqual(series._title_parts('A:B'), [])
        self.assertEqual(series._title_parts('Spider-Man'), [])

    def test_html_as_before(self):
        self.assertEqual(mapping.clean_html(
            '<p>One <b>two</b></p> <p class="x">Three<br/>four</p>'),
            'One two\n\nThree\nfour')
        self.assertEqual(mapping.clean_html('<p>Tom &amp; Jerry</p>'),
                         'Tom & Jerry')

    def test_id_hints_still_read(self):
        self.assertEqual(mapping.clean_title('Firefly { tvmaze-180 }'),
                         'Firefly')
        self.assertEqual(mapping.clean_title('Firefly {tvdb-78874}'),
                         'Firefly')
        self.assertIn(('imdb', 'tt0303461'), mapping.external_ids(
            {'title': 'Firefly [imdb tt0303461]'}))

    def test_hostile_input_stays_fast(self):
        n = 50000
        cases = [' ' * n, 'a' + ' ' * n + 'b', '<' * n, '[' + ' ' * n,
                 '{' + ' ' * n, 'a' + ' ' * n + ': b', 'tvmaze ' * 5000]
        funcs = (mapping.clean_title, mapping.clean_html, matching.strip_known,
                 matching.name_forms, series._title_parts,
                 lambda s: mapping.hint_year({'title': s}),
                 lambda s: mapping.external_ids({'title': s}))
        t0 = time.perf_counter()
        for fn in funcs:
            for text in cases:
                fn(text)
        # Quadratic, these took minutes; linear, well under a second.
        self.assertLess(time.perf_counter() - t0, 5.0)

    def test_match_hints_are_capped(self):
        self.assertEqual(len(mapping.bounded({'title': 'x' * 5000})['title']),
                         mapping.MAX_HINT)
        self.assertEqual(mapping.bounded({'type': 2, 'manual': 1}),
                         {'type': 2, 'manual': 1})
        with stub_client(search=lambda q: []):
            from tvmaze_provider import app as app_mod
            client = app_mod.create_app().test_client()
            t0 = time.perf_counter()
            resp = client.post('/tvmaze/library/metadata/matches', json={
                'type': 2, 'title': 'a' + ' ' * 10 ** 6 + 'b'})
        self.assertEqual(resp.status_code, 200)
        self.assertLess(time.perf_counter() - t0, 5.0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
