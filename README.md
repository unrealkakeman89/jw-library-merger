# JW Library Merger

Merges two JW Library backups (`.jwlibrary` files) into a new one, so that notes, highlights,
tags, bookmarks, answers and playlists from two devices end up together.

Everything runs on your own computer. Nothing is sent anywhere, and your two backups are never
changed.

## Use

You need Python 3.11 or later.

```bash
pip install .
jw-library-merger phone.jwlibrary tablet.jwlibrary merged.jwlibrary
```

This creates two files:

- `merged.jwlibrary`: restore this one in JW Library
- `merged.report.txt`: what was added, and the full text of anything that was dropped

**Restoring a backup replaces everything in the app.** Keep both original backups until you have
checked the result.

### In a browser

`python web/build.py` builds a web page in `web/dist` that runs the same Python code in the
browser, so it also works on a phone. The backups are read on the device and are not uploaded.
Each change to `main` puts the page online at
<https://unrealkakeman89.github.io/jw-library-merger/>, once GitHub Pages is turned on in the
repository settings with **GitHub Actions** as its source. The page includes
[Pyodide](https://pyodide.org), which is licensed under MPL-2.0.

To try it on your computer:

```bash
python web/build.py
python -m http.server --directory web/dist
```

## What happens when both backups differ

| | Kept |
|---|---|
| The same note, edited in both | The most recently edited version |
| Overlapping highlights, same color | Joined into one |
| Overlapping highlights, different colors | The one from the more recently changed backup |
| Different answers in the same field | The one from the more recently changed backup |
| Two bookmarks in the same slot | Both: one moves to a free slot, if there is one |
| Playlists with the same name | Joined into one |

Every version that was dropped is listed in the report.

## Limits

- A backup does not record what you deleted. Something you deleted on only one device comes back.
- A playlist item that you changed on only one device appears twice, once in each version.
- It supports backups with database version 14 to 16. It refuses anything else, including
  tables or columns it does not know, so that no data gets lost unnoticed.

## Development

```bash
pip install -e '.[dev]'
pytest
ruff check .
```

The tests use made-up data. Do not add real backups to this repository, as they contain personal
notes. `.gitignore` excludes them.

This project is not connected to Watch Tower. JW Library is a registered trademark of Watch Tower
Bible and Tract Society of Pennsylvania.
