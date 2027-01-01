// Takes every picture of the guide from the running app (serve.py, sample data) and notes where each
// numbered thing is. A button that is gone or renamed stops the build: fix its line here and its words in content.js.
//   node shots.js <base url> <out folder> [only,these,ids]
const fs = require("fs"), path = require("path");
const {chromium} = require("playwright");
const tile = require("./tiles.js");
const [,, BASE, OUT, ONLY] = process.argv;

const tab = n => `closeAll(); switchTab(${JSON.stringify(n)})`;
const joy = `closeAll(); switchTab("docs"); setTimeout(() => document.querySelector("[data-dv=joyride]").click(), 600)`;
const gar = v => `closeAll(); S.gar = S.gar || {}; S.gar.view = "${v}"; switchTab("garage")`;
const set = n => `closeAll(); openSettings(${JSON.stringify(n)})`;
const noDrive = `Object.assign(S.gar.data.drive, {login: false, client: false, script: "", at: 0, account: ""}); gFiles(S.gar.data)`;   // as it is before Drive is connected
const inApp = `window.TagTrailApp = {canGoogleLogin: () => true}`;         // as in the phone app
const bike = "S.devices[0]";
const dev = n => `#tab-devices .devlist>li:nth-child(1) ${n}`;
const secs = n => `.setlist section[data-name="${n}"]`;
const row = (root, text) => `text:${root}|${text}`;          // the smallest `root` element that holds this text

const month = `isoDay(Date.now() / 1000 - 15 * 86400).slice(0, 7)`;         // one with at least two weeks in it
// a made-up card, drawn here: the sample database has no files
const sampleCard = `img => { const c = document.createElement("canvas"), x = c.getContext("2d"); c.width = 1000; c.height = 640;
  x.fillStyle = "#e8f0ea"; x.fillRect(0, 0, 1000, 640); x.fillStyle = "#1f6f50"; x.fillRect(0, 0, 1000, 120); x.fillStyle = "#fff"; x.font = "700 52px sans-serif"; x.fillText("SAMPLE LICENCE", 40, 80);
  x.fillStyle = "#c3cfc8"; x.fillRect(50, 170, 240, 300); x.fillStyle = "#22302a"; x.font = "36px sans-serif"; ["Name: Sample Rider", "No: DL-SAMPLE-0001", "Class: Motorcycle", "Valid till: 31 Dec 2030"].forEach((t, i) => x.fillText(t, 340, 215 + i * 75)); img.src = c.toDataURL("image/png"); }`;

const KPI = "#tab-reports .kpi,#tab-reports .rkpi,#tab-reports div";

