// surface.js (v3, 2026-12-24) - shared motion of the intro + FINAL screens. Keep both copies identical.
// Load AFTER gsap.min.js + names.js, BEFORE the page's own script.
// One idea: the screens and the scoreboard are the same object. A dark surface in the scoreboard's
// exact place opens into a card and closes back into it; the logos travel to and from the logo
// slots on the board. Everything moves on critically damped springs (no bounce), except the coins.
(function () {
  // The finished scoreboard on the 1920x1080 layout. From build-scoreboard.lua: BAR_WIDTH 0.95, bar height 0.115,
  // OVERALL_SIZE 0.7125, BAR_RAISE 0.025, LOGO_START 0.018, LOGO_H 0.78. Change these if the board changes.
  const BAR = { l: 310, t: 884.5, w: 1300, h: 88.5, r: 20 };
  const CARD = { l: 140, t: 97, w: 1640, h: 876, r: 44 };
  const SLOT = { y: 928.8, x: [369, 1551], scale: 88.5 / 244 };   // coin scale at which the logo is board-sized

  // spring as a tween ease: critically damped, normalised so it ends exactly on 1
  const spring = w => { const f = t => 1 - (1 + w * t) * Math.exp(-w * t), k = f(1); return p => p >= 1 ? 1 : f(p) / k; };
  const SOFT = spring(9), FIRM = spring(7);
  // under-damped (about 80 %): the toss, a small overshoot at the top before it lands
  const TOSS = p => p >= 1 ? 1 : 1 - Math.exp(-7.2 * p) * (Math.cos(5.4 * p) + (7.2 / 5.4) * Math.sin(5.4 * p)) * (1 - p * p);

  const inset = b => `inset(${b.t}px ${1920 - b.l - b.w}px ${1080 - b.t - b.h}px ${b.l}px round ${b.r}px)`;
  const box = b => ({ left: b.l, top: b.t, width: b.w, height: b.h, borderRadius: b.r });
  const seed = { l: 810, t: BAR.t, w: 300, h: BAR.h, r: BAR.r };

  function init(from) {
    gsap.set("#surface", { clipPath: inset(from), opacity: 0 });
    gsap.set("#rim", Object.assign(box(from), { opacity: 0 }));
    gsap.set("#surface .card", { opacity: 0 });
  }
  const move = (tl, a, b, at, dur, ease) => tl
    .fromTo("#surface", { clipPath: inset(a) }, { clipPath: inset(b), duration: dur, ease, immediateRender: false }, at)
    .fromTo("#rim", box(a), Object.assign(box(b), { duration: dur, ease, immediateRender: false }), at);
  // the surface appears in the scoreboard's place and opens; fromBar: the board is already there
  function open(tl, at, fromBar) {
    init(fromBar ? BAR : seed);
    tl.to("#surface, #rim", { opacity: 1, duration: 0.3, ease: "power1.out" }, at)
      .to("#scrim", { opacity: 0.5, duration: 1.1, ease: "sine.inOut" }, at + 0.1);
    if (!fromBar) move(tl, seed, BAR, at, 0.5, SOFT);
    const go = at + (fromBar ? 0.3 : 0.42);
    tl.to("#surface .card", { opacity: 1, duration: 0.4, ease: "sine.inOut" }, go - 0.08);
    move(tl, BAR, CARD, go, 1.35, FIRM);
    return go;
  }
  function close(tl, at) {
    move(tl, CARD, BAR, at, 1.15, FIRM);
    tl.to("#surface .card", { opacity: 0, duration: 0.5, ease: "sine.inOut" }, at + 0.55)
      .to("#scrim", { opacity: 0, duration: 0.95, ease: "sine.inOut" }, at + 0.05);
  }
  // text: rises a little and comes into focus / goes out of focus
  const show = (tl, el, at, o) => tl.fromTo(el, { opacity: 0, y: 26, filter: "blur(9px)" },
    Object.assign({ opacity: 1, y: 0, filter: "blur(0px)", duration: 1.1, ease: SOFT }, o || {}), at);
  const hide = (tl, el, at, o) => tl.to(el, Object.assign({ opacity: 0, y: -12, filter: "blur(7px)", duration: 0.32, ease: "power2.in" }, o || {}), at);

  const BALL = (() => {
    const g = [0, 120, 240].map(a => `<g transform="rotate(${a})"><path d="M0 0 C 0 -45 35 -78 70 -71"/><path d="M-30 -17 C -34 -60 0 -97 30 -95"/></g>`).join("");
    return `<svg viewBox="-115 -115 230 230" fill="none" stroke="#f7f4ee" stroke-opacity=".82" stroke-width="7" stroke-linecap="round" stroke-linejoin="round"><circle r="100"/>${g}</svg>`;
  })();
  const EDGES = 9, THICK = 26;
  function coin(id, team, side) {
    const el = document.getElementById(id);
    el.className = "coin"; el.style.setProperty("--c", side ? "var(--opp)" : "var(--team)");
    el.innerHTML = '<div class="edge"></div>'.repeat(EDGES) + '<div class="body"></div><div class="face"></div>';
    const face = el.lastChild;
    if (team.logo) { const i = document.createElement("img"); i.src = team.logo; i.alt = ""; face.appendChild(i); } else face.innerHTML = BALL;
    return { el, logo: !!team.logo, side, edges: [...el.querySelectorAll(".edge")], body: el.querySelector(".body"), face };
  }
  // turn the coin about its upright axis from `turns` before facing us to facing us. Plain scaleX / x
  // tweens whose eases are the cos / sin of the angle: no 3D layers, so every frame renders the same.
  function spin(tl, c, at, dur, turns) {
    const E = spring(6.2), ang = p => (1 - E(p)) * turns * 2 * Math.PI;
    const cos = p => p >= 1 ? 1 : Math.max(0.004, Math.abs(Math.cos(ang(p))));
    // the visible side always leads; the edge shows on the side turning away
    const lean = p => { const a = ang(p); return p >= 1 ? 0 : Math.sin(a) * (Math.cos(a) < 0 ? -1 : 1); };
    tl.fromTo([c.body, ...c.edges], { scaleX: 0 }, { scaleX: 1, duration: dur, ease: cos }, at)
      .fromTo(c.face, { scaleX: 0 }, { scaleX: 1, duration: dur, ease: cos }, at)
      .fromTo(c.face, { opacity: 0 }, { opacity: 1, duration: dur, ease: p => p >= 1 || Math.cos(ang(p)) > 0 ? 1 : 0 }, at);
    c.edges.forEach((e, i) => tl.fromTo(e, { x: 0 }, { x: -THICK * (i + 1) / EDGES, duration: dur, ease: lean }, at));
  }

  // rolling digits: each digit is a short strip that rolls up to its value
  const digits = (n, sign) => `<span class="odo">${sign ? `<i>${sign}</i>` : ""}${String(n).split("").map((d, k) => {
    const len = 6 + k * 4, seq = Array.from({ length: len }, (_, i) => (((+d - (len - 1 - i)) % 10) + 10) % 10);
    return `<span class="col"><span class="strip" data-n="${len}"><b>&nbsp;</b>${seq.map(x => `<b>${x}</b>`).join("")}</span></span>`;
  }).join("")}</span>`;
  const roll = (tl, root, at, dur) => root.querySelectorAll(".strip").forEach((s, i) => {
    const n = +s.dataset.n;
    tl.fromTo(s, { yPercent: 0 }, { yPercent: -100 * n / (n + 1), duration: dur || 1.4, ease: SOFT }, at + i * 0.05);
  });

  // ---- words. The workflow sends capitals ("SAT, OCT 25, 2026", "BEST OF 3"); these screens use sentence case.
  const SMALL = /^(of|the|and|at|in|for|to|de|du|la|le|les|et)$/i;
  function title(t) {                       // ALL CAPS / all lower-case names only; mixed case is left as typed
    t = String(t || "");
    if (t !== t.toUpperCase() && t !== t.toLowerCase()) return t;
    return t.split(" ").map((w, i) => /\d/.test(w) ? w.toUpperCase() : (i && SMALL.test(w)) ? w.toLowerCase()
      : (w.length <= 3 && w === w.toUpperCase() && !SMALL.test(w)) ? w : w.charAt(0).toUpperCase() + w.slice(1).toLowerCase()).join(" ");
  }
  const sentence = t => { t = String(t || ""); return t.charAt(0).toUpperCase() + t.slice(1).toLowerCase(); };
  function longDate(t) {
    const d = new Date(String(t || "").replace(/^[A-Z]{3},\s*/i, ""));
    return isNaN(d) ? String(t || "") : d.toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric", year: "numeric" });
  }
  // "2026–27" from the workflow is shown as the full years
  const season = t => String(t || "").replace(/^(\d{2})(\d{2})\s*[–-]\s*(\d{2})$/, (m, c, a, b) => c + a + "–" + (+b < +a ? +c + 1 : c) + b);

  const fonts = () => Promise.all(['420 80px "Newsreader"', '500 30px "Instrument Sans"', '600 30px "Instrument Sans"'].map(f => document.fonts.load(f))).catch(() => {});
  // preview only (never used by the workflow): index.html?p=1 draws at 1920x1080 over a stand-in plate
  if (new URLSearchParams(location.search).get("p")) document.documentElement.classList.add("preview");
  window.SF = { BAR, CARD, SLOT, SOFT, FIRM, TOSS, spring, open, close, show, hide, coin, spin, digits, roll, title, sentence, longDate, season, fonts };
})();
