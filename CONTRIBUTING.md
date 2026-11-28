# Contributing

Bug reports and corrections are the most useful thing you can send. Most of
what this provider knows about Plex's API was learned from failures against a
live server, so if you hit behaviour the
[API notes](https://github.com/o51r15/TVmaze-Provider/wiki/Plex-Provider-API-Notes)
get wrong, I'd rather know than not.

## Before opening an issue

Run the self-test with the show that's misbehaving, and list its orders:

```bash
curl -s "http://your-server:8082/tvmaze/selftest?q=Firefly" | python3 -m json.tool
curl -s "http://your-server:8082/orders?show=180" | python3 -m json.tool
curl -s http://your-server:8082/health | python3 -m json.tool
```

None of these contain credentials, so they're safe to paste.

Include those, your Plex version, and the episode order the show is set to.
For a matching problem, set `TVMAZE_LOG_LEVEL=DEBUG` and include the line
showing the hint Plex actually sent. It is usually not the folder name you'd
expect.

If the problem is the data itself (a wrong title, a missing episode, an
alternate list in the wrong order), that gets fixed on TVmaze, which anyone
can edit.

## Development setup

```bash
git clone https://github.com/o51r15/TVmaze-Provider.git
cd TVmaze-Provider
pip install -r requirements.txt
python3 wsgi.py               # dev server on 8082
```

No key is needed. TVmaze's public API is open.

## Tests

```bash
python3 tests/test_provider.py
```

Upstream is stubbed, so they run offline.

Every test in here covers something that broke, either in this provider or
in its TheTVDB sibling, whose Plex-side behaviour this one shares. That is
the bar for new ones too: if you're fixing something, add the test that
would have caught it, and make sure it fails before your fix and passes
after.

Please don't add a test framework. The suite is plain `unittest` so it runs
anywhere with nothing installed.

## Things worth knowing before you change behaviour

These are the constraints that shaped the design. Changing them is fine, but
know what you're trading.

Never turn an upstream failure into an empty success. Plex reads an empty
`200` as authoritative and writes permanent `local://` stubs. Return `503`
or `404` instead.

Run one gunicorn worker with many threads. The cache, the single-flight lock
and the rate-limit pacer are in-process, and a second worker would have its
own of each. The `Dockerfile` explains this at the point where it matters.

Keep within TVmaze's rate limit. The pacer allows 20 calls per 10 seconds by
default, and a 429 is waited out, never cached and never reported to Plex
as "not found".

Credentials never get logged, echoed, or written to disk.

## Style

Plain Python, standard library where it will do, no new runtime dependencies
without a reason that's worth stating in the PR.

Docstrings explain why a thing is the way it is, especially when it looks
wrong. Half the non-obvious code here exists because Plex does something
undocumented, and the comment saying so is the point.

Keep commits focused, one logical change each, and write the subject in the
imperative: "Fix season poster lookup for DVD order", not "fixed stuff".

## Pull requests

Open against `main`. CI builds the image and runs the tests on every push.

Say what broke and how you reproduced it. A PR that fixes a real symptom with
three lines beats a refactor, every time.

## Scope

This provider serves TVmaze metadata to Plex, with episode ordering chosen per
show. Out of scope: other metadata sources, anything that writes to your Plex
library or touches media files, renaming tools (Plex's scanner can't be
influenced by a provider), and provider-side authentication until Plex's API
supports it.

## License

Code contributions are accepted under the [MIT License](LICENSE), same as the
rest of the project. The data the provider serves is TVmaze's, under
CC BY-SA 4.0.