// id: {h: screen height, go: what to run, then: a second step, box: {number: selector or [selectors]}}
const SHOTS = {
  monitor: {h: 844, go: `${tab("trail")}; sheet("half")`, box: {1: "#status", 2: "#refresh", 3: "#tags", 4: "#compass", 5: "#mapfab", 6: "#replay", 7: "#handle", 8: "#hero", 9: "#gltiles", 10: "#docbtn", 11: "#appnav", 12: "#hero .gpschip", 13: "#hero .netchip"}},
  card: {h: 1500, go: `${tab("trail")}; sheet("full")`, box: {1: "#act-locate", 2: "#act-follow", 3: "#act-play", 4: "#act-cal", 5: "#act-tracker", 6: "#act-watch", 7: "#act-share", 8: row("#actions a", "Navigate"), 9: "#act-panic", 10: "#act-theft", 11: ".notifyrow", 12: "#hdtoggle", 13: "#range", 14: "#playrange", 15: "[data-view=timeline]", 16: "[data-view=insights]"}},
  live: {h: 844, go: `${tab("trail")}; sheet("mini"); setFollow(${bike}.id)`, wait: 2500, box: {1: "#followchip", 2: "#followchip button", 3: "#compass", 4: "#act-follow"}, after: "setFollow(null)"},
  layers: {h: 844, go: `${tab("trail")}; sheet("mini"); document.querySelector("#layersbtn").click()`, box: {1: "#basemaps", 2: "#themeseg", 3: "#pathseg", 4: "#pathmode", 5: "#heatbtn"}, after: `document.querySelector("#layerspop").classList.remove("on","open")`},
  view: {h: 844, go: `${tab("trail")}; sheet("mini"); document.querySelector("#viewbtn").click()`, box: {1: "#viewpop li:nth-child(2)", 2: "#v-hideall", 3: "#v-showall"}, after: `document.querySelector("#viewpop").classList.remove("on")`},
  playback: {h: 1400, go: `${tab("play")}; sheet("half"); setReplayBar(true); document.querySelector("#rmore").click()`, box: {1: "#play", 2: "#scrub", 3: "#speed", 4: ["#rskip", "#rpath", "#rlong"], 5: row("#tab-play div", "1h"), 6: "#pb-cal", 7: row("#tab-play summary", "Exact date"), 8: row("#tab-play label", "Skip parking"), 9: "#rhide"}, after: `document.querySelector("#rmore").click(); setReplayBar(false)`},
  calendar: {h: 800, go: `${tab("trail")}; openCalendar(${bike}, ${month})`, box: {1: "#dlg .calnav", 2: "[data-cpick]", 3: "#dlg .cd[data-date$='-11']"}},
  share: {h: 700, go: `${tab("trail")}; openShare(${bike})`, box: {1: "#dlg .choices", 2: "[data-make]"}},
  shared: {h: 760, keep: 1, go: `document.querySelector("[data-make]").click()`, box: {1: "#dlg [data-copy]", 2: "#dlg [data-pause]", 3: "#dlg [data-stop]"}},
  devices: {h: 1130, go: tab("devices"), box: {1: "#tab-devices .fchips", 2: dev(".top"), 3: dev("[data-act=map]"), 4: dev("[data-act=play]"), 5: dev("[data-act=report]"), 6: dev("[data-act=cmd]"), 7: "#dv-manage", 8: "#dv-accounts", 9: "#dv-refresh", 10: "#tab-devices .howrow", 11: "#tab-devices [data-addtag]"}},
  setdevices: {h: 1320, go: set("Devices"), top: secs("Devices"), box: {1: `${secs("Devices")} .howrow`, 2: `${secs("Devices")} li:nth-child(1) .row`, 3: `${secs("Devices")} li:nth-child(1) .iconpick`, 4: `${secs("Devices")} li:nth-child(1) [data-archive]`, 5: `${secs("Devices")} li:nth-child(1) [data-remove]`, 6: "#s-refresh", 7: "#s-accounts", 8: "#s-devlist", 9: `${secs("Devices")} [data-addtag]`}},
  gpsserver: {h: 1180, go: set("GPS server"), top: secs("GPS server"), box: {1: row(`${secs("GPS server")} .field`, "Collect GPS"), 2: "[data-s=traccar_url]", 3: "[data-s=traccar_user]", 4: "[data-s=traccar_pass]", 5: "[data-s=traccar_port]", 6: "#s-gps-test", 7: "#s-gps-sync"}},
  command: {h: 1800, go: `${tab("trail")}; openTracker(${bike})`, box: {1: "#trk-phone", 2: row("#dlg .trk-cfg,#dlg dl,#dlg table,#dlg .cfg,#dlg div", "Sending to"), 3: "#trk-cfg-refresh", 4: "[data-t1]*", 5: "[data-t2]*", 6: "#trk-custom", 7: "#trk-paste", 8: "#trk-custom-send", 9: "#trk-custom-sms"}},
  addtag: {h: 420, go: `${tab("devices")}; ${inApp}; openAddTag()`, box: {1: "#at-same", 2: "#at-other"}, after: "delete window.TagTrailApp"},
  accounts: {h: 700, go: `${tab("devices")}; ${inApp}; openAccounts()`, box: {1: "#dlg li:nth-child(1)", 2: "#ac-swap", 3: "#dlg [data-acmain]", 4: "#dlg [data-acdel]", 5: "#ac-label", 6: row("#dlg label", "This is my account"), 7: "#ac-google", 8: "#ac-pc summary", 9: "#dlg [data-how=account]"}, after: "delete window.TagTrailApp"},
  garage: {h: 1130, go: gar("overview"), box: {1: "#tab-garage [data-gv]*", 2: ".duec", 3: ".fst", 4: ".ffacts li:nth-child(1)", 5: ".ffacts li:nth-child(2)", 6: ".ffacts li:nth-child(3)", 7: ".ffacts li:nth-child(4)", 8: ".ffacts li:nth-child(5)"}},
  garage2: {h: 1130, go: gar("overview"), top: ".flast", box: {1: ".flast .btn", 2: "#g-res", 3: "#g-fuel", 4: ".frec summary", 5: "#g-tank", 6: ".gadd", 7: "[data-kact=odo]", 8: "[data-kact='Engine Oil']", 9: "#g-oilint", 10: "[data-kact=Servicing]", 11: row(".kpi", "Riding score"), 12: row(".kpi", "Cost per km")}},
  refuel: {h: 1000, go: `${gar("overview")}; openEntry(null, "Fuel")`, then: `for (const [k, v] of [["#ge-cost", "1500"], ["#ge-odo", "15640"]]) { const e = document.querySelector(k); e.value = v; e.dispatchEvent(new Event("input", {bubbles: true})); e.dispatchEvent(new Event("change", {bubbles: true})); }`, box: {1: "#ge-date", 2: "#ge-rate", 3: "#dlg .gby", 4: "#ge-cost", 5: "#ge-lit", 6: "#ge-odo", 7: "#ge-run", 8: row("#dlg label", "Full tank")}},
  oil: {h: 1000, go: `${gar("overview")}; openEntry(null, "Engine Oil")`, box: {1: "[data-pc]*", 2: "#ge-cost", 3: "#ge-odo", 4: ".goil", 5: "#ge-next"}},
  log: {h: 1230, go: gar("log"), box: {1: "#gs-url", 2: "#gs-code", 3: "#gs-sync", 4: "#g-q", 5: "#g-year", 6: "#g-list [data-ge]", 7: "#g-add"}},
  service: {h: 1380, go: gar("service"), box: {1: "text:#gbody li|Engine oil", 2: "[data-gron='2']", 3: "#g-newrule", 4: "#g-check", 5: "#g-odo"}},
  files: {h: 980, go: gar("files"), then: noDrive, box: {1: "#g-up", 2: "#tab-garage [data-how=drive]", 3: "#gd-setup", 4: "#gd-dl .btn"}},
  drive: {h: 760, go: gar("files"), then: `${noDrive}; driveSetup()`, box: {1: "#dr-cid", 2: "#dr-sec", 3: "#dr-login", 4: "#dlg [data-how=drive]", 5: "#dr-script"}},
  drivecode: {h: 620, go: gar("files"), then: `${noDrive}; driveSetup(); driveCode({user_code: "ABCD-EFGH", url: "https://www.google.com/device", wait: 600})`, box: {1: "#dr-code", 2: "#dr-ccopy", 3: "#dr-open", 4: "#dr-wait"}},
  drivescript: {h: 760, go: gar("files"), then: `${noDrive}; void driveScript()`, box: {1: "#dr-copy", 2: "#dr-url", 3: "#dr-save", 4: "#dlg [data-how=drivescript]"}},
  backup: {h: 720, go: gar("files"), then: `Object.assign(S.gar.data.drive, {login: true, client: true, at: Date.now() / 1000 - 28800, account: "you@gmail.com"}); gFiles(S.gar.data); setTimeout(() => document.querySelector("#gd-dl").closest(".rcard").scrollIntoView(), 200)`, box: {1: "#tab-garage .okline", 2: "#g-rnow", 3: "#gd-dl .btn", 4: "#gd-setup", 5: "#gd-limit"}},
  drivelimit: {h: 560, go: set("Google Drive limit"), top: secs("Google Drive limit"), box: {1: "#s-gdlimit", 2: "#s-gdopen"}},
  documents: {h: 900, go: tab("docs"), box: {1: "#tab-docs [data-dv]*", 2: "#tab-docs [data-dq='']", 3: "#d-pdf", 4: "#tab-docs .dcard [data-dupd]", 5: "#tab-docs .dedit"}},
  viewdoc: {h: 760, go: `${tab("docs")}; { const f = {id: 0, name: "licence.jpg"}; viewImages([f], f, {title: "Driving licence"}); }; (${sampleCard})(document.querySelector("#viewer img"))`, box: {1: "#viewer .vpage", 2: "#v-fs", 3: ["#v-zo", "#v-zi"], 4: "#v-dl", 5: "#v-x"}},
  joycards: {h: 620, go: joy, box: {1: "#tab-docs [data-dv=joyride]", 2: "#jc-new", 3: "text:#dlist .mt span|done on it", 4: "#dlist [data-dupd]", 5: "#dlist .dedit"}},
  alerts: {h: 760, go: `${tab("alerts")}; S.alertOpen = S.alerts.find(a => a.event === "watch").id; renderAlerts()`, box: {1: ".akinds", 2: "#tab-alerts [data-map]", 3: "#tab-alerts [data-pin]", 4: "#tab-alerts [data-mutekind]", 5: "#tab-alerts [data-del]", 6: row("#tab-alerts li span,#tab-alerts li small", "Sent to phone")}},
  notify: {h: 2040, go: `${tab("notify")}; document.querySelectorAll("#tab-notify details").forEach(d => d.open = false)`, box: {1: "text:#tab-notify li,#tab-notify label|Theft sound", 2: "#tab-notify [data-preset]*", 3: "[data-master]", 4: "[data-g=theft]", 5: "#tab-notify details summary", 6: ["[data-dev='*'][data-g=system]", "[data-dev='*'][data-g=sysinfo]"], 7: "#nt-more", 8: "#nt-test"}},
  phonealerts: {h: 980, app: 1, go: set("Phone alerts"), top: secs("Phone alerts"), box: {1: "#s-test", 2: "text:.setlist .field|Alerts in the TagTrail app", 3: "text:.setlist .field|Pop up on screen", 4: "text:.setlist .field|Vibration"}},
  emergency: {h: 1440, go: tab("emergency"), box: {1: "#em-start", 2: row("#tab-emergency a", "Call 999"), 3: row("#tab-emergency a", "Go to the bike"), 4: "#em-edit", 5: "#em-copy", 6: row("#tab-emergency a", "WhatsApp"), 7: "#tab-emergency [data-how=stolen]"}},
  places: {h: 760, go: tab("places"), box: {1: "#addplace", 2: "#addhere", 3: "#tab-places li:nth-child(1) [data-f=name]", 4: "#tab-places li:nth-child(1) [data-go]", 5: "#tab-places li:nth-child(1) [data-f=radius_m]", 6: "#tab-places li:nth-child(1) [data-f=alert]", 7: "#tab-places li:nth-child(1) [data-del]"}},
  newplace: {h: 700, go: `${tab("places")}; openPlaceForm({lat: 22.8219, lon: 89.5583}); document.querySelector("#pf-name").value = "Library"`, box: {1: "#pf-name", 2: "#pf-r", 3: "#pf-alert", 4: "#pf-save"}},
  reports: {h: 1130, go: `S.rep = Object.assign(S.rep || {}, {calMonth: ${month}}); ${tab("reports")}`, wait: 3500, box: {1: "#rep-devs", 2: "#tab-reports [data-rr]*", 3: "text:#tab-reports .kpi|Distance", 4: "text:#tab-reports .kpi|Trips", 5: "#rmoren", 6: "#rep-cal .calnav,#tab-reports .calnav", 7: "#tab-reports [data-cpick]"}},
  protect: {h: 1390, app: 1, go: tab("protect"), wait: 2500, box: {1: "#tab-protect .overall", 2: row("#tab-protect li", "Board is watching"), 3: row("#tab-protect li", "Shock alarm"), 4: row("#tab-protect li", "Alerts in this app"), 5: row("#tab-protect li", "Riding without you"), 6: row("#tab-protect li", "Board down warning"), 7: "#pt-limit"}},
  me: {h: 1190, go: tab("me"), box: {1: "#me-q", 2: "#me-devs", 3: "#me-new", 4: "#me-emerg", 5: "#me-docs", 6: "#me-places", 7: "#me-cmd", 8: "#me-loc", 9: "#me-protect", 10: "text:#tab-me li|Theft sound", 11: "#me-notify", 12: "#me-speed", 13: "#me-help", 14: "#me-system", 15: "#me-settings"}},
  search: {h: 760, go: `closeAll(); S.meQ = "speed"; switchTab("me"); renderMe()`, box: {1: "#me-q", 2: "#tab-me .findres li:nth-child(1)", 3: "#tab-me .findres li:nth-child(3) .fw"}, after: `S.meQ = ""; renderMe()`},
  help: {h: 844, go: `${tab("me")}; openHelp()`, box: {1: "#howto [data-g1=tag]", 2: "#howto [data-man]", 3: "#howto .mandl"}},
  guide: {h: 844, go: `${tab("me")}; openGuide("tag")`, then: `document.querySelectorAll("#howto [data-st]")[0].click()`, box: {1: "#howto .howneed", 2: "#howto [data-st='0']", 3: "#howto [data-x]"}},
  settings: {h: 1330, go: `closeAll(); S.setOpen = null; S.setQ = ""; switchTab("settings")`, box: {1: "text:#tab-settings li,#tab-settings .merow,#tab-settings label|Theft sound", 2: "#set-q", 3: secs("Devices"), 4: secs("Phone alerts"), 5: secs("Bike guard"), 6: secs("Night guard"), 7: secs("Extra items"), 8: secs("GPS server"), 9: secs("Google Drive limit")}},
  system: {h: 1480, go: tab("system"), wait: 2500, box: {1: "#tab-system .syshero,#tab-system .hbox,#tab-system .sys-top,text:#tab-system div|Checked", 2: "text:#tab-system li|GPS trackers", 3: "#sys-restart", 4: "#sys-refresh"}},
  details: {h: 1240, go: `${tab("trail")}; sheet("full"); document.querySelector("#panel").classList.contains("hd-open") || document.querySelector("#hdtoggle").click(); setTimeout(() => document.querySelector("#panel").scrollTo({top: document.querySelector("#panel").scrollTop + document.querySelector("#hdtoggle").getBoundingClientRect().top - 90}), 500)`, box: {1: "#hdtoggle", 2: "#herodetail"}, after: `document.querySelector("#hdtoggle").click()`},
  tagcard: {h: 1000, go: `${tab("trail")}; selectOnly(S.devices[1].id); sheet("full"); setTimeout(() => document.querySelector("#panel").scrollTo({top: 0, behavior: "instant"}), 1500)`, wait: 2500, box: {1: "#hero", 2: "#act-ring", 3: row("#actions a,#actions button", "Nearby"), 4: "#act-watch", 5: "#act-share", 6: row("#actions a", "Navigate")}, after: `selectOnly(${bike}.id)`},
  trips: {h: 900, go: `${tab("trail")}; sheet("full"); S.view = "trips"; renderTrail(); setTimeout(() => document.querySelector("#panel").scrollTo({top: 99999}), 500)`, box: {1: "[data-view=trips]", 2: row("#panel div", "Farthest")}},
  insights: {h: 900, go: `${tab("trail")}; sheet("full"); S.view = "insights"; renderTrail(); setTimeout(() => document.querySelector("#panel").scrollTo({top: 99999}), 1200)`, wait: 2500, box: {1: "[data-view=insights]", 2: ".chart"}, after: `S.view = "timeline"; renderTrail()`},
  day: {h: 1180, go: `${tab("trail")}; openDay(${bike}, isoDay(Date.now() / 1000 - 86400))`, wait: 2500, box: {1: "#dlg [data-day]*", 2: "#dlg [data-playday]", 3: "#dlg .ride+"}},
  gpsoff: {h: 1180, go: `${tab("trail")}; openDay(${bike}, isoDay(Date.now() / 1000 - 9 * 86400))`, wait: 2500, box: {1: "#dlg [data-kmday]", 2: "#dlg .kv ~ .note+", 3: "text:#dlg .ride|estimated+"}},
  path: {h: 844, go: `${tab("trail")}; sheet("peek"); setTimeout(() => fitAll(), 500); setTimeout(() => { const via = S.tracks[S.selected].clean.find(p => p.via).via, [lat, lng] = via[via.length >> 1]; pathTap({latlng: {lat, lng}}); }, 1400)`, wait: 2600, box: {1: ".leaflet-popup-content-wrapper", 2: ".leaflet-popup-content .btn"}, after: "map.closePopup(); sheet('mini')"},
  mapalerts: {h: 1200, go: `${tab("trail")}; sheet("half"); openQuickAlerts()`, box: {1: "#qa-master", 2: row("#dlg .ncard,#dlg label,#dlg li", "Theft sound"), 3: "#dlg [data-qg=theft]", 4: "#dlg .nmore", 5: "#qa-reset", 6: "#qa-all"}},
  refuels: {h: 900, go: `closeAll(); S.gar = S.gar || {}; S.gar.view = "overview"; S.gar.recOpen = true; switchTab("garage")`, top: ".frec", box: {1: ".frec li:nth-child(1) .ftag", 2: ".frec li:nth-child(1) .fk", 3: ".frec li:nth-child(1) [data-fed]"}, after: "S.gar.recOpen = false"},
  odometer: {h: 1180, go: `${gar("overview")}; openOdo()`, box: {1: "#go-odo", 2: "#go-date", 3: "#go-save", 4: ["text:#dlg h3|meter and the GPS", "#go-check"], 5: "text:#dlg .field|All km like", 6: "#dlg .tech summary"}},
  tank: {h: 700, go: `${gar("overview")}; editTank()`, box: {1: "#tkf [name=tank_l]", 2: "#tkf [name=reserve_l]", 3: "#tkf [name=fuel_kmpl]", 4: "#tkf .btn"}},
  graphs: {h: 1230, go: `${gar("overview")}; setTimeout(() => document.querySelector("#panel").scrollTo({top: 99999}), 700)`, wait: 1800, box: {1: row("#tab-garage .rcard", "Running cost per month"), 2: row("#tab-garage .rcard", "fill by fill"), 3: row("#tab-garage .rcard", "Where the money went"), 4: "#g-imp", 5: "#g-xlsx", 6: "#g-csv"}},
  joyride: {h: 1180, go: joy, then: `document.querySelector("#jc-new").click()`, box: {1: "#gd-title", 2: "#gd-issue", 3: "#gd-quick", 4: "#gd-det", 5: "#dlg .gupload", 6: "#gd-save"}},
  facts: {h: 760, go: tab("emergency"), then: `document.querySelector("#em-edit").click()`, box: {1: "#bf label*", 2: "#bf .btn"}},
  reports2: {h: 1480, go: `S.rep = Object.assign(S.rep || {}, {more: true}); ${tab("reports")}`, wait: 3500, then: `const p = document.querySelector("#panel"), e = [...document.querySelectorAll("#tab-reports *")].filter(x => /^Engine time/i.test(x.innerText || "")).pop(); p.scrollTo({top: p.scrollTop + e.getBoundingClientRect().top - 110})`, box: {1: row(KPI, "Engine time"), 2: row(KPI, "Top speed"), 3: row(KPI, "Riding score"), 4: row(KPI, "Overspeed"), 5: row(KPI, "Bike battery"), 6: row("#tab-reports .rcard", "Distance per day")}, after: "S.rep.more = false"},
  daykm: {h: 640, go: tab("reports"), wait: 2500, then: `void editKm(${bike}, isoDay(Date.now() / 1000 - 86400))`, box: {1: "#ask .kmsrc .frow:nth-child(1)", 2: "#ask .kmsrc .frow:nth-child(2)", 3: "#ask [data-in]", 4: "#ask .btn.primary"}},
  speed: {h: 700, go: tab("me"), then: "editSpeedAlert()", box: {1: "#dlg .choices", 2: "#sp-v", 3: "#sp-save"}},
  bikeguard: {h: 1800, go: set("Bike guard"), top: secs("Bike guard"), box: {1: "[data-s=guard_enabled]", 2: "[data-s=guard_base_min]", 3: "[data-s=guard_move_sec]", 4: "[data-s=auto_arm]", 5: "[data-s=offline_alert_min]", 6: "[data-s=backup_tag]", 7: "[data-s=red_on_ignition]", 8: "[data-s=park_move_alert]", 9: "[data-s=low_volt_alert]"}},
  nightguard: {h: 720, go: set("Night guard"), top: secs("Night guard"), box: {1: "[data-ng]*", 2: "[data-s=night_guard_start]", 3: "[data-s=night_guard_end]"}},
  quiet: {h: 560, go: set("Quiet hours"), top: secs("Quiet hours"), box: {1: "[data-s=quiet_hours]", 2: "[data-s=quiet_start]", 3: "[data-s=quiet_end]"}},
  limits: {h: 600, go: set("Alert limits"), top: secs("Alert limits"), box: {1: "[data-s=watch_radius_m]", 2: "[data-s=silent_hours]", 3: "[data-s=move_alert_m]"}},
  summary: {h: 720, go: set("Daily and weekly report"), top: secs("Daily and weekly report"), box: {1: "[data-s=daily_summary]", 2: "[data-s=summary_hour]", 3: "#s-summary", 4: "[data-s=weekly_report]", 5: "[data-s=weekly_day]"}},
  checking: {h: 740, go: set("Checking and history"), top: secs("Checking and history"), box: {1: "[data-s=poll_seconds]", 2: "[data-s=retention_days]", 3: "[data-s=clock_12h]", 4: "[data-s=default_device]"}},
  stops: {h: 1060, go: set("Stops and path"), top: secs("Stops and path"), box: {1: "[data-s=stop_radius_m]", 2: "[data-s=stop_min_minutes]", 3: "[data-s=km_like_meter]", 4: "[data-s=road_measure]", 5: "[data-s=route_profile]"}},
  appearance: {h: 560, go: set("Appearance"), top: secs("Appearance"), box: {1: "#s-theme", 2: "#s-text"}},
  extra: {h: 680, go: set("Extra items"), top: secs("Extra items"), box: {1: "[data-s=show_nav_all]", 2: "[data-s=show_me_links]", 3: "[data-s=show_last_fuel]", 4: "[data-s=show_garage_more]"}},
  advanced: {h: 840, go: set("Advanced"), top: secs("Advanced"), box: {1: "[data-s=password_hint]", 2: "[data-s=public_url]", 3: row(`${secs("Advanced")} a,${secs("Advanced")} button`, "Open")}},
  theftask: {h: 844, go: `${tab("trail")}; sheet("half"); void startTheft(${bike})`, box: {1: "#ask input", 2: row("#ask button", "Turn on")}},
  theft: {h: 844, keep: 1, go: `[...document.querySelectorAll("#ask button")].find(b => /Turn on/.test(b.textContent)).click(); sheet("full"); setTimeout(() => document.querySelector(".theftbar").scrollIntoView({block: "center"}), 900)`, wait: 1800, box: {1: ".theftbar span", 2: "#th-share", 3: "#th-stop"}},
};

