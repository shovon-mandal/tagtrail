# TagTrail - rules for every change

## Always update the user guides with the app (standing rule from the owner)
Whenever anything a user can see or do changes in the app (a page, a button, a word, a setting, an alert, a default,
a step), update **both** PDF guides in the **same** pull request:

- `docs/TagTrail-manual.pdf` (Bangla) and `docs/TagTrail-manual-en.pdf` (English)
- words: `docs/manual/content.js`, each line has its Bangla and its English side by side; change both
- pictures and their numbers: `docs/manual/shots.js`
- rebuild both: `bash docs/manual/build.sh` (one to two minutes), look at the changed pages, run `python -m unittest tests.test_manual`

Never edit a PDF by hand. How it works: `docs/manual/README.md`.

The app opens the guides from GitHub (`main`), so a merged guide is what the owner sees. Keep the file names.
Every contents line must link to its page and every page back to the contents.

## This repository is public
Only sample data in guides, tests, comments and examples: no real fuel or cost figures, tracker IMEI, phone numbers,
addresses, emails or logins. The sample IMEI is `350000000000017`.

## Other
- Text inside the app is English only.
- The board pulls `main` every 2 minutes and restarts itself, so whatever is merged goes live.
- Tests: `python -m unittest discover -s tests`
