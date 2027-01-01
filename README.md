# TagTrail

Location history for Google Find Hub Bluetooth tags (tested target: Hoco E101) and for wired GPS trackers.

Google's Find Hub app only shows the last known location of a tag. TagTrail keeps polling it, stores every report in a local SQLite database and shows the full trail on a map: the path, where the tag stopped, and when it arrived at or left a place.

Everything runs on your own machine. Location reports are end-to-end encrypted by Google and are decrypted locally; nothing is sent to any third-party server.

**User guide (PDF):** [বাংলা](docs/TagTrail-manual.pdf) · [English](docs/TagTrail-manual-en.pdf). In the app: **Me > Help and how to**, tap to read or download. How they are made: [docs/manual](docs/manual/README.md).

## Two kinds of tracker, one map

| | Bluetooth tag | GPS tracker |
|---|---|---|
| How it is located | an Android phone has to walk past it | its own GPS chip, every few seconds |
| Needs | nothing on the tag | 12 V from the vehicle and a SIM with data |
| Gives | sparse points, gaps are normal | a live trail, speed, battery voltage, ignition |
| Good for | "where did I leave it" | "where is my bike right now" |

Both end up in the same database and on the same map, so the trail, stops, trips,
geofences, alerts, replay and export work the same way for either.

GPS trackers are read through a [Traccar](https://www.traccar.org/) server - the free
`demo.traccar.org` to try it out, or your own instance later. See
[GPS trackers](#gps-trackers) below.

## Features

**Find it**
- **Navigate** straight to a tag in Google Maps, and **Find nearby** (Find Hub) for the last metres.
- **Best estimate**: the latest burst of nearby reports combined by accuracy into one small circle. A report is the finder phone's own GPS position (Google sends no Bluetooth distance), so the circle never goes below 15 m.
- **Report details**: who saw the tag (your phone or another Android phone), accuracy, when, how late it reached TagTrail, and distance from your own phone.
- **Ring** the tag from TagTrail (works when one of your phones is within Bluetooth range).
- **Share a live link** with anyone, no app or password needed: for 1 hour to 3 days or until you stop it. **Pause** a link and it shows nothing; **Resume** and the same link works again (an open page comes back by itself). They see only that tag.

**Protect it**
- **Watch mode**: park, tap Watch, and get an urgent alert with a map link when the tag moves away; then updates every 2 minutes while it keeps moving.
- **Night guard**: Watch turns itself on every night for the tags you pick and off in the morning.
- **Silent tag alert** when a tag sends nothing for a set number of hours.
- **Geofence alerts** when a tag arrives at or leaves a named place, and a **big move** alert.
- **Alert inbox**: alerts are marked read once seen; keep the important ones (never auto-deleted), delete the rest one by one with undo, or clear everything read.
- **Quiet hours**: ordinary alerts arrive quietly at night; theft alerts always vibrate.
- **Phone alerts straight in the TagTrail Android app**, also when it is closed or away from home; no other app needed. Other phones can use the free ntfy app.

**Understand it**
- Trail map for a day, 24 h, 3, 7 or 30 days or any range, with **replay** at 1x-16x.
- **Compass**: always on the phone's map, an arrow points from your phone to the device and turns as you turn, with the distance, its possible error, and how old the device's position is. Tap it to make it bigger, or shrink it to a small dial with the minus; switch it off under More > View. It only uses the phone's compass and GPS and asks nothing of the tracker. The device's own picture sits at the tip of the arrow, and with Live track on a dashed line on the map joins you and it. Close by, where the GPS error is nearly as big as the distance, it says the direction is rough. Without a compass in the phone, north is up.
- **Labels you can trust**: what the bike is doing (riding, engine on, parked, no signal), whether its GPS is on and whether the tracker itself is connected are decided once on the board and shown the same on every page and on the widget; what is not known right now is said to be not known ([what each label means](#what-the-bike-is-doing)).
- **Distance along the road**, for a GPS tracker and for tags: every turn counts, a stretch where nothing was heard is filled in with the length of the road, and the map, a ride, the day, the calendar, Reports and the Garage all show the same number, counted like the bike's own meter ([how it is measured](#how-far-it-went-measured-along-the-road)).
- **Insights**: distance per day for 30 days (tap a day to open it), weekly and monthly totals, and where the tag spends its time.
- **Three ways to draw the path** (map layers button): **Road** shows, for a GPS tracker, the path it recorded, and in another colour the road where it recorded nothing; a tag that was on the bike gets the tracker's path, and one that was not the likely way along roads between the places it was seen at, in its own half-transparent colour because it is a prediction (only where a road fits the distance and the time, otherwise that step is shown as "path unknown"), **Line** draws straight lines, **Points** draws no lines, only where the tag was with times, and every stop labelled with from - to and how long. During a replay only the travelled part is drawn.
- **Trips** ("Home → KUET, 8.4 km in 38 min"), tap one to see only that trip, and a **heatmap** of where a tag spent the last 30 days.
- **Timeline** of stops and moves, **daily summary** every morning, and **place suggestions** for spots your tags visit again and again.
- **Archive** a tag you are not using: it leaves the map, lists and Settings with all its alerts and warnings, and is no longer checked; history is kept and Restore brings everything back.
- CSV / GPX export.

**Look after it (Garage tab)**
- **Log book** of every cost: fuel, engine oil, servicing (JoyRide card, Hero service centre), parts, mechanic, wash, papers, EMI. Add, edit, delete, search, filter by kind and year.
- **Import your Google Form / Excel sheet** ("Form Responses 1": Date, Purpose, Cost, Odometer, Note, Uploads, Rate per litre, Next servicing date) in one tap; entries already there are skipped, JoyRide cards from the Summary sheet go to Documents. Export back to **Excel** (with a Summary sheet) or CSV.
- **Google Form / Sheet sync** (Garage > Log > Google Sheet): new form answers come in every 10 minutes by their timestamp, nothing twice; an answer changed in the sheet is updated (unless edited in TagTrail). An entry changed or deleted in TagTrail does not come back from the sheet. With the small Apps Script (shown in the app) it is two-way: entries made in TagTrail are added to "Form Responses 1" in the same format.
- **The spreadsheet's numbers, live**: last and previous fuel, mileage now / full-to-full / average (km per litre), km on the engine oil and how far you usually go, last and next servicing, JoyRide services, cost per km, spend per month and per kind.
- **GPS odometer**: the last odometer you wrote + the km the GPS tracker drove since, counted the way your bike's own meter counts them. TagTrail learns how the meter differs from the real road from the readings you type: two are enough to begin with, and each one more makes it surer. Refuels in between where the GPS estimate was left are put right by the next reading, and with them the mileage. Garage > Odometer shows what it learnt, and you can set it yourself.
- **Service reminders** by km and / or days (engine oil, servicing, chain, air filter, spark plug, brake pads, tyres, or your own), with progress bars and a phone reminder once a day.
- **Documents** (Monitor > Bike papers, or Me > Documents), in two parts, **Papers** and **JoyRide cards** (each card with the services done on it, counted from the log): tax token, registration, driving licence and any other document you add (type your own kind, e.g. NID or purchase receipt). Attach photos / PDFs, **open with one tap** (pictures in a full-screen viewer, PDFs in the phone's own viewer in the Android app 1.7+) and **download** one file or all. Optional number and expiry date - reminder 30, 7 and 1 days before expiry and on the day.
- **Files**: receipts, warranty cards and photos kept on the board, loose or attached to an entry. The files of a document are in Documents.
- **Riding score** 0-100 per trip and per day (hard braking, fast starts, speeding, night riding), in Reports and the Garage.
- **Google Drive backup** of everything, every day (Garage > Files), by a Google login (`gdrive.py`) or a small script (`drive.py`): the last 30 days in at most 500 MB (Settings > Google Drive limit), the oldest copies go first; papers and past months' locations stay. **Download a copy** by hand is in the same place.

**Calendar**
- Km ridden on every day of the month, with week totals and the month's km, riding days and engine time. Tap a day for its rides (and play the day or one ride); press and hold, or "Select days", to pick several days and **play them one after another** on the map, nights and parking skipped. On the Monitor (Calendar button) and in Playback.

**When it is stolen**
- **Theft mode**: one tap - Watch on, the tracker checked fast, a live link to share with family or the police, and every movement / engine / tracker alert sent to the phone for the hours you choose.
- **Theft protection page** (Me): every layer of the protection and whether it is on right now, with a button to fix what is not. The Android app also asks the board every 15 minutes if it is still at work and warns when it is not, and looks up the phone's place when the engine starts ("Riding without you" with the app closed).
- **Unusual hour alert**: the engine started between 1 and 5 AM, or at an hour the bike was almost never started in the last 60 days.

**Runs by itself**
- **Adaptive polling**: moving or watched tags are checked often, parked ones every few minutes, which keeps the Google login safe. **Check now** on demand.
- **Tells you when TagTrail itself has a problem**: Google stops answering for every tag (expired login, no internet), or the board was off ("offline for 2 h, probably a power cut").
- **Safety copies** of the database on the board (last 7 days, in `backups/`), made for the Google Drive backup.
- **System page** that checks collector, Google login, phone alerts, every tag, storage and auto-update, and says how to fix each problem; one-click collector restart.
- Full-screen map, floating tag chips, app-style navigation, swipeable sheet on phones, dark mode, optional password.
- One tap hides the panel for a full-screen map, on phone and PC; one tap brings it back. 12-hour or 24-hour clock.

## How it works

```
BLE tag       ->  nearby Android phones  ->  Google Find Hub (encrypted)  ->  collector  ->  SQLite  ->  map UI
GPS tracker   ->  mobile network         ->  Traccar server              ->  gps.poll   ->  SQLite  ->  map UI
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

## GPS trackers

A wired GPS tracker (any model Traccar supports - this was built against a GT06-protocol
4G tracker, the TrackerKing EC33) reports its own position over the mobile network, so it
gives a live trail that a Bluetooth tag never can, plus speed, the vehicle's battery
voltage, satellite count and the ignition state.

TagTrail does not speak the trackers' protocols itself; it reads them from a Traccar server.

**1. Point the tracker at a Traccar server.** Send the tracker an SMS. For a GT06 device:

```
SERVER,1,demo.traccar.org,5023,0#
```

It should answer `SERVER_OK`. `5023` is Traccar's GT06 port; other protocols use other
ports, listed in Traccar's `conf/traccar.xml`. Check the tracker is alive with `STATUS#` -
you want `GPRS:Link Up` and `GPS:FIXED`. On most trackers the GPS only switches on when
the ignition (ACC) wire sees 12 V.

**2. Make a Traccar account** at <https://demo.traccar.org> (or your own server) and add a
device there with the tracker's **IMEI** as the identifier.

**3. Fill it in** under **Settings > GPS trackers**: the server address, your Traccar email
and password. Press **Test connection** - it lists the trackers it found - then **Fetch now**.
The collector keeps fetching in the background from then on.

The tracker appears next to the tags with a motorbike icon.

**Locate now** asks the tracker where it is (`WHERE#`, over the internet - it never sends
an SMS by itself) and waits up to two and a half minutes for a fix newer than the tap, then
flies the map there. If the GPS is asleep (engine off) the answer is the last spot it saw,
which is where the bike is parked: the map goes there at once and says so. The card always
says what the position on screen is: a green **GPS fix** with its time, or an amber
**Last known spot** when the tracker has no fix.

### How closely it follows the bike

- **During a ride** the tracker reports every 10 seconds (its factory setting is 30, about 330 m
  apart at 40 km/h). TagTrail sets this by itself over the internet and sets it again if the
  tracker forgets; another pace is one tap in the Tracker panel ("Engine on: report every").
- New positions are fetched every 10 seconds while it moves, and every 30 seconds otherwise.
- **Late positions**: without a network the tracker keeps its positions and sends them later.
  After a silence TagTrail looks for them again, after 2 and 10 minutes, 1 and 6 hours, and puts them
  in their place on the path. They raise no alerts. When a day is over it is asked for as a whole, 3 and
  27 hours later, and after an update every stored day once.
- **The parking spot**: the last report of a ride comes up to 10 seconds before the engine stops.
  A moment later TagTrail asks the tracker once where it is, and the exact spot closes the ride.
- Standing still, the middle of all its fixes there is shown, so the bike does not wander about.
  Mobile-tower guesses and jumps the bike cannot have made are left out.

### How far it went, measured along the road

1. Only real fixes count. Standing still adds nothing, however much the GPS wobbles. A tracker that has lost
   its satellites goes on sending its last spot: that is no fix either, and the way it missed is filled in (3).
   A few wrong fixes in a row are left out, a longer stretch never is.
2. Every movement counts, from the exact spot where the bike last was. Between two fixes a turn is
   worked out from the direction and the speed the tracker reports at both ends.
3. Where two fixes are far apart, or the GPS was silent (still waking up, no signal), the length of the
   road between them is used, when the bike can really have come that way. The road comes from the free
   OpenStreetMap router and is asked for once. Such stretches are purple on the map, and the day says how
   much of the distance they are. **Settings > Stops and path > Measure along roads** switches it off.

**A tag** has no GPS. It is seen when somebody's phone passes it, 20 to 150 m off, now and then far more, and not
at all for hours, so lines from report to report say little about the way it went (`tagpath.py`):

1. Where it was seen beside the GPS tracker, before and after, it rode with it: the tracker's path and km count.
   The backup tag (Settings) is taken to be on the bike unless it is seen elsewhere again and again, and so is a tag
   that is nearly always seen beside the tracker.
2. By itself, in a bag for example: reports that are no farther apart than their errors are one place, so a tag that
   lies still has gone nowhere, and one wrong report is left out. Between two places the length of the road counts
   (**Road route for** in Settings says which roads), and the places it was seen at on the way say which road it took.
   Where nobody saw it the way is a guess, so its km can be a few per cent off.

**While the tracker is silent** (no power, no network, no data on the SIM) the bike's own report goes on with what else
is known (`tagpath.fill`, `garage.match_meter`):

1. The backup tag. It is hidden on the bike, so where phones saw it the bike was: its way along the roads, its stops
   and its km count for the bike, on the map as small rings in the colour of the tag and everywhere marked "estimated".
   A parked tracker that is only asleep is not silent: how long it usually says nothing is learnt from the days around.
   One report elsewhere, or two that do not agree, are taken for a phone that was wrong about its place, and a tag that
   phones had just seen elsewhere again and again was not on the bike. When the tracker sends its own fixes later, they
   take the place of the estimate.
2. The bike's meter. What it counted between two readings, less what the GPS measured, was ridden in the silence. So type
   the reading in the evening (Garage > Odometer), and such a day is put right by itself, with or without a tag; it then
   says "by your bike's meter". Days that were measured all through are never touched, a reading that does not agree
   with the ones around it is left out, and km that you typed for a day yourself always stay.

**Like the bike's own meter.** A meter counts a few per cent more or less than the road is long (most count more).
TagTrail compares the readings you type with the road between them and learns by how much; from then on every page
counts like that meter, earlier days too. **Km like the bike's meter** in Settings > Stops and path, or the switch in
Garage > Odometer, turns it off: then every page shows the length of the real road. What is stored is always the
road, so it can be switched at any time (`garage.like_meter`).

**A day's km by hand.** A tracker that was off for a whole ride cannot be filled in. So the km of any day can be
typed: *edit* beside Distance in a one-day report and in the day's details, or the pencil in "Day by day". When the
bike's meter was typed before and after that day's rides, its number is offered. Every page and the odometer use
the typed number, the GPS's is shown beside it, and what the bike rides later that day is added
(`GET`/`POST /api/day/km`, `track.set_own_km`). The meter's difference is not learnt from such a day.

Stored days are measured again after an update, as long as their positions are still kept, so older
kilometres and the calculated odometer can change a little. `python -m unittest tests.test_track tests.test_tagpath`
checks the measuring.

**Your own command**: the Tracker panel has a box for any command the tracker understands,
sent over the internet (or by SMS).

### Alerts only a GPS tracker can give

All in **Settings > GPS trackers**, on top of the geofence, big-move and Watch alerts
that work for every device:

- **Engine alert** - the ignition was switched on or off. On a parked bike the engine
  starting is the earliest sign of a theft, before anything has moved.
- **The tracker's own alarms** - the power wire cut, repeated knocks on the bike, the SOS button,
  it being pulled off. Things only the device itself can know.
- **Low battery alert** - the vehicle's battery dropped below a voltage you set
  (11.8 V is a sensible start for a 12 V battery). A flat battery is the usual reason
  a tracker goes quiet.
- **Speed alert** - above a speed you set. Useful when someone else is riding.

### What the bike is doing

A tracker is heard in three ways, each with its own delay: its positions, its answer to `STATUS#` (engine, GPS, power)
and Traccar's word on the connection. `livestate.py` weighs them once, and every page, the device chip at the top and
the home screen widget show its answer. The newest word wins, it is believed only for as long as it can still be true,
and what is not known is not guessed:

| Under the name | What it means |
|----------------|---------------|
| **Riding, 36 km/h** | it moves with the engine on; gone within a minute and a half when the reports stop |
| **Engine is on, standing still** | a red light, or warming up |
| **Parked at Home** | the engine is off, with the time since when; *guarded* = the Parked guard is watching |
| **Moving, checking the engine** | it moves, but the last word on the engine was "off"; the tracker is being asked |
| **Stopped at Office, 2 min ago** | the reports of a ride have stopped; the tracker is being asked, or has no signal there |
| **Last seen parked at Home** | nothing comes from the tracker (**No signal** on the chip), with the time since when; the numbers are the last known ones and grey |
| **TagTrail can't check right now** | the board gets no answer from Traccar, or this page cannot reach the board |
| **Moving while parked!** / **Moved while parked!** | red: it moved with the engine off |
| **Riding without you!** | red: it rides and your phone is not with it |

Two small chips stand below it. **The GPS**: *GPS on* with its satellites, *searching*, *GPS off · asleep* (normal
with the engine off) or *GPS not known*. **The tracker itself**: *Tracker on* (green, connected; its GPS may be asleep),
*Tracker resting* (grey, quiet between two timed reports, normal while parked), *No signal now* (amber, no network on
the way, its positions come later), *Tracker off or no signal* or *Tracker probably off* (red, silent for longer than
normal: switched off, flat or no network, nobody can tell which). Tap a chip for the reason.

`python -m unittest tests.test_livestate` checks the rules.

### At a glance

Select the tracker and the tiles under its name show its **speed**, the **engine** (on, off,
asking, or the last known), the **guard**, the **GPS**, the **mobile signal** and the **battery
voltage** (green, amber below 12.2 V, red below 11.8 V).

Under that is **GPS when parked**: *Always on* keeps the GPS awake with the ignition off,
so a bike that is pushed or carried away is still followed live; *Save* lets it sleep to
spare the battery. One tap sends the command.

The first GPS tracker becomes what TagTrail opens on, and trackers are listed before the
tags. Change it under Settings > Open on.

### Every alert says where it came from

Alerts and phone notifications are marked **GPS** (the wired tracker's own fix) or **TAG**
(a Bluetooth tag a passing phone saw), in the title ("Engine off (GPS)") and in the Alerts
list. Alerts about TagTrail itself carry no mark.

### Parked guard: slow when still, fast when it moves

While the engine is off, TagTrail watches the bike over the internet (free, no SMS) at a
pace that follows what is happening, so the tracker's own battery lasts when the key is off:

- **Parked and still** - a check every hour (Settings > GPS trackers).
- **Still for hours** - it backs off to a slower rate (default every 3 hours).
- **Moving** - the tracker wakes on a knock and reports it, and a jump between fixes is also
  caught; either switches to a fast check (default every 15 s) until it settles again.
- **Locate now** is always instant, whatever the guard is doing.

Alerts vibrate without a sound. **Theft sound**, at the top of Settings and off by default, gives a sound to theft alerts only: the bike started (unless your phone is right beside it), moved, or far from your phone.
What reaches the phone, and what does not (`python -m unittest discover tests` checks all of it):

- **Moved while parked** needs proof: a second GPS fix away from the parked spot, or three knocks
  within 10 minutes. One knock or one stray fix is only listed in Alerts.
- The engine state is asked again before that alert, so riding off yourself is not a theft. If the
  tracker does not answer within a minute, the alert goes out anyway.
- Anything that reaches TagTrail long after it happened is listed, not rung.
- Each alert in the list says whether it was sent to the phone, and can be muted by kind.

The moved-while-parked alert (Settings > GPS trackers) is **Loud** by default - urgent, and
it rings through quiet hours. Set it to **Quiet** for a silent, low-priority notification,
or **Off** to get none (the guard still speeds up either way). It needs Phone alerts set up.

Repeated identical "parked" fixes are not added to the trail - a fix is kept only when it
moved more than ~12 m or ten minutes passed - so a bike parked overnight does not fill the
history with thousands of identical points.

The tracker's own report interval is separate and set in the Tracker panel ("Engine on: report
every", 5 to 30 s, and "Engine off: report every", 30 s to 15 min or a typed value): that is the
tracker waking on its own timer, while the guard is TagTrail asking from outside.

### Engine off: where it stopped, then every few minutes

The moment the engine is switched off you get a notification with where it stopped (a
named place or the street), and from then on TagTrail asks the tracker for its position
every 5 minutes (Settings > GPS trackers), over the internet - free, no SMS. **Locate now**
asks at once. While the GPS is asleep those answers repeat the last spot it saw, the parking spot.

### Wiring the 12 V wire to the ignition

If the red wire is joined to the ignition line instead of straight to the battery, tick
**12 V wire is on the ignition**. Running on the tracker's own cell with the key off is
then normal and raises no power-cut alarm (with the key on it still does), and TagTrail
warns when that cell drops under 3.7 V, before the tracker switches itself off.

### Battery, power source and power saving - read from the tracker itself

Many cheap 4G trackers (the TrackerKing EC33 among them) do not send their supply voltage
or power mode with positions; they only say it in the reply to `STATUS#`. TagTrail sends
`STATUS#` to each connected tracker every 10 minutes **over the internet, never by SMS**,
and at once when the last answer may be wrong by now: the reports of a ride have stopped, or
a parked bike moves (at most once a minute, six times for one doubt). It reads the reply that
comes back through Traccar: bike battery voltage, whether the tracker is fed by the bike or by
its own cell, the ignition, and the power saving mode.

- The 12 V wire disconnected or cut raises an urgent alert, and its return a normal one.
- The Low battery alert uses this voltage.
- **GPS** on the card shows what the tracker last reported: on and fixed, searching, or
  asleep. On the TrackerKing EC33 the GPS sleeps whenever the engine is off and no SMS
  command was found that keeps it awake (`PWRMD,0#` / `PWRMD,1#` change nothing - the
  PWRMD value follows where the power comes from), so there is no switch for it; a position
  asked for while it sleeps is the last fix and is marked as such.

### Today, and every other day

Below the status sits the **Today** card. Its first lines answer the questions you
actually ask: **Bike ON / OFF** and since when (or that the tracker is being asked, or is not
heard), **Bike power** or **Own battery**, and whether the tracker itself is on. Then the day's
distance, how long the engine ran, top speed and number of rides.

Above the numbers is the **current street address** (OpenStreetMap, looked up on the board
and cached, so a parked bike costs one lookup); tap it to navigate there.

**Customize** on the card picks which readings it shows and in what order: distance,
engine time, top / average speed, rides, speed now, bike battery voltage, the tracker's own
battery, power source, mobile signal, satellites, odometer, the day's voltage range, stops,
last update, last engine on / off. Values are coloured green, amber or red where that means
something. The choice is saved on the board, so phone and PC show the same card.

**Calendar** shows a month with the kilometres of every day, shaded by distance, and the
month's total, riding days and engine time. Tap a day to open it.

**Details** opens the whole day - distance, engine time, rides with their own distance
(tap **Map** to see one), top and average speed, lowest and highest battery voltage,
odometer, and every engine and power change with its time. **Previous / Next** step
through the days. At the bottom, the distance of every tracker and tag for that day side by
side. A tag that was on the bike has the tracker's km.

### Backup tag

The GPS is the main tracker. Pick a Bluetooth tag hidden somewhere else on the same bike
under **Settings > Bike guard > Backup tag**, and the bike's card shows it underneath:
when it was last seen and how far that is from the GPS position. While the tracker is
silent the bike's path and km come from this tag, marked as an estimate. If the GPS goes quiet
for half an hour while the tag is still being seen - which is what it looks like when
someone finds the wired tracker and cuts it - you get an urgent alert with the tag's
position.

### The Tracker panel

Select a GPS tracker and press **Tracker**. Every command has two buttons:

- **Send** - while the tracker is connected, goes over the internet through Traccar:
  instant, no SMS charge, no SIM number needed. When it is not connected, falls back to SMS.
- **SMS** - always by SMS, for when the data link itself is the problem. Save the SIM
  number in the device once and it opens your Messages app with the number and text
  already filled in; you press Send. Nothing is sent without you.

At the top, **Current settings**: what the tracker last reported about itself - where it is
sending now (green when that is TagTrail's Traccar), TagTrail's server, the maker's main
server it came with, power saving, APN, report intervals, time zone, network, firmware and
IMEI - each with the time it was confirmed. It is filled in from every CXZT, SERVER and
STATUS answer, by internet or SMS; **Refresh** asks for CXZT, which only reads.

It covers where it is (`WHERE#`, `URL#`), checking it (`STATUS#`, `CXZT`), the APN for
each Bangladeshi operator, how often it reports, the power-saving mode and the time zone -
and, built from your own settings, the two commands that matter most:

- **Send to my Traccar** - points the device at your server.
- **Send back to <maker>** - returns it to the platform it shipped with (set its name
  and address in Settings, so the way back is always one tap).

SMS works when the tracker has lost its mobile data, which is exactly when you need it.

**Restart and reset are never sent from TagTrail** - no button, and the "your own command"
box refuses them too, by internet and by SMS. One wrong tap would wipe the server address
and the tracker would go silent. The panel only shows the codes (`RESET#`, `FACTORY#`) for
the rare case you need to type one yourself in Messages.

**SMS commands and answers.** The SMS button opens Messages with the number and command
filled in; you tap Send there. When the tracker answers, press and hold the SMS, Share >
TagTrail, or use **Paste SMS answer** in the Tracker panel. It is read like an internet
reply: STATUS# fills in the voltage, power source, power mode and engine state (and raises
the engine and power alerts), WHERE# adds a position. Up to app 1.11 the app read and sent
these SMS itself; 1.12 dropped that, because Google Play Protect blocks apps installed
outside the Play Store that can read SMS. Each SMS costs the usual rate on both SIMs.

**Where the answers show up.** A command sent with **Send** over the internet is answered
the same way: TagTrail waits for the reply (up to about 45 seconds), shows it on screen,
and keeps it in **Replies over the internet** at the top of the Tracker panel. A command
sent by **SMS** is answered by SMS, in your phone's Messages app. A few commands may only
answer by SMS; if no internet reply comes, TagTrail says so.

The demo server is public and clears old history, so it is for trying things out. For
anything you rely on, run your own Traccar - it is a single install on the same board, or
on a free cloud VM if your home connection has no public IP (CGNAT), which is the usual
case in Bangladesh.

## Staying up to date

`deploy/setup-board.sh` installs a timer that checks GitHub every 2 minutes and, when there
is something new, installs it and restarts TagTrail. Open pages - in a browser or the phone
app - ask the board every minute which version it runs and reload themselves after an
update (waiting until no dialog is open). The **System** tab shows the running version and
whether auto-update is on; if it is off, `sudo systemctl enable --now tagtrail-update.timer`
turns it on for good. The refresh ring at the top refreshes everything at once: tags from
Google and GPS trackers from Traccar.

## Android app

`android/` contains a small Android app (APK) that opens your TagTrail server full screen, remembers its address, handles the password and saves CSV/GPX exports to Downloads. The collector still runs on a PC, Raspberry Pi or VPS; the app is the viewer.

The APK is built by GitHub Actions (`.github/workflows/android.yml`) and attached to the **android-latest** release of this repository.

## Project structure

| File | Purpose |
|------|---------|
| `launcher.py` | one-command setup, first login, collector + server |
| `collector.py` | polls Find Hub, decrypts reports, stores new points, checks geofences |
| `gps.py` | reads wired GPS trackers from a Traccar server into the same tables |
| `db.py` | SQLite schema and queries |
| `track.py` | the path and the distance of a GPS tracker, and the one answer every page asks for its km |
| `tagpath.py` | the path and the distance of a tag: with the tracker while it is on the bike, along roads by itself |
| `roads.py` | road lengths for the stretches where nothing was heard, looked up once in the background |
| `routing.py` | asks the OpenStreetMap router for the road between some spots |
| `livestate.py` | what each device is doing right now, for every label on every page and the widget |
| `analysis.py` | stops, trips and geofence logic |
| `events.py` | alerts and push notifications (geofence, big move, Watch mode) |
| `features.py` | adaptive polling, silent-tag alert, daily summary, place suggestions |
| `server.py` | Flask web server and JSON API |
| `static/index.html` | map UI (Leaflet) |
| `static/share.html` | public page for a shared live link |
| `demo_data.py` | sample movement around Khulna for trying the UI |

## Privacy and responsible use

- Only track your own belongings. Tracking another person without consent is illegal in most countries.
- Tags of more than one Google account: **Me > Settings > Devices > Add a tag > Another Gmail**, by signing in on Google's page in the phone app (Android 9+, `phone_login.py`) or with the login tool on a PC. **Change** next to the MAIN account puts another Gmail in its place, **Make main** swaps two. Each extra login is one file in `accounts/` (git-ignored, readable by the TagTrail user only) and gets its own collector process.
- `GoogleFindMyTools/Auth/secrets.json` holds your Google tokens and `tagtrail.db` holds your location history. Both are in `.gitignore`; never publish them.
- Pairing the tag with a separate Google account is safer.
- Drawing and measuring along roads asks the public OpenStreetMap router (routing.openstreetmap.de) for the way between two positions. It gets the two spots, never a name or a device. Both can be switched off: path style **Line**, and **Measure along roads** in Settings.
- This is an unofficial method and may break if Google changes its login flow.

## Credits

- [GoogleFindMyTools](https://github.com/leonboe1/GoogleFindMyTools) by Leon Böttger
- [Leaflet](https://leafletjs.com) for the map

## Share links outside your home network

Share links work for anyone who can reach TagTrail. If the board is only reachable at home or over Tailscale, turn on Tailscale Funnel once on the board:

```bash
bash deploy/funnel.sh        # asks for a web password first if there is none
bash deploy/funnel.sh off    # turn it off again
```

TagTrail then has a public https address; new share links use it. Share links open without a password; everything else needs the TagTrail password.

## Your own phone-alert server (no daily limit)

The free ntfy.sh allows about 250 alerts a day. To run ntfy on the board itself, reachable from anywhere through Tailscale Funnel on port 8443 (TagTrail keeps 443):

```bash
bash deploy/ntfy.sh          # install and set up (safe to run again)
bash deploy/ntfy.sh off      # back to ntfy.sh only
```

It installs ntfy from its official apt repository, requires a login (nobody else can read or send), creates the login `tagtrail` for your phone and an access token for TagTrail, and keeps your old ntfy.sh topic as the **backup**: if the board's server ever fails, the alert goes through ntfy.sh instead. The TagTrail app (1.11 or newer) listens to both by itself. Only a phone without it needs the ntfy app: add the user (Settings > Manage users), subscribe to the topic on the printed server, and to the ntfy.sh topic too. Settings > Phone alerts shows both and has *Send a test* for each.
