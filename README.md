# tvmaze-provider

A Plex metadata provider for TVmaze, including its DVD release and other alternate episode orders.

A custom metadata provider for Plex Media Server 1.43.0 and later. It serves TVmaze's show, season and episode data to Plex. No API key needed.

[![Build](https://img.shields.io/github/actions/workflow/status/o51r15/TVmaze-Provider/build.yml?label=build)](https://github.com/o51r15/TVmaze-Provider/actions)
[![GHCR](https://img.shields.io/badge/ghcr.io-tvmaze--provider-blue?logo=docker&logoColor=white)](https://github.com/o51r15/TVmaze-Provider/pkgs/container/tvmaze-provider)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

## Why

Plex's built-in TV agents use TMDB, and since 3 December 2026 TheTVDB is gone from Plex as well. TVmaze is a third source with an open API, community-edited data, and its own alternate episode lists. It's a good fit for shows TMDB has wrong, for streaming shows TVmaze tracks closely, and for anyone who wants a TV source that doesn't need a key or a subscription.

## What it does

Plex sends a match request with whatever it knows about a show: title, year, filename, sometimes an id. The provider finds the show on TVmaze and returns the show, its seasons and episodes, with titles, summaries, air dates, runtimes, cast and crew, genres, network and country, posters, backgrounds, season posters and episode stills.

Each show also tells Plex which episode orders it has. That's aired order, plus any alternate list TVmaze has for the show, such as a DVD release order. Plex lists them under the show's **Edit → Advanced → Episode ordering**, and you pick one per show.

Firefly shows the difference:

| Episode ordering | Season 1 starts with | Episodes |
|---|---|---|
| TVmaze (Aired Order) | The Train Job | 14 |
| TVmaze (DVD Release) | Serenity | 14 |

The menu only lists orders that have episodes. Some TVmaze lists stop short of the show, and if you pick one of those, the episodes it's missing come up without metadata. Set `TVMAZE_FULL_ORDERS_ONLY=true` to only list orders that include every episode released so far.

TVmaze has no absolute order. If you need absolute numbering for anime, this isn't the provider for it.

## Features

- Per-show episode ordering through Plex's own menu: aired, DVD release, verbatim, and country, streaming, broadcast or language premiere orders, whichever TVmaze has for the show
- No API key. TVmaze Premium members can add theirs, but nothing needs it
- Matches by TVmaze, TheTVDB or IMDb id as well as by title. `{tvmaze-180}`, `{tvdb-78874}` or `{imdb-tt0303461}` in a folder name pins a show, and the `tvdb://`, `imdb://` and HAMA guids other agents leave behind carry over, so a library moving from another agent keeps its matches. A season that can only be matched by a title several shows share is left unmatched rather than guessed ([Wrong show matched](https://github.com/o51r15/TVmaze-Provider/wiki/Troubleshooting#wrong-show-matched))
- Only a sure match is applied automatically: a show named like the folder and within a year of it. A show TVmaze doesn't have is left unmatched for Fix Match rather than matched to whatever came first, and ids an item kept from an earlier wrong match are only used if they fit it ([Matching](https://github.com/o51r15/TVmaze-Provider/wiki/Troubleshooting#wrong-show-matched))
- Each show's IMDb and TheTVDB ids in its Guid list, which Seerr, Kometa and Tautulli read
- An episode order set by another provider carries over: aired stays aired, and a TheTVDB DVD order picks the show's TVmaze DVD release list if it has one
- Specials in season 0, in air-date order. Recaps and previews, which TVmaze marks as insignificant, are left out unless you ask for them
- A German title with its umlauts written out ("Loewenzahn") matches TVmaze's "Löwenzahn"
- With a [Plex token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/) (`PLEX_TOKEN`): the show's theme song from Plex's own theme library, and the IMDb, Rotten Tomatoes and TMDB ratings Plex's own TV agent shows. Plex's theme library refuses plain requests, so without a token there are no themes
- With a TMDB key (`TMDB_API_KEY`): a tagline for each show, and TMDB's rating for shows Plex has no ratings for and for each episode in aired order
- Fix Match can list results from TMDB and Plex when TVmaze has nothing sure for a title, and a show matched to one is served from there, seasons and episodes too. Only in Fix Match, never automatically, and only with their keys set ([Fix Match fallback](https://github.com/o51r15/TVmaze-Provider/wiki/Configuration#fix-match-fallback))
- Cast, plus crew under their own headings: creators and writers under Writer, directors under Director, executive producers and producers under Producer. The network and its country fill Plex's Network and Country. Each episode lists the show's main cast before its guest stars, as Plex's own TV agent does
- Season posters, summaries and premiere dates, and a season's own name where it has one ("Book One: Water"). With a fanart.tv key, fanart.tv's season posters are added after TVmaze's
- Each episode's guest stars, writers and directors. That costs one TVmaze call per episode, so each request spends at most 30 seconds fetching them and the rest fill in on later refreshes (`TVMAZE_EPISODE_PEOPLE`, `TVMAZE_EPISODE_PEOPLE_BUDGET`)
- Optional fanart.tv artwork. With a free fanart.tv API key, fanart.tv's posters, backgrounds, logos and square art are added to TVmaze's, and Plex lists them under the show's **Edit → Poster / Background / Logo / Square Art**. TVmaze's own poster stays the default. Without a key you get TVmaze's posters and backgrounds only; TVmaze has nothing usable as a logo or square art. Banners aren't sent, since Plex drops them
- Requests paced to stay under TVmaze's rate limit, and a 429 waited out rather than passed on to Plex
- Caching in tiers: an hour for most things, a day for episode lists. Optionally kept in a file too, so a restart or an update doesn't start cold (`TVMAZE_CACHE_FILE`)
- When TVmaze is down, Plex gets a 503 rather than an empty answer. Plex trusts an empty answer and quietly switches the library back to its built-in agent
- A self-test endpoint that walks through search, the show, each order and the mapped output, and tells you which step broke
- Docker images on GHCR for amd64 and arm64, non-root, with a healthcheck, and a Windows exe on each release

## Quick start

### Docker Compose

```bash
mkdir -p ~/tvmaze-provider && cd ~/tvmaze-provider
curl -o docker-compose.yml \
  https://raw.githubusercontent.com/o51r15/TVmaze-Provider/main/docker-compose.yml
docker compose up -d
```

That's all it needs. Settings are optional and go in a `.env` file next to the compose file; [.env.example](.env.example) lists them.

Check it: **http://your-server:8082/tvmaze** should return a `MediaProvider` document, and **http://your-server:8082/tvmaze/selftest?q=Firefly** should come back with `"status": "ok"`.

To update: `docker compose pull && docker compose up -d`

> **Keep it on your LAN.** Plex sends custom providers unauthenticated requests. Plex itself says that's fine for local hosting and advises against a public provider for now.

### Compose file

```yaml
services:
  tvmaze-provider:
    image: ghcr.io/o51r15/tvmaze-provider:latest   # or pin a version, e.g. :1.2.1
    container_name: tvmaze-provider
    restart: unless-stopped
    ports:
      - "8082:8082"        # 8082 so it can sit next to other providers
    environment:
      - TZ=America/New_York
    env_file:
      - path: .env
        required: false
```

`required: false` needs Docker Compose 2.24 or later. On an older version, drop the `env_file` block or create an empty `.env`.

To keep the cache across restarts and updates, mount a folder on `/data` and set `TVMAZE_CACHE_FILE=/data/cache.db`. The container runs as uid 1000, so the folder has to be writable by it; the compose file has the lines, commented out.

### Windows

No Docker? Each release from 1.2.0 has `tvmaze-provider-<version>-windows.exe` attached. Put it in a folder of its own and run it. It needs no key, so it starts straight away and serves on port 8082; its settings go in `tvmaze-provider.env`, which it writes next to itself on first run. [windows/README.md](windows/README.md) has the details, including running it next to the Docker provider.

### From source

```bash
git clone https://github.com/o51r15/TVmaze-Provider.git && cd TVmaze-Provider
pip install -r requirements.txt
python3 wsgi.py                                          # dev
gunicorn --bind 0.0.0.0:8082 --workers 1 --threads 8 wsgi:app
```

Run one worker. The cache and the rate-limit pacer live in process memory, so a second worker means a second cache and a second pacer, and between them they can go over TVmaze's limit. Threads handle the concurrency fine.

## Plex setup

1. **Settings → Metadata Agents → Add Provider**, and enter `http://your-server:8082/tvmaze`
2. **Add Agent**, give it a name, and set the provider you just added as **Primary**
3. Create a **TV Shows** library, or edit one, and pick that agent under **Advanced**
4. To change a show's order: open the show, **Edit → Advanced → Episode ordering**, pick one, save, then **Refresh Metadata**

Your files still need to be numbered for the order you pick. Plex matches files by the `S01E03` in the filename, and a provider can't change that. If your files are numbered in aired order and you switch the show to DVD release order, the DVD titles land on the aired-order files.

Specials work the same way. TVmaze doesn't number them, so the provider numbers them by air date, and that may not match how your season 0 files are named. Set `TVMAZE_INCLUDE_SPECIALS=false` if it gets in the way.

A refresh doesn't re-match. Items that failed to match stay unmatched until a new scan or a manual Fix Match, so Fix Match one show to check things before doing a whole library. Plex also stores each show's list of orders and its artwork, so changes to either only show up after a Refresh Metadata on that show.

For theme songs and ratings, set `PLEX_TOKEN` (and `TMDB_API_KEY` for taglines). Plex's theme library only hands out its themes through Plex's metadata service, which needs a token. A show TVmaze doesn't have can then be matched from TMDB or Plex in Fix Match; it shows up there marked "[From TMDB]" or "[From Plex]".

For fanart.tv artwork, set `FANART_API_KEY` here rather than adding a separate fanart.tv provider to the agent. Plex builds the Edit → Poster, Background, Logo and Square Art lists from the primary provider only, so art from an additional provider can't be picked there.

If the Episode ordering menu lists another provider's orders, that's Plex, not the provider. A combined agent takes the menu from its first provider only, so put TVmaze first. And a show that's in two libraries shares one menu between them, taken from the first copy. [Troubleshooting](https://github.com/o51r15/TVmaze-Provider/wiki/Troubleshooting#the-episode-ordering-menu-shows-another-providers-orders) has the details.

If the new agent isn't in the dropdown, hard-refresh Plex Web (`Ctrl+Shift+R`). The list is cached in the browser.

## Recovering unmatched seasons

Before 1.0.1, a season could fail to match, and Plex then keeps its episodes as "Episode 1", "Episode 2" with no metadata. From 1.0.1 to 1.2.0 such a season could instead go to a different show with the same name, such as a remake. Updating the provider doesn't repair either, because a refresh never re-matches.

For a season on the wrong show, use **Fix Match** on the show in Plex and pick the right one. The provider log names every season it matched by title (`season match: show … found by searching`), which helps find them.

For placeholders, `tools/rematch_unmatched.py` finds every show on the provider's agent with unmatched seasons or episodes and matches it again to the TVmaze show it already has, which brings its seasons and episodes back.

1. Update to 1.2.1.
2. **Restart Plex Media Server.** A season that failed this way can leave a stuck "Updating Metadata" task, and while it's stuck Plex won't answer a re-match.
3. Run the script without `--apply` to see what it would change, then with `--apply` to change it.

It needs your [Plex token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/), read from the `PLEX_TOKEN` variable so it stays out of your shell history. The script never prints it.

With Docker, the script is in the image:

```bash
read -rs PLEX_TOKEN && export PLEX_TOKEN
docker exec -e PLEX_TOKEN tvmaze-provider python tools/rematch_unmatched.py --plex http://<plex-ip>:32400
docker exec -e PLEX_TOKEN tvmaze-provider python tools/rematch_unmatched.py --plex http://<plex-ip>:32400 --apply
```

Outside Docker, run [`tools/rematch_unmatched.py`](tools/rematch_unmatched.py) with Python 3.9 or newer and pass `--provider http://<provider-ip>:8082/tvmaze`. [Troubleshooting](https://github.com/o51r15/TVmaze-Provider/wiki/Troubleshooting#episodes-are-missing-or-files-sit-unmatched) covers Windows, the other options, and which shows the script leaves for Fix Match.

## Configuration

Everything is an environment variable, and none of them are required.

| Variable | Default | What it does |
|---|---|---|
| `TVMAZE_API_USER`, `TVMAZE_API_KEY` | | Optional, for TVmaze Premium members. Both or neither |
| `FANART_API_KEY` | | Optional. Adds fanart.tv's posters, backgrounds, logos and square art |
| `FANART_CLIENT_KEY` | | Optional, a fanart.tv VIP member's personal key |
| `TVMAZE_FULL_ORDERS_ONLY` | `false` | `true` only lists an alternate order if it has every released episode |
| `TVMAZE_INCLUDE_SPECIALS` | `true` | Put specials in season 0 |
| `TVMAZE_INSIGNIFICANT_SPECIALS` | `false` | Include the recaps and previews TVmaze marks as insignificant |
| `TVMAZE_INCLUDE_CREW` | `true` | Creators, writers, directors and producers, each under their own heading |
| `TVMAZE_EPISODE_PEOPLE` | `true` | Guest stars, writers and directors on every episode of a show refresh. One TVmaze call per episode, at most `TVMAZE_EPISODE_PEOPLE_BUDGET` (30) seconds per request |
| `TVMAZE_GUID_IMDB`, `TVMAZE_GUID_TVDB` | `true` | The show's IMDb and TheTVDB ids in its Guid list |
| `TVMAZE_CACHE_FILE` | | A file to keep the cache in as well, such as `/data/cache.db`. Off unless set |
| `PLEX_TOKEN` | | Optional. A Plex token, for theme songs, Plex's ratings and Plex results in Fix Match |
| `TMDB_API_KEY` | | Optional. A TMDB API key or read access token, for taglines, TMDB's ratings and TMDB results in Fix Match |
| `PLEX_THEME_MUSIC` | `true` | The show's theme song from Plex's theme library. Needs `PLEX_TOKEN`. `TVMAZE_THEME_MUSIC`, its old name, still works |
| `PLEX_RATINGS`, `TMDB_RATINGS` | `true` | Ratings from Plex's agents, else TMDB's. Each needs its key |
| `TMDB_TAGLINES` | `true` | A tagline for each show. Needs `TMDB_API_KEY` |
| `TVMAZE_FALLBACK` | `tmdb,plex` | Where Fix Match looks when TVmaze has nothing sure, in order. `off` for nowhere |
| `TVMAZE_EPISODE_MAIN_CAST` | `true` | The show's main cast on every episode, before its guest stars |
| `TVMAZE_MATCH_BY_ID_HINT` | `true` | Use `{tvmaze-…}`, `{tvdb-…}` and `{imdb-…}` hints and other agents' guids |
| `TVMAZE_RATE_LIMIT` | `20` | Calls allowed per `TVMAZE_RATE_WINDOW` seconds (default 10) |

The rest are on the **[Configuration](https://github.com/o51r15/TVmaze-Provider/wiki/Configuration)** wiki page.

## Endpoints

The provider lives at `/tvmaze`: the `MediaProvider` manifest at the root, `POST /library/metadata/matches`, and `/library/metadata/<ratingKey>` with `/children`, `/grandchildren`, `/images` and `/extras`. There's also `/tvmaze/selftest?q=<show>`, and at the top level `/health` (settings and cache counters, nothing secret) and `/orders?show=<tvmaze id>` (the orders one show offers, with episode counts per season).

Plex asks for the show with `episodeOrder=tvmazeAlt1` (or `tvmazeAiring`), then fetches seasons and episodes by key alone, so the order is in the key: `season-180-alt1-1`, `ep-13005-alt1`. The number after `alt` is TVmaze's id for that list.

More on the **[Endpoints](https://github.com/o51r15/TVmaze-Provider/wiki/Endpoints)** page.

## Docker images

| Tag | Built | Changes? |
|---|---|---|
| `ghcr.io/o51r15/tvmaze-provider:dev` | On every push to `main` | Yes, follows the latest commit |
| `ghcr.io/o51r15/tvmaze-provider:latest` | On tagged releases | Yes, follows the newest release |
| `ghcr.io/o51r15/tvmaze-provider:1.2.1` | For that release | No. Pin to this |

Images are built for `linux/amd64` and `linux/arm64`, so the same tag works on a Raspberry Pi, an Apple silicon Mac or an ARM NAS. Image tags have no `v` in front, even though git tags do: `git tag v1.2.1` builds `:1.2.1`. `:dev` is where changes land first and can break.

## Tests

```bash
python3 tests/test_provider.py
```

TVmaze, fanart.tv, Plex and TMDB are stubbed, so the tests run offline and need no keys. They cover matching (every id and guid form, scores and sure-only automatic matches, ids left on an item, and same-named shows using TVmaze's real answers), episode orders and specials, cast and crew, the rate limiter, the cache and its optional file, fanart.tv art, ratings, taglines and themes from Plex and TMDB, the Fix Match fallback, and the repair script.

## Documentation

- **[Configuration](https://github.com/o51r15/TVmaze-Provider/wiki/Configuration)**: every environment variable
- **[Endpoints](https://github.com/o51r15/TVmaze-Provider/wiki/Endpoints)**: the HTTP side
- **[Episode Ordering](https://github.com/o51r15/TVmaze-Provider/wiki/Episode-Ordering)**: how TVmaze's alternate lists get into Plex's menu, and how specials are numbered
- **[Plex Provider API Notes](https://github.com/o51r15/TVmaze-Provider/wiki/Plex-Provider-API-Notes)**: undocumented behaviour, found the hard way
- **[Troubleshooting](https://github.com/o51r15/TVmaze-Provider/wiki/Troubleshooting)**: start here when nothing matches

Outside this repo: Plex's [metadata providers API](https://developer.plex.tv/pms/) (the spec this follows) and its [announcement](https://forums.plex.tv/t/announcement-custom-metadata-providers/934384), the [TVmaze API](https://www.tvmaze.com/api), and [fanart.tv](https://fanart.tv/) for the optional artwork.

## Requirements

- Plex Media Server 1.43.0 or later. Custom metadata providers don't exist before that
- Docker, the Windows exe, or Python 3.9+ to run from source
- Plex has to be able to reach the service over the network

## Related projects

- [TheTVDB-Provider](https://github.com/o51r15/TheTVDB-Provider) is the same kind of provider for TheTVDB. It needs your own TheTVDB API key, and it has the absolute order this one can't offer.

More tools for Plex, Sonarr, Radarr and home servers are on [projects.sickbot.org](https://projects.sickbot.org/).

## Contributing

Bug reports are the most useful thing you can send. [CONTRIBUTING.md](CONTRIBUTING.md) covers what to put in an issue and how to run the tests. [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) applies here. Wrong titles, missing episodes and alternate lists are fixed on [TVmaze](https://www.tvmaze.com/) itself, which anyone can edit.

## License

The code is [MIT](LICENSE). The data comes from [TVmaze](https://www.tvmaze.com/) under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), which means crediting TVmaze and sharing anything built from the data under the same terms. The optional artwork comes from [fanart.tv](https://fanart.tv/) and its contributors, through fanart.tv's API with your own key. This is an independent project, not affiliated with Plex, TVmaze or fanart.tv.
