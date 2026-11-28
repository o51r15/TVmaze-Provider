"""Validate the upstream contract with real API calls.

The failure that matters most is silent: if a provider answers an empty
container, Plex logs 'Primary provider failed to return a result,
skipping item' and quietly reverts the library to its built-in agent.
This walks the whole chain and names the step that broke.
"""
from .config import config
from . import mapping, series, tvmaze


def run(query, identifier=None):
    report = {
        'query': query,
        'identifier': identifier or config.identifier,
        'apiKeyConfigured': tvmaze.auth_configured(),
        'steps': {},
    }
    steps = report['steps']

    def fail(message):
        report['status'] = 'error'
        report['error'] = message
        return report

    # 1. search
    results = tvmaze.search(query)
    if results is None:
        steps['search'] = 'failed'
        return fail('TVmaze search did not answer')
    steps['search'] = {'resultCount': len(results)}
    if not results:
        return fail('search returned nothing for %r' % query)
    show_id = mapping.text_of(results[0].get('id'))
    steps['search'].update({'showId': show_id,
                            'name': mapping.text_of(results[0].get('name'))})

    # 2. show record
    show = tvmaze.show(show_id)
    steps['show'] = 'ok' if show else 'failed'
    if not show:
        return fail('show %s could not be read' % show_id)

    # 3. orders and episodes - the point of the provider
    orders = []
    for slug, label, kind in series.playable_orders(show_id):
        rows = series.ordered_rows(show_id, slug)
        if rows is None:
            return fail('%s order for show %s could not be read'
                        % (label, show_id))
        orders.append({'id': series.to_plex_order(slug), 'label': label,
                       'episodes': len(rows),
                       'seasons': {str(k): v for k, v in sorted(
                           series.seasons_from(rows).items())}})
    steps['orders'] = orders
    aired = series.ordered_rows(show_id, series.AIRED) or []
    if not aired:
        return fail('no aired episodes for show %s' % show_id)

    # 4. the mapped documents Plex will actually receive
    ident = report['identifier']
    item = series.show_to_item(show, ident, [], [], tvmaze.images(show_id),
                               series.season_type_block(show_id))
    sample = series.episode_to_item(aired[0], ident, series.AIRED, show_id,
                                    mapping.text_of(show.get('name')))
    missing = [f for f in ('ratingKey', 'guid', 'type', 'title')
               if not item.get(f)]
    missing += ['episode.%s' % f for f in
                ('ratingKey', 'guid', 'type', 'parentRatingKey',
                 'grandparentRatingKey') if not sample.get(f)]
    steps['mapped'] = {
        'show': {'ratingKey': item.get('ratingKey'),
                 'title': item.get('title'), 'year': item.get('year'),
                 'seasonTypes': [t['id'] for t in
                                 item.get('SeasonType') or []]},
        'firstEpisode': {'ratingKey': sample.get('ratingKey'),
                         'title': sample.get('title'),
                         'parentIndex': sample.get('parentIndex'),
                         'index': sample.get('index')},
        'missingFields': missing,
    }
    if missing:
        return fail('mapped documents are missing: %s' % ', '.join(missing))
    report['status'] = 'ok'
    return report
