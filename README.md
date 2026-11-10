# TagTrail

Location history for Google Find Hub Bluetooth tags (tested target: Hoco E101).

Google's Find Hub app only shows the last known location of a tag. TagTrail keeps polling it, stores every report in a local SQLite database and shows the full trail on a map: the path, where the tag stopped, and when it arrived at or left a place.

Everything runs on your own machine. Location reports are end-to-end encrypted by Google and are decrypted locally; nothing is sent to any third-party server.

## Features

- **Trail map** for the last 24 h, 72 h, 7 d, 30 d or a custom range. Older parts of the path fade out; long gaps without reports are dashed.
- **Replay** the trail with a time slider at 1x-16x speed, or replay a single day from the timeline. The map follows the marker and shows where the tag was (place, stop or moving).
- **Stop / parking detection** with adjustable radius and minimum time.
- **Daily timeline** of stops and moves.
- **Named places** (Home, Office ...) that label the stops.
- **Geofence alerts** when a tag arrives at or leaves a place, as browser notifications or phone push via [ntfy](https://ntfy.sh) / any webhook.
- **Multiple tags**, each with its own color.
- **Movement (anti-theft) alert** when a tag moves farther than a set distance.
- **CSV and GPX export**, and a one-click **database backup** in Settings.
- **Live refresh ring** that shows the real countdown to the next data check.
- **Basemaps**: Google Map / Satellite / Hybrid or OpenStreetMap; optional Google Maps Platform key for the official Map Tiles API.
- **New interface**: full-screen map, floating tag chips, a card for the selected tag with a ring that shows how fresh its last sighting is, and app-style bottom navigation.
- **System page** that checks the collector, Google login, every tag, storage and auto-update, and says in plain words what is wrong and how to fix it, with a one-click collector restart.
- **Day view** with previous / next day buttons, and a "where is it now" button on the map.
- Mobile-friendly UI (swipe the bottom sheet), optional password, one-click install on Windows.

## How it works

```
BLE tag  ->  nearby Android phones  ->  Google Find Hub (encrypted)  ->  TagTrail collector  ->  SQLite  ->  map UI
```

The tag has no GPS. It is located when an Android phone passes nearby, so data is sparse and gaps are normal. TagTrail is good for "where was it today", not for live or safety-critical tracking.

There is no official public API for Find Hub. TagTrail uses the open-source [GoogleFindMyTools](https://github.com/leonboe1/GoogleFindMyTools) project by Leon Böttger for authentication and decryption. It is downloaded during setup and is not part of this repository.

## Quick start

**Windows**

1. Download this repository (Code > Download ZIP) and extract it to a permanent folder.
2. Double-click `install.bat`. It installs Python, Chrome and dependencies if needed and creates a Desktop shortcut.
3. Double-click **TagTrail** on the Desktop. The first time, sign in with the Google account that owns the tag.

**Linux / macOS / Raspberry Pi**

```bash
./install.sh
./tagtrail            # real tag
./tagtrail --demo     # sample data, no Google login
```

**Manual**

```bash
pip install flask
python demo_data.py   # optional: sample data
python server.py      # http://localhost:8080
```

For the real tag, clone GoogleFindMyTools into the project folder, install its requirements and run `python collector.py` next to the server. See [SETUP-BN.md](SETUP-BN.md) for the full guide (Bangla-English), including Raspberry Pi / VPS deployment with systemd.

## Android app

`android/` contains a small Android app (APK) that opens your TagTrail server full screen, remembers its address, handles the password and saves CSV/GPX exports to Downloads. The collector still runs on a PC, Raspberry Pi or VPS; the app is the viewer.

The APK is built by GitHub Actions (`.github/workflows/android.yml`) and attached to the **android-latest** release of this repository.

## Project structure

| File | Purpose |
|------|---------|
| `launcher.py` | one-command setup, first login, collector + server |
| `collector.py` | polls Find Hub, decrypts reports, stores new points, checks geofences |
| `db.py` | SQLite schema and queries |
| `analysis.py` | distance, stop detection, geofence logic |
| `events.py` | alerts and push notifications |
| `server.py` | Flask web server and JSON API |
| `static/index.html` | map UI (Leaflet) |
| `demo_data.py` | sample movement around Khulna for trying the UI |

## Privacy and responsible use

- Only track your own belongings. Tracking another person without consent is illegal in most countries.
- `GoogleFindMyTools/Auth/secrets.json` holds your Google tokens and `tagtrail.db` holds your location history. Both are in `.gitignore`; never publish them.
- Pairing the tag with a separate Google account is safer.
- This is an unofficial method and may break if Google changes its login flow.

## Credits

- [GoogleFindMyTools](https://github.com/leonboe1/GoogleFindMyTools) by Leon Böttger
- [Leaflet](https://leafletjs.com) for the map
