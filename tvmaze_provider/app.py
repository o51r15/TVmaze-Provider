"""Plex custom metadata provider for TVmaze.

One provider, at /tvmaze. Each show lists the orders TVmaze has for it
(aired, plus its alternate lists such as DVD release), and Plex shows
them in that show's Episode ordering setting.

Implements the provider contract documented at
https://developer.plex.tv/pms/  (API Info -> Metadata Providers).

Data from TVmaze (https://www.tvmaze.com), CC BY-SA 4.0.
"""
import logging
import re

from flask import Flask, jsonify, request

from .config import config
from . import fanart, series, tvmaze

log = logging.getLogger(__name__)

PATH = '/tvmaze'
IDENTIFIER_RE = re.compile(r'^tv\.plex\.agents\.custom\.[A-Za-z0-9.]+$')


def identifier_problems():
    """What's wrong with TVMAZE_IDENTIFIER, as log lines; [] when nothing.

    Plex takes a provider with a malformed identifier without complaint
    and then fails every match ("Invalid metadata type (-1)" in its log,
    nothing in the library), which is hard to trace back to the setting.
    From TheTVDB-Provider.
    """
    if IDENTIFIER_RE.match(config.identifier or ''):
        return []
    return ['TVMAZE_IDENTIFIER=%r: Plex needs tv.plex.agents.custom. '
            'followed by letters, numbers and dots only' % config.identifier]


def create_app():
    logging.basicConfig(
        level=getattr(logging, config.log_level.upper(), logging.INFO),
        format='%(asctime)s %(levelname)s %(name)s: %(message)s')

    app = Flask(__name__)
    app.register_blueprint(
        series.make_tv_provider('tvmaze', config.identifier, config.title),
        url_prefix=PATH)

    @app.route('/health')
    def health():
        return jsonify({
            'status': 'ok',
            'apiKeyConfigured': tvmaze.auth_configured(),
            'provider': {'path': PATH, 'identifier': config.identifier,
                         'title': config.title, 'version': config.version},
            'fullOrdersOnly': config.full_orders_only,
            'specials': {'include': config.include_specials,
                         'insignificant': config.insignificant_specials},
            'cache': tvmaze.cache_stats(),
            'fanart': fanart.stats(),
            'selftest': '%s/selftest?q=<show>' % PATH,
            'orders': '/orders?show=<tvmaze show id>',
            'attribution': 'Data from TVmaze (https://www.tvmaze.com), '
                           'CC BY-SA 4.0',
        })

    @app.route('/orders')
    def orders():
        """The orders one show offers, as Plex will list them."""
        show_id = (request.args.get('show') or '').strip()
        if not show_id.isdigit():
            return jsonify({'status': 'error',
                            'error': 'pass ?show=<tvmaze show id>'}), 400
        if not tvmaze.show(show_id):
            return jsonify({'status': 'error',
                            'error': 'show %s not found' % show_id}), 404
        out = []
        for slug, label, kind in series.playable_orders(show_id):
            rows = series.ordered_rows(show_id, slug) or []
            out.append({'id': series.to_plex_order(slug), 'key': slug,
                        'kind': kind, 'label': label,
                        'episodes': len(rows),
                        'seasons': {str(k): v for k, v in sorted(
                            series.seasons_from(rows).items())}})
        return jsonify({'status': 'ok', 'show': int(show_id),
                        'fullOrdersOnly': config.full_orders_only,
                        'orders': out})

    @app.errorhandler(400)
    def bad_request(err):
        return jsonify({'error': 'bad request'}), 400

    @app.errorhandler(404)
    def not_found(err):
        return jsonify({'error': 'not found'}), 404

    @app.errorhandler(500)
    def server_error(err):
        log.exception('unhandled error')
        return jsonify({'error': 'internal error'}), 500

    if config.api_user and not config.api_key or \
            config.api_key and not config.api_user:
        log.warning('TVMAZE_API_USER and TVMAZE_API_KEY go together; with '
                    'only one set, requests go out without credentials')
    elif tvmaze.auth_configured():
        log.info('TVmaze credentials set for %s', config.api_user)
    else:
        log.info('no TVmaze credentials set; using the public API')

    # The file is opened at import, before logging is set up, so its state
    # is said again here where it will be seen.
    store = tvmaze._cache.store
    if store is not None and store.enabled:
        log.info('cache file %s: %d entries kept from before',
                 store.path, store.rows())
    elif store is not None:
        log.error('TVMAZE_CACHE_FILE is set but not in use, so the cache is '
                  'in memory only: %s', store.error)

    for problem in identifier_problems():
        log.error(problem)
    log.info('provider %s registered at %s', config.identifier, PATH)
    return app
