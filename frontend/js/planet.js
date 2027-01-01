// ===========================================================================
// planet.js — the planet behind every page (planet/globe.js) and what a page asks of it.
//
// A page says it in its own markup, and may change it at any time:
//
//   data-camera="chat|answer|today|assets|soon"   where the planet stands. Without it: "soon", far below.
//   data-city="柏林"       the city that turns up to the line. Without it the line touches nothing, which
//                          is right for a page that has no figure to show yet (market.js knows the cities)
//   data-stage             the empty band above the line: its lower edge is where the line lies
//   data-touch             an input: line and planet meet at the end of what is typed into it (or, while
//                          a question is pointed at, at the end of data-ghost)
//   class="cover"          words that stand over land: the lights of the cities behind them go down
//
// Fusion says nothing of the kind (its scripts stay as they are), so its markup is known here: the line
// lies under its question.
//
// The public page has a planet to play with; it hands its own parts over with `mountSite`.
// Without WebGL the body has the class "nogl" and the line is drawn by the stylesheet.
// ===========================================================================
const FILES = ["/planet/data.js", "/planet/three.min.js", "/planet/globe.js"];
// Where the earth faces when no city is chosen: Europe while asking, East Asia otherwise.
const FACING = { chat: { lon: 8, lat: 47 }, assets: { lon: 108, lat: 24 }, today: { lon: 114, lat: 30 }, soon: { lon: 114, lat: 30 },
  answer: { lon: 114, lat: 30 } };

const ASK = ".fusion-composer", STAGE = `[data-stage],${ASK}`, TOUCH = "[data-touch],.fusion-input", COVER = ".cover,.stage+.choices,.fusion-controls,.fusion-examples,.fusion-workflows,.fusion-rail";

const view = document.getElementById("view");
let globe = null;
let site = null;
let camera = "";
let city = "";

const shown = (selector) => [...view.querySelectorAll(selector)].find((el) => el.offsetHeight) || null;

// ---- where line and planet meet --------------------------------------------------------------------
const pen = document.createElement("canvas").getContext("2d");
function endOfText(input) {
  const r = input.getBoundingClientRect(), look = getComputedStyle(input);
  const text = input.value || input.dataset.ghost || "";
  pen.font = `${look.fontWeight} ${look.fontSize} ${look.fontFamily}`;
  return r.left + r.width / 2 + Math.min(pen.measureText(text).width, r.width) / 2 + (text ? 3 : 0);
}

// Content that arrives above the line moves it; the planet follows in a moment instead of jumping. The
// scrolling of the page is no such move.
let stood = null, lag = 0, seen = 0;
function contact() {
  const stage = shown(STAGE), input = shown(TOUCH);
  const middle = document.documentElement.clientWidth / 2;
  const at = (stage ? stage.getBoundingClientRect().bottom : innerHeight * 0.84 - scrollY * 0.25) + scrollY;
  const now = performance.now();
  if (stood !== null && Math.abs(at - stood) > 1) lag += stood - at;
  stood = at;
  lag *= Math.exp(-(now - seen) / 160);
  if (Math.abs(lag) < 0.5 || Math.abs(lag) > innerHeight) lag = 0;
  seen = now;
  return { x: input ? endOfText(input) : middle, y: at - scrollY + lag, h: stage ? stage.offsetHeight : 150 };
}

// ---- every picture -----------------------------------------------------------------------------------
let turn = 0;
function onFrame(s) {
  if (s.view === "site") {
    if (site) site.onFrame(s);
  } else {
    const boxes = [...view.querySelectorAll(COVER)].filter((el) => el.offsetHeight).map((el) => el.getBoundingClientRect())
      .filter((r) => r.bottom > 0 && r.top < s.h);
    s.quiet("uQA", null);
    if (!boxes.length) s.quiet("uQB", null);
    else {
      const left = Math.min(...boxes.map((r) => r.left)), right = Math.max(...boxes.map((r) => r.right));
      const top = Math.max(-0.3 * s.h, Math.min(...boxes.map((r) => r.top)));
      const low = Math.min(1.3 * s.h, Math.max(...boxes.map((r) => r.bottom)));
      s.quiet("uQB", { x: (left + right) / 2, y: (top + low) / 2, rx: (right - left) * 0.8, ry: (low - top) * 0.82 });
    }
  }
  // the line of the mark turns with the great one
  const to = s.city ? (s.city.lon / 180) * 18 * s.amt : 0;
  turn += (to - turn) * 0.08;
  document.querySelectorAll(".mark line").forEach((line) => line.setAttribute("transform", `rotate(${turn.toFixed(2)} 34.6 38)`));
}

// ---- which page is open -------------------------------------------------------------------------------
function look() {
  if (!globe) return;
  const page = view.querySelector("[data-camera]");
  const wants = site ? "site" : page ? page.dataset.camera : view.querySelector(ASK) ? "chat" : "soon";
  if (wants !== camera) {
    camera = wants;
    globe.setView(wants, wants === "site" ? {} : { goal: FACING[wants] });
    if (wants !== "site") { city = ""; globe.select(null); }
  }
  if (wants === "site") return;
  const name = (page && page.dataset.city) || "";
  if (name === city) return;
  city = name;
  globe.select(globe.cities.find((c) => c.n === name) || null);
}

let waiting = 0;
new MutationObserver(() => { waiting = waiting || requestAnimationFrame(() => { waiting = 0; look(); }); })
  .observe(view, { childList: true, subtree: true, attributes: true, attributeFilter: ["data-camera", "data-city"] });

// ---- start -------------------------------------------------------------------------------------------
const load = (src) => new Promise((done, failed) => {
  document.head.append(Object.assign(document.createElement("script"), { src, async: false, onload: done, onerror: failed }));
});

// The planet, or null on a computer without WebGL.
export const ready = Promise.all(FILES.map(load)).then(() => {
  globe = window.TangentGlobe.start({
    canvas: document.getElementById("globe"), labels: document.getElementById("labels"), contact, onFrame,
    sections: () => (site ? site.sections() : []), dock: () => (site ? site.dock() : null), keep: () => (site ? site.keep() : []),
    onSelect: (c) => { if (site) site.onSelect(c); },
  });
  return globe;
}).catch((e) => { console.error(e); return null; }).then((started) => {
  if (!started) document.body.classList.add("nogl");
  look();
  return started;
});

// A short light where line and planet meet: a question was sent, files have arrived.
export const flare = (strength = 1) => { if (globe) globe.flare(strength); };

// The public page: { sections, dock, keep, onFrame, onSelect }. Gives the function that takes it away again.
export function mountSite(parts) {
  site = parts;
  look();
  return () => { if (site === parts) site = null; look(); };
}