// in the page: the box of one selector. "a*" = all of them together, "a+" = with a little room around it,
// "text:root|words" = smallest match
function find(sel) {
  const room = sel.endsWith("+") ? 5 : 0;
  if (room) sel = sel.slice(0, -1);
  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 3 && r.height > 3; };
  let els = [];
  if (sel.startsWith("text:")) {
    const [root, words] = sel.slice(5).split("|");
    els = [...document.querySelectorAll(root)].filter(e => vis(e) && e.innerText.toLowerCase().includes(words.toLowerCase()))
      .sort((a, b) => a.innerText.length - b.innerText.length || a.offsetHeight - b.offsetHeight).slice(0, 1);
  } else if (sel.endsWith("*")) els = [...document.querySelectorAll(sel.slice(0, -1))].filter(vis);
  else els = [...document.querySelectorAll(sel)].filter(vis).slice(0, 1);
  if (!els.length) return null;
  const rs = els.map(e => e.getBoundingClientRect());
  const x = Math.min(...rs.map(r => r.left)), y = Math.min(...rs.map(r => r.top));
  return {x: x - room, y: y - room, w: Math.max(...rs.map(r => r.right)) - x + 2 * room, h: Math.max(...rs.map(r => r.bottom)) - y + 2 * room};
}

(async () => {
  fs.mkdirSync(OUT, {recursive: true});
  const only = ONLY ? ONLY.split(",") : null, jsonPath = path.join(OUT, "shots.json");
  const out = only && fs.existsSync(jsonPath) ? JSON.parse(fs.readFileSync(jsonPath)) : {}, lost = [];
  const browser = await chromium.launch();
  const open = async app => {
    const ctx = await browser.newContext({viewport: {width: 390, height: 844}, deviceScaleFactor: 2, isMobile: true, hasTouch: true, colorScheme: "light",
      timezoneId: process.env.TZ, geolocation: {latitude: 22.8150, longitude: 89.5535, accuracy: 12}, permissions: ["geolocation"]});
    const page = await ctx.newPage();
    page.on("pageerror", e => console.log("page error:", e.message));
    await page.addInitScript(() => { window.closeAll = () => document.querySelectorAll("dialog[open]").forEach(d => d.close()); });
    if (app) await page.addInitScript(() => { window.TagTrailApp = {appAlerts: () => "on|Connected|101", refreshAppAlerts() {}, ntfyInstalled: () => false, setAlertFlags() {}, popupBlocked: () => false, openNotificationSettings() {}, setAppAlerts() {}, version: () => "", setDark() {}, online() {},
      guardState: () => JSON.stringify({notifications: true, battery: true, location: true, always: false, watch: true, seen: Date.now() / 1000 - 300, bad: 0})}; });
    await page.route(u => u.origin !== new URL(BASE).origin, r => {          // no request leaves this computer
      const u = r.request().url(); let m = u.match(/x=(\d+)&y=(\d+)&z=(\d+)/), n = m && [m[1], m[2], m[3]];
      if (!n && (m = u.match(/\/(\d+)\/(\d+)\/(\d+)(@2x)?\.png/))) n = [m[2], m[3], m[1]];
      return n ? r.fulfill({contentType: "image/svg+xml", body: tile(...n.map(Number))}) : r.abort();
    });
    await page.goto(BASE); await page.waitForTimeout(3500);
    await page.evaluate(code => { (0, eval)(code); }, gar("overview"));       // several dialogs need the garage's data
    await page.waitForFunction("S.gar && S.gar.data"); await page.waitForTimeout(700);
    return page;
  };
  const take = async (page, id, s) => {
    await page.setViewportSize({width: 390, height: s.h});
    await page.evaluate(code => { (0, eval)(code); }, s.go);
    await page.waitForTimeout(s.wait || 1300);
    if (s.then) { await page.evaluate(code => { (0, eval)(code); }, s.then); await page.waitForTimeout(500); }
    if (s.top) { await page.evaluate(sel => { const p = document.querySelector("#panel"), e = document.querySelector(sel); p.scrollTo({top: p.scrollTop + e.getBoundingClientRect().top - p.getBoundingClientRect().top - 64, behavior: "instant"}); }, s.top); await page.waitForTimeout(400); }
    await page.evaluate(() => { document.activeElement?.blur(); const t = document.querySelector("#toast"); if (t) t.classList.remove("on", "show"); });
    await page.addStyleTag({content: "#toast{display:none!important}*{caret-color:transparent!important}"});
    const box = {};
    for (const [n, sel] of Object.entries(s.box)) {
      const bs = [];
      for (const q of [].concat(sel)) for (const one of q.startsWith("text:") ? [q] : q.split(/,(?=#|text:)/)) { const b = await page.evaluate(find, one); if (b) { bs.push(b); if (!Array.isArray(sel)) break; } }
      if (!bs.length) { lost.push(`${id} ${n}: ${sel}`); continue; }
      const x = Math.min(...bs.map(b => b.x)), y = Math.min(...bs.map(b => b.y));
      box[n] = [x, y, Math.max(...bs.map(b => b.x + b.w)) - x, Math.max(...bs.map(b => b.y + b.h)) - y].map(v => Math.round(v));
      if (box[n][1] < 0 || box[n][1] + box[n][3] > s.h + 2) lost.push(`${id} ${n}: off the picture (${box[n]}), change h or top`);
    }
    await page.screenshot({path: path.join(OUT, id + ".jpg"), type: "jpeg", quality: 62});
    out[id] = {w: 390, h: s.h, box};
    if (s.after) await page.evaluate(code => { (0, eval)(code); }, s.after);
  };
  // three screens at a time; theft mode shows up on every screen, so it is last and alone
  const jobs = [], last = [];
  for (const [id, s] of Object.entries(SHOTS)) {
    if (only && !only.includes(id)) continue;
    const to = id.startsWith("theft") ? last : jobs;
    if (s.keep && to.length) to[to.length - 1].push([id, s]); else to.push([[id, s]]);      // keep: goes on from the picture before it
  }
  const worker = async queue => {
    let web = null;
    for (let job; (job = queue.shift());) for (const [id, s] of job) await take(s.app ? await open(true) : web = web || await open(false), id, s);
  };
  await Promise.all([1, 2, 3].map(() => worker(jobs)));
  await worker(last);
  await browser.close();
  fs.writeFileSync(jsonPath, JSON.stringify(out));
  if (lost.length) { console.error("These numbered things were not found:\n  " + lost.join("\n  ")); process.exit(1); }
  console.log(Object.keys(out).length + " pictures");
})();
