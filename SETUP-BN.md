# TagTrail

Hoco E101 (বা যেকোনো Google Find Hub tag) এর location history, path, stop/parking আর alert দেখার জন্য একটা self-hosted webapp.

Google এর app শুধু শেষ location দেখায়। TagTrail প্রতি কয়েক মিনিটে location টেনে এনে SQLite এ জমা রাখে, তারপর map এ পুরো trail দেখায়।

## সহজ install (Windows) - এখান থেকে শুরু করুন

1. zip টা extract করুন, যেমন `D:\TagTrail` এ. (Downloads folder থেকে সরিয়ে একটা স্থায়ী জায়গায় রাখুন.)
2. **`install.bat`** এ double-click করুন. এটা নিজে নিজে:
   - Python না থাকলে install করে (তখন window বন্ধ করে আবার `install.bat` চালাতে বলবে),
   - দরকারি সব package আর GoogleFindMyTools download করে (git লাগে না),
   - Chrome না থাকলে install করে,
   - Desktop এ **TagTrail** আর **TagTrail Demo** shortcut বানায়,
   - চাইলে Windows চালু হলেই TagTrail নিজে চালু হওয়ার ব্যবস্থা করে.
3. Desktop এর **TagTrail** এ double-click করুন.
   - প্রথমবার Chrome খুলবে. যে Google account এ tag add করা, সেটা দিয়ে login করুন. phone এর screen lock PIN চাইলে দিন.
   - এরপর browser এ নিজে থেকেই map খুলবে.
4. কালো window টা খোলা রাখুন (minimize করা যায়). বন্ধ করলে TagTrail ও বন্ধ হবে.

অন্য file গুলো:

| File | কাজ |
|------|-----|
| `TagTrail.bat` | চালু করা (Desktop shortcut এটাই) |
| `TagTrail-demo.bat` | fake data দিয়ে দেখা, login লাগে না |
| `update.bat` | Google কিছু বদলালে GoogleFindMyTools update (login থাকে) |
| `uninstall.bat` | shortcut আর autostart মুছে দেয়. data থাকে |

Real tag চালালে demo data নিজে থেকেই মুছে যায়.

**Linux / macOS / Raspberry Pi:** `./install.sh` একবার, তারপর `./tagtrail` (demo: `./tagtrail --demo`).

নিচের অংশগুলো manual setup আর বিস্তারিত তথ্যের জন্য.

## Android app (APK)

`android/` folder এ একটা Android app আছে. এটা শুধু map দেখায়, collector PC/Pi/VPS এই চলে.

1. project টা GitHub এ push করলে GitHub Actions নিজে APK build করে (৫-১০ মিনিট).
2. repo > **Releases** > **android-latest** থেকে phone এ `TagTrail.apk` download করে install করুন.
3. app খুলে PC এর address দিন, যেমন `http://192.168.0.105:8080` (PC তে `ipconfig` দিয়ে IPv4 দেখুন).
4. পরে address বদলাতে: app এর Settings tab > "Change server address".

## Features

- **Trail map**: 24h / 72h / 7d / 30d / custom range এর পুরো path. পুরনো অংশ হালকা, নতুন অংশ গাঢ় (fade). ২ ঘণ্টার বেশি gap হলে dashed line.
- **Replay**: নিচের bar দিয়ে সময় ধরে scrub করা যায়, বা play চাপলে পুরো trail animate হয় (1x-16x speed). Timeline এ প্রতিটা দিনের পাশে "Replay this day".
- **Movement alert**: Settings এ দূরত্ব দিলে (যেমন 250 m) tag তার চেয়ে বেশি সরলে alert আসে (বাইক চুরি ঠেকাতে).
- **Backup**: Garage > Files > Google Drive backup. হাতে নামাতে একই জায়গায় Download a copy.
- **Stop / parking detection**: লাল number marker. radius আর minimum time Settings থেকে বদলানো যায় (default 60 m / 10 min).
- **Timeline**: দিন অনুযায়ী "Home 18:17 - 08:00", "Moved 10.4 km" এভাবে list. click করলে map সেখানে যায়.
- **Named places**: Home, Office, KUET ইত্যাদি. stop কোনো place এর ভেতরে পড়লে নাম দেখায়. timeline থেকে "Save as a place" দিয়েও বানানো যায়.
- **Alerts (geofence)**: কোনো place এ tag ঢুকলে/বের হলে alert. phone এ push পেতে ntfy.sh topic বা যেকোনো webhook URL দেওয়া যায়. browser notification ও আছে.
- **Multiple tags**: প্রতিটা tag আলাদা color. "map" button দিয়ে একসাথে কয়েকটা tag এর trail দেখা যায়.
- **Export**: CSV এবং GPX download (Google Earth, OsmAnd, Strava ইত্যাদিতে খোলা যায়).
- **Basemap**: Google Map / Satellite / Hybrid, OSM. Maps Platform API key দিলে official Map Tiles API ব্যবহার হয়.
- **Mobile-friendly**: phone এ panel নিচে bottom sheet হয়ে যায়.
- **Password**: `TAGTRAIL_PASSWORD` দিলে login চাইবে (VPS এ চালালে অবশ্যই দিন).
- **Green dot**: আপনার নিজের phone যে report দিয়েছে.

## Files

