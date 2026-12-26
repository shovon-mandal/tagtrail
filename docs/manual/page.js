// Runs inside the browser: puts the words and the pictures on A4 pages.
// Every page gets a "back to contents" link, every contents line and "page N" gets a link to its page.
function buildGuide(guide, shots, lang, stamp) {
  const L = lang === "bn" ? 0 : 1;
  const t = x => Array.isArray(x) ? x[L] : x;
  const esc = s => s.replace(/&/g, "&amp;").replace(/</g, "&lt;");
  const rich = x => esc(t(x))
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
    .replace(/\{@(\w+)\}/g, (_, id) => `<a class="ref" href="#${id}">${t(guide.page)} 00</a>`);
  const el = (html, cls) => { const d = document.createElement("div"); d.className = "b " + (cls || ""); d.innerHTML = html; return d; };
  const item = (n, [head, text]) => `<div class="item"><span class="n">${n}</span><div><b>${rich(head)}</b>${t(text) ? ": " + rich(text) : ""}</div></div>`;

  // one picture, or a part of a long one (from..to in the picture's own pixels), with its numbered boxes
  function shot(id, width, from, to) {
    const s = shots[id], z = width / s.w;
    let marks = "";
    const badges = [];
    for (const [n, [x, y, w, h]] of Object.entries(s.box)) {
      if (y + h / 2 < from || y + h / 2 >= to) continue;
      const X = x * z, Y = (y - from) * z, W = w * z, H = h * z;
      marks += `<i style="left:${X}px;top:${Y}px;width:${W}px;height:${H}px"></i>`;
      const left = x + w / 2 < s.w / 2;
      if (left ? x > s.w * .15 : x + w < s.w * .85) {   // not beside a margin: the number sits on the box itself
        marks += `<u style="left:${X + W / 2 - 9.5}px;top:${Y - 16}px">${n}</u>`;
        continue;
      }
      badges.push({n, left, x: left ? X : X + W, y: Y + H / 2});
    }
    // the others stand in the margins; pushed apart where two boxes are on one line
    for (const side of [true, false]) {
      const list = badges.filter(b => b.left === side).sort((a, b) => a.y - b.y || a.x - b.x);
      list.forEach((b, i) => { b.at = Math.max(b.y, i ? list[i - 1].at + 20 : 9); });
      const low = (to - from) * z - 9;
      for (let i = list.length - 1; i >= 0; i--) list[i].at = Math.min(list[i].at, i === list.length - 1 ? low : list[i + 1].at - 20);
      for (const b of list) {
        const mx = side ? -11 : width + 11, dx = b.x - mx, dy = b.y - b.at;
        marks += `<s style="left:${mx}px;top:${b.at}px;width:${Math.hypot(dx, dy)}px;transform-origin:0 50%;transform:rotate(${Math.atan2(dy, dx)}rad)"></s>` +
          `<u style="left:${mx - 9.5}px;top:${b.at - 9.5}px">${b.n}</u>`;
      }
    }
    return `<div class="shot" style="width:${width}px;height:${(to - from) * z}px;background-image:url(${s.src});background-size:${width}px auto;background-position:0 ${-from * z}px">${marks}</div>`;
  }
  function picture(b, k = 1) {   // k: a little smaller, to fit
    const s = shots[b.id], items = b.items.map((x, i) => item(i + 1, x)).join(""), cap = `<h3>${rich(b.cap)}</h3>`;
    if (s.h <= 1250) return el(`${cap}<div class="row"><div class="shots">${shot(b.id, Math.min(300, 800 * s.w / s.h) * k, 0, s.h)}</div><div class="items">${items}</div></div>`, "pic");
    // a long page: two halves side by side, cut where no box is cut
    const hit = y => Object.values(s.box).some(([, by, , bh]) => bh < s.h / 3 && by - 6 < y && by + bh + 6 > y);
    let cut = Math.round(s.h / 2);
    for (let d = 0; d < 300; d++) { if (!hit(s.h / 2 + d)) { cut = s.h / 2 + d; break; } if (!hit(s.h / 2 - d)) { cut = s.h / 2 - d; break; } }
    const w = Math.min(262, 620 * s.w / Math.max(cut, s.h - cut)) * k;
    return el(`${cap}<div class="shots">${shot(b.id, w, 0, cut)}${shot(b.id, w, cut, s.h)}</div><div class="under">${items}</div>`, "pic");
  }
  const wiring = () => {
    const rows = [["#d92626", ["লাল", "Red"], ["Bike battery **+** (12 V), fuse দিয়ে", "Bike battery **+** (12 V), through a fuse"]],
      ["#222", ["কালো", "Black"], ["Battery **−** বা body earth", "Battery **−** or the frame"]],
      ["#e8730c", ["কমলা (ACC)", "Orange (ACC)"], ["চাবি on করলে যে তারে 12 V আসে", "The wire that has 12 V with the key on"]],
      ["#d8b400", ["হলুদ (থাকলে)", "Yellow (if any)"], ["লাগাবেন না: ইঞ্জিন বন্ধ করার relay-র জন্য", "Leave it: it is for an engine-cut relay"]]];
    return el(`<table><tr><th colspan="2">${t(["Tracker-এর তার", "Tracker wire"])}</th><th>${t(["কোথায় লাগবে", "Where it goes"])}</th></tr>` + rows.map(([c, a, b]) =>
      `<tr><td style="width:90px"><div style="height:7px;border-radius:4px;margin-top:7px;background:${c}"></div></td><td style="width:140px">${rich(a)}</td><td>${rich(b)}</td></tr>`).join("") +
      `</table><p style="margin-top:7px">${rich(["রঙ model অনুযায়ী আলাদা হতে পারে, tracker-এর সাথের কাগজ মিলিয়ে নিন।", "Colours can differ by model: check the paper that came with the tracker."])}</p>`);
  };

  const box = b => el(`<div class="box ${b.k}"><b>${t(guide.labels[b.k])}:</b> ${rich(b.t)}</div>`);

  // ---- pages
  const probe = document.getElementById("probe"), H = 985;
  const pages = [], where = {};
  let cur = null, used = 0, chapter = "", chapterNo = 0;
  function newPage() {
    const p = document.createElement("div");
    p.className = "page";
    p.innerHTML = `<div class="top"><span>TagTrail</span><span>${esc(chapter)}</span></div><div class="in"></div>
      <div class="foot"><a href="#contents">&#8592; ${esc(t(guide.back))}</a><span>${pages.length + 1}</span></div>`;
    document.body.append(p);
    pages.push(p);
    cur = p.querySelector(".in");
    used = 0;
  }
  const height = nodes => { probe.replaceChildren(...nodes); return probe.getBoundingClientRect().height; };
  function put(nodes) {
    const h = height(nodes);
    if (h > H) throw new Error("too tall for a page (" + Math.round(h) + "): " + nodes.map(n => n.textContent).join(" ").slice(0, 80));
    if (used + h > H) newPage();
    cur.append(...nodes);
    used += h;
    for (const n of nodes) for (const x of [n, ...n.querySelectorAll("[id]")]) if (x.id) where[x.id] = pages.length;
  }

  // cover and contents
  document.title = "TagTrail - " + t(guide.title);
  newPage();
  pages[0].innerHTML = `<div class="cover"><h1>TagTrail</h1><h2>${t(guide.title)}</h2><p>${t(guide.lead)}</p><p>${t(guide.lead2)}</p><p>${t(guide.sample)}</p>
    <a class="go" href="#contents">${t(guide.contents)} &#8594;</a><small>${t(guide.version)}: ${stamp}</small></div>`;
  newPage();
  const toc = cur;
  pages[1].querySelector(".foot a").remove();
  pages[1].querySelector(".foot").prepend(document.createElement("i"));

  // body: a heading stays with what follows it
  let held = [];
  const add = node => { put([...held, node]); held = []; };
  const lines = [];
  const beforeCode = b => (guide.body[guide.body.indexOf(b) + 1] || {}).k === "code";   // a command stays with the line that introduces it
  for (const b of guide.body) {
    if (b.k === "ch") {
      chapterNo++;
      chapter = `${chapterNo}. ${t(b.t)}`;
      newPage();
      const n = el(`<h1><span>${t(["অধ্যায়", "Chapter"])} ${chapterNo}</span>${rich(b.t)}</h1>${b.intro ? `<p class="intro">${rich(b.intro)}</p>` : ""}`);
      n.id = b.id; held = [n]; lines.push([b.id, chapter, "c"]);
    } else if (b.k === "h") {
      const n = el(`<h2>${rich(b.t)}</h2>`);
      n.id = b.id; held.push(n); lines.push([b.id, t(b.t), ""]);
    } else if (b.k === "p") { const n = el(`<p>${rich(b.t)}</p>`); if (held.length || beforeCode(b)) held.push(n); else add(n); }
    else if (b.k === "note" || b.k === "warn" || b.k === "ex") add(box(b));
    else if (b.k === "code") add(el(`<pre>${esc(t(b.t))}</pre>`));
    else if (b.k === "bullets") add(el(`<ul>${b.list.map(x => `<li>${rich(x)}</li>`).join("")}</ul>`));
    else if (b.k === "steps") {
      const list = b.list.map(([a, x], i) => el(`<div class="step"><span class="n">${b.from + i}</span><div><b>${rich(a)}</b>${t(x) ? `<br>${rich(x)}` : ""}</div></div>`));
      if (held.length && list.length > 1) held.push(list.shift());   // never a heading with one step alone under it
      const last = beforeCode(b) && list.pop();
      list.forEach(add);
      if (last) held.push(last);
    }
    else if (b.k === "pic") {
      // the lines and the box that follow belong to the picture: better a smaller picture than one line alone on a page
      const next = guide.body[guide.body.indexOf(b) + 1], tail = (b.after || []).map(x => el(`<p>${rich(x)}</p>`));
      if (next && guide.labels[next.k]) tail.push(box(next));
      const fit = (room, least) => { for (let k = 1; k >= least; k -= .03) if (height([...held, picture(b, k), ...tail]) <= room) return k; return 0; };
      add(picture(b, fit(H - used, .75) || fit(H, .5) || 1));
      for (const x of b.after || []) add(el(`<p>${rich(x)}</p>`)); }
    else if (b.k === "wiring") add(wiring());
    else if (b.k === "flow") add(el(b.rows.map(r => `<div class="flow">${r.map(([a, x]) => `<div><b>${rich(a)}</b>${rich(x)}</div>`).join("<em>&#8594;</em>")}</div>`).join("")));
    else if (b.k === "cards") add(el(`<div class="cards">${b.list.map(([a, ps]) => `<div><h4>${rich(a)}</h4>${ps.map(x => `<p>${rich(x)}</p>`).join("")}</div>`).join("")}</div>`));
    else if (b.k === "table") {
      const head = `<tr>${b.head.map(x => `<th>${rich(x)}</th>`).join("")}</tr>`, rows = b.rows.map(r => `<tr>${r.map(x => `<td>${rich(x)}</td>`).join("")}</tr>`);
      const whole = el(`<table>${head}${rows.join("")}</table>`);
      height([whole]);
      const cols = `<colgroup>${[...whole.querySelectorAll("th")].map(c => `<col style="width:${c.getBoundingClientRect().width}px">`).join("")}</colgroup>`;
      const make = rs => el(`<table style="table-layout:fixed">${cols}${head}${rs.join("")}</table>`);
      let from = 0;
      while (from < rows.length) {   // as many rows as fit, the rest on the next page with the head again
        let n = rows.length - from;
        const room = () => H - used - 1;
        while (n > 0 && height([...held, make(rows.slice(from, from + n))]) > room()) n--;
        if (n < Math.min(3, rows.length - from)) { newPage(); continue; }
        add(make(rows.slice(from, from + n)));
        from += n;
      }
    } else throw new Error("unknown block " + b.k);
  }
  if (held.length) put(held);
  probe.remove();

  const ids = new Set();
  for (const [id] of lines) { if (ids.has(id)) throw new Error("two parts with the id " + id); ids.add(id); }
  toc.innerHTML = `<div class="b" id="contents"><h1>${t(guide.contents)}</h1><p class="intro">${t(guide.tapHint)}</p></div>
    <div class="toc">${lines.map(([id, name, c]) => `<a class="${c}" href="#${id}"><span>${esc(name)}</span><b>${where[id]}</b></a>`).join("")}</div>`;
  if (toc.scrollHeight > H + 1 || toc.scrollWidth > toc.clientWidth + 1) throw new Error(`the contents do not fit on one page (${toc.scrollHeight} of ${H})`);
  for (const a of document.querySelectorAll("a.ref")) {
    const n = where[a.getAttribute("href").slice(1)];
    if (!n) throw new Error("link to an unknown part " + a.getAttribute("href"));
    a.textContent = `${t(guide.page)} ${n}`;
  }
  return {pages: pages.length, parts: lines.length};
}
