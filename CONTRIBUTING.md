# Contributing

Python 3.9+, standard library only, no build step.

```sh
python3 -m unittest discover -s tests
```

- Code map: `docs/ARCHITECTURE.md`.
- A new vendor with an OpenAI-compatible API is one entry in `PRESETS` in `hub/config.py`.
- Render stored data as text only. No `innerHTML`, no inline styles (CSP).
- Add a test for every failure path you handle.
