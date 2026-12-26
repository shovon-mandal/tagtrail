// node build.js <folder with the pictures of shots.js> [output folder]
// Makes TagTrail-manual.pdf (Bangla) and TagTrail-manual-en.pdf (English).
const fs = require("fs"), path = require("path"), {pathToFileURL} = require("url");
const {chromium} = require("playwright");
const guide = require("./content.js");
const pics = path.resolve(process.argv[2]), out = path.resolve(process.argv[3] || path.join(__dirname, ".."));
const FILES = {bn: "TagTrail-manual.pdf", en: "TagTrail-manual-en.pdf"};

// both languages are there, and the English one has no Bangla in it
(function check(x, at) {
  if (typeof x === "string") { if (/[\u0980-\u09ff]/.test(x)) throw new Error("no English for: " + x.slice(0, 80)); return; }
  if (Array.isArray(x)) {
    if (x.length === 2 && typeof x[0] === "string" && typeof x[1] === "string" && /[\u0980-\u09ff]/.test(x[0])) { check(x[1], at); return; }
    x.forEach(y => check(y, at)); return;
  }
  if (x && typeof x === "object") Object.values(x).forEach(y => check(y, at));
})(guide);

(async () => {
  const shots = JSON.parse(fs.readFileSync(path.join(pics, "shots.json")));
  for (const id in shots) shots[id].src = pathToFileURL(path.join(pics, id + ".jpg")).href;
  for (const b of guide.body) if (b.k === "pic") {
    if (!shots[b.id]) throw new Error("no picture " + b.id);
    if (Object.keys(shots[b.id].box).length !== b.items.length) throw new Error(`picture ${b.id}: numbers on it and lines in content.js differ`);
  }
  const css = fs.readFileSync(path.join(__dirname, "page.css"), "utf8").replaceAll("FONTS", pathToFileURL(path.join(__dirname, "fonts")).href);
  const browser = await chromium.launch();
  await Promise.all(Object.entries(FILES).map(async ([lang, name]) => {
    const file = path.join(pics, `guide-${lang}.html`);
    fs.writeFileSync(file, `<!doctype html><html lang="${lang}"><meta charset="utf-8"><title>TagTrail</title><style>${css}</style><body><div id="probe"></div></body></html>`);
    const page = await browser.newPage({viewport: {width: 794, height: 1123}});
    await page.goto(pathToFileURL(file).href);
    await page.addScriptTag({path: path.join(__dirname, "page.js")});
    const stamp = new Date().toLocaleDateString("en-GB", {day: "numeric", month: "long", year: "numeric", timeZone: "Asia/Dhaka"});
    const made = await page.evaluate(async ([g, s, l, d]) => {
      await Promise.all(["400", "600", "700"].flatMap(w => [document.fonts.load(w + " 14px Guide", "a"), document.fonts.load(w + " 14px GuideBn", "\u0995")]));
      return buildGuide(g, s, l, d);
    }, [guide, shots, lang, stamp]);
    await page.waitForLoadState("networkidle");
    await page.pdf({path: path.join(out, name), preferCSSPageSize: true, printBackground: true, outline: true, tagged: true});
    console.log(`${name}: ${made.pages} pages, ${made.parts} parts, ${(fs.statSync(path.join(out, name)).size / 1e6).toFixed(1)} MB`);
  }));
  await browser.close();
})().catch(e => { console.error(e.message || e); process.exit(1); });
