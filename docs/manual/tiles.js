// The sample map behind the pictures: drawn here from the sample routes, so no map service is
// contacted and no real place is shown. x/y/z -> a small SVG in the look of a street map.
const fs = require("fs"), path = require("path");
const routes = Object.values(JSON.parse(fs.readFileSync(path.join(__dirname, "routes.json"), "utf8")));
const px = ([lat, lon], z) => { const n = 256 * 2 ** z, s = Math.sin(lat * Math.PI / 180);
  return [(lon + 180) / 360 * n, (.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * n]; };
const lines = [...routes];
for (let i = 0; i < 26; i++) { const la = 22.79 + i * .0045, lo = 89.49 + i * .0045;     // side streets
  lines.push([[la, 89.47], [la + .004, 89.53], [la - .003, 89.62]]); lines.push([[22.77, lo], [22.83, lo + .004], [22.92, lo - .006]]); }
const river = [[22.77, 89.585], [22.80, 89.586], [22.83, 89.575], [22.86, 89.556], [22.92, 89.535]];
const parks = [[22.8205, 89.5490, 260], [22.8110, 89.5580, 320], [22.8990, 89.5000, 480], [22.8480, 89.5270, 500]];
module.exports = (x, y, z) => {
  const ox = x * 256, oy = y * 256, d = l => l.map((p, i) => { const [a, b] = px(p, z); return `${i ? "L" : "M"}${(a - ox).toFixed(1)} ${(b - oy).toFixed(1)}`; }).join("");
  const k = 2 ** (z - 15), w = v => Math.max(1, v * Math.min(k, 3));
  const st = (l, c, v) => `<path d="${d(l)}" fill="none" stroke="${c}" stroke-width="${w(v)}" stroke-linejoin="round" stroke-linecap="round"/>`;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"><rect width="256" height="256" fill="#eef0ea"/>`
    + parks.map(([a, b, r]) => { const [cx, cy] = px([a, b], z); return `<circle cx="${cx - ox}" cy="${cy - oy}" r="${r / 4.4 * k}" fill="#cfe6c8"/>`; }).join("")
    + st(river, "#a9d3ec", 46) + lines.slice(routes.length).map(l => st(l, "#dcdcd6", 5) + st(l, "#fff", 3.4)).join("")
    + routes.map(l => st(l, "#e2bd5a", 10)).join("") + routes.map(l => st(l, "#ffe39a", 7)).join("") + `</svg>`;
};