| File | কাজ |
|------|-----|
| `collector.py` | background poller. Google Find Hub থেকে report এনে locally decrypt করে, নতুন point save করে, alert check করে |
| `db.py` | SQLite schema + helpers (devices, points, places, alerts, settings) |
| `analysis.py` | distance, stop detection, geofence logic |
| `events.py` | alert তৈরি + ntfy/webhook notification |
| `server.py` | Flask server + JSON API |
| `static/index.html` | map UI (Leaflet, locally vendored in `static/vendor/`) |
| `demo_data.py` | Khulna এর fake movement দিয়ে DB ভরে (2টা demo tag, 7 দিন) |
| `launcher.py` | সব কিছু এক command এ: setup, প্রথম login, collector + server, browser খোলা |
| `run.sh` | collector + server একসাথে (manual) |
| `deploy/*.service` | Raspberry Pi / VPS এর জন্য systemd service |

## 1. Demo দিয়ে দেখা (real tag লাগবে না)

```bash
pip install flask
python demo_data.py        # demo data বানায়
python server.py           # http://localhost:8080
```

demo data মুছতে: `python demo_data.py --clear`

## 2. Real tag দিয়ে চালানো

Python 3.10+ আর Google Chrome লাগবে (প্রথমবার login এর জন্য).

```bash
cd tagtrail
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install flask
git clone https://github.com/leonboe1/GoogleFindMyTools
pip install -r GoogleFindMyTools/requirements.txt

python collector.py --list     # প্রথমবার Chrome খুলবে, Google login করুন
```

Login একবারই করতে হয়. token গুলো `GoogleFindMyTools/Auth/secrets.json` এ থাকে. এই file কাউকে দেবেন না.
login screen দেখাতে Chrome লাগে, তাই প্রথম login টা নিজের PC তে করে `secrets.json` file টা VPS/Pi তে copy করা সহজ.

`--list` এ tag এর নাম দেখালে সব ঠিক আছে. এরপর:

```bash
./run.sh                   # collector + server একসাথে
# অথবা আলাদা terminal এ:
python collector.py
python server.py
```

`python collector.py --once` একবার চালিয়ে বন্ধ হয় (cron এর জন্য).

## 3. Raspberry Pi / VPS এ সবসময় চালানো

`deploy/` folder এর দুইটা service file এ `User` আর path ঠিক করে:

```bash
sudo cp deploy/*.service /etc/systemd/system/
sudo systemctl enable --now tagtrail-collector tagtrail-web
journalctl -u tagtrail-collector -f      # log দেখা
```

Internet এ খুললে `TAGTRAIL_PASSWORD` অবশ্যই দিন, আর সম্ভব হলে nginx/Caddy দিয়ে HTTPS দিন.

## 4. Phone এ alert পাওয়া (ntfy)

1. phone এ **ntfy** app install করুন.
2. একটা কঠিন topic নাম বানান, যেমন `tagtrail-shovon-8f3k2`, app এ subscribe করুন.
3. TagTrail > Settings > Notification URL এ দিন: `https://ntfy.sh/tagtrail-shovon-8f3k2`
4. "Send a test" চাপুন.
5. Places এ যে place এর জন্য alert চান সেখানে "Alert on arrive / leave" tick দিন.

## 5. Google Maps API key (public deploy)

`mt.google.com` tile গুলো unofficial. public ভাবে চালালে:

1. Google Cloud Console এ **Map Tiles API** enable করুন, API key বানান.
2. Settings > Maps Platform API key এ দিন.

key দিলে server `createSession` করে official tile URL দেয়. key না দিলে free tile ব্যবহার হয়.

## Settings / environment

| Env var | Default | কাজ |
|---------|---------|-----|
| `TAGTRAIL_PORT` | 8080 | server port |
| `TAGTRAIL_HOST` | 0.0.0.0 | শুধু নিজের PC তে চাইলে `127.0.0.1` |
| `TAGTRAIL_PASSWORD` | (none) | দিলে browser password চাইবে |
| `TAGTRAIL_DB` | `tagtrail.db` | database path |
| `GFMT_DIR` | `./GoogleFindMyTools` | GoogleFindMyTools এর path |

বাকি সব (stop radius, poll interval, history কতদিন রাখবে, notification URL, API key) UI এর Settings tab থেকে.

## API

| Endpoint | কাজ |
|----------|-----|
| `GET /api/devices` | সব tag + শেষ location |
| `PATCH /api/devices/<id>` | name / color / hidden |
| `GET /api/track?device=ID&hours=72` | points + stops + summary (`from`/`to` unix time ও দেওয়া যায়; `radius`, `min` দিয়ে stop tune) |
| `GET /api/export?device=ID&hours=72&format=csv\|gpx` | download |
| `GET/POST /api/places`, `PATCH/DELETE /api/places/<id>` | named places |
| `GET /api/alerts`, `POST /api/alerts/seen`, `POST /api/alerts/test` | alerts |
| `GET/POST /api/settings` | settings |
| `GET /api/status` | collector এর অবস্থা |

## মনে রাখার বিষয়

- E101 এর নিজের GPS নেই. আশেপাশের Android phone detect করলে তবেই report আসে, তাই data sparse. gap থাকা স্বাভাবিক.
- এটা "আজ কোথায় কোথায় ছিল" দেখার জন্য ভালো. live বা safety-critical tracking এর জন্য নয়.
- পদ্ধতিটা unofficial. Google login flow বদলালে ভাঙতে পারে. তখন `GoogleFindMyTools` update (`git pull`) করে দেখুন.
- আলাদা throwaway Google account এ tag pair করা নিরাপদ.
- শুধু নিজের জিনিস track করুন. অন্যের অজান্তে কাউকে track করা বেআইনি.
