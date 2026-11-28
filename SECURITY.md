# Security

## Reporting

Open a [private security advisory](https://github.com/o51r15/TVmaze-Provider/security/advisories/new),
or a normal issue if the problem is not sensitive.

## Keep it on your LAN

Plex sends custom metadata providers unauthenticated requests. There is no
provider-side auth in the API yet, and Plex's own guidance is that this is
"fine for development or local-only hosting" and to wait before publishing a
public API.

So this service has no authentication of its own. Anyone who can reach port
8082 can query it, and every query they make counts against TVmaze's rate
limit for your IP. Do not publish it through a reverse proxy, tunnel or port
forward.

## Optional credentials

The provider needs no key. If you set `TVMAZE_API_USER` and `TVMAZE_API_KEY`,
they are read from the environment and are never logged, echoed in a
response, or written to disk. `/health` reports only whether they are set.

Keep them in a `.env` file outside the repository. The shipped `.gitignore`
excludes `.env`, but the safest arrangement is to keep the real file in a
separate deployment directory entirely, so a stray `git add` cannot reach it.

## Scope

This service makes outbound HTTPS calls to TVmaze only. It does not read your
media files, does not write to your library, and stores nothing on disk: the
cache is in process memory and is lost on restart.
