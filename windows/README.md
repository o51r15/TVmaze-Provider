# Windows

`tvmaze-provider.exe` is the same provider as the Docker image, in one file,
served by waitress instead of gunicorn. Each release from 1.2.0 on has it
attached as `tvmaze-provider-<version>-windows.exe`.

It isn't code-signed yet, so Windows SmartScreen warns on first run
(**More info → Run anyway**), and some antivirus tools are wary of one-file
Python exes.

## Running it

1. Download the exe from the
   [latest release](https://github.com/o51r15/TVmaze-Provider/releases/latest)
   and put it in a folder of its own. It can keep its versioned name.
2. Run it. TVmaze needs no key, so it starts straight away. The first run
   also writes `tvmaze-provider.env` next to the exe, with every setting
   commented out. Every setting from the Docker `.env` works there, such as
   `FANART_API_KEY` for fanart.tv artwork.
3. In Plex, add `http://<this-pc>:8082/tvmaze` as a provider.

Windows-only settings in `tvmaze-provider.env`:

| Setting | Default | |
|---|---|---|
| `TVMAZE_HOST` | `0.0.0.0` | Address to listen on |
| `PORT` | `8082` | Port to listen on |
| `TVMAZE_LOG_FILE` | `true` | Also log to `tvmaze-provider.log`, rolled at 5 MB, three kept |
| `TVMAZE_LOG_LEVEL` | `INFO` | Same as Docker |

`TVMAZE_CACHE_FILE` works here too. A plain name, like
`TVMAZE_CACHE_FILE=tvmaze-cache.db`, puts the file next to the exe, so the
cache survives a restart.

Change a setting, then close the window and run the exe again. It runs
while its window is open. Windows Firewall asks on first run: allow private
networks if Plex is on another machine.

## Next to the Docker provider

Plex allows one provider per identifier, and the exe starts with the same
one as the Docker image. To run both against one Plex server (to try the
exe, say), give the exe its own identity and port in `tvmaze-provider.env`:

```
TVMAZE_IDENTIFIER=tv.plex.agents.custom.tvmazewin
TVMAZE_TITLE=TVmaze Windows
PORT=8096
```

Without that, Plex says an agent with that name already exists. The
identifier must start with `tv.plex.agents.custom.`, and shows matched
through one identity have to match again under another.

## Building it

`windows\build.bat`, with Python 3.9+ on PATH, or `set PYTHON=<path to python.exe>`
first to pick one (avoid the Microsoft Store Python). It makes a venv in
`windows\.venv`, runs the tests, and writes `windows\dist\tvmaze-provider.exe`.
