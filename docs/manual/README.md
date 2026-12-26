# How the user guides are made

`bash docs/manual/build.sh` starts TagTrail on a temporary sample database, takes the pictures, and writes
`docs/TagTrail-manual.pdf` (Bangla) and `docs/TagTrail-manual-en.pdf` (English). It never touches `tagtrail.db`
and needs no internet.

Needs Python with `requirements.txt`, and Node with `playwright` and its Chromium.
`PYTHON=/path/to/python`, `PORT=8099` and `OUT=folder` can be set.

| File | What it is |
|---|---|
| `content.js` | every word, `[Bangla, English]` side by side, and what each number on a picture means |
| `shots.js` | which page to open for each picture and which elements get a number |
| `demo.py`, `routes.json`, `tiles.js` | the sample bike, tags, costs, papers, roads and map. **Only made-up data** |
| `serve.py` | TagTrail on the sample database, without internet |
| `page.js`, `page.css` | A4 pages, contents, links |
| `build.js`, `build.sh` | puts it together |
| `fonts/` | Noto Sans Bengali and Inter (SIL Open Font License) |

The build stops with a message when a numbered element is no longer on the page, a picture has more numbers than
explanations, an English text is missing, or a link points nowhere. That is the sign that the guide needs an update.

Links: contents line to page, every page back to the contents, and `{@id}` in a text becomes "page N" with a link.
To take only some pictures again: `node docs/manual/shots.js http://localhost:8099 /tmp/shots garage refuel`.
