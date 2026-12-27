"use strict";
const $ = (id) => document.getElementById(id);
/* A check means open and a cross means closed. No plus or minus: those belong to the map's zoom buttons. */
const STATUS = {
  open: ["✓", "In the plan"], opened: ["✓", "Opened by the new plan"],
  closed_by_choice: ["×", "Closed by the new plan"], forced_closed: ["×", "Closed by an update"],
  not_used: ["", "Not in the plan"],
};
const CHANGES = { closed: "Closed", capacity_reduced: "Less capacity", staff_reduced: "Fewer staff", hours_changed: "New hours today", reopened: "Reopened" };
const UNITS = {
  capacity_reduced: { percent_remaining: "% of capacity left", percent_lost: "% of capacity lost", people_remaining: "people it can hold", people_lost: "fewer people" },
  staff_reduced: { staff_missing: "staff missing", staff_remaining: "staff left", percent_remaining: "% of staff left", percent_lost: "% of staff lost" },
};
let setup, state, map, markers = {}, farLayer, city, busy = false;

/* Build elements with textContent only, so message text can never become HTML. */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v === true) node.setAttribute(k, "");
    else if (v !== false && v != null) node.setAttribute(k, v);
  }
  node.append(...children.filter((c) => c != null));
  return node;
}
const clock = (t) => { const [h, m] = t.split(":").map(Number); return `${h % 12 || 12}${m ? ":" + String(m).padStart(2, "0") : ""} ${h < 12 ? "AM" : "PM"}`; };
const plain = (text) => text.replace(/\b(?:[01]\d|2[0-3]):[0-5]\d\b/g, clock);
const percent = (n) => (100 * n).toFixed(1) + "%";
const siteName = (id) => state.sites.find((s) => s.id === id).name;
const symbol = (status, number) => el("span", { class: `sym ${status}`, "aria-hidden": "true" }, number ? String(number) : STATUS[status][0]);

let sayTimer;
function say(text, working = false) { // a finished message leaves after a while; the page itself shows the same result
  clearTimeout(sayTimer);
  $("status").textContent = text; $("status").classList.toggle("busy", working);
  if (text && !working) sayTimer = setTimeout(() => say(""), 6000);
}
function showError(text) { $("error").querySelector("p").textContent = text; $("error").hidden = !text; }

async function call(path, body, method = "POST") {
  let reply;
  try {
    reply = await fetch(path, { method, headers: { "Content-Type": "application/json", ...(state ? { "X-Oasis-Run": state.run } : {}) }, body: method === "POST" ? JSON.stringify(body || {}) : undefined });
  } catch { throw new Error("Could not reach the Oasis server. Check that it is running, then try again."); }
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) throw new Error(typeof data.detail === "string" ? plain(data.detail) : "That could not be accepted. Please check what you entered.");
  return data;
}

/* Run one action at a time, with loading, success and error messages. */
async function act(working, path, body, done) {
  if (busy) return;
  busy = true; showError(""); say(working, true); lock();
  try {
    state = await call(path, body);
    busy = false; render(); say(typeof done === "function" ? done() : done);
    return true;
  } catch (error) {
    busy = false; say(""); showError(error.message);
    return false;
  } finally { lock(); }
}
/* After an action, go to the part of the page it changed. */
function jump(section, focus, block = "start") {
  focus.focus({ preventScroll: true }); section.scrollIntoView({ block });
}
function lock() {
  document.querySelectorAll("#work button, #sample").forEach((b) => { b.disabled = busy || b.dataset.off === "yes"; });
}

/* ---------- map ---------- */
const FILL = ["#e4ebee", "#c3d8e9", "#9cc1e2", "#6e9fce", "#3f74af"];
function drawMap(tracts) {
  map = L.map("map", { scrollWheelZoom: false, zoomSnap: 0.25, zoomAnimation: false }); // without the animation, no fast click is lost
  const box = map.getContainer(); // Leaflet focuses the map after a zoom click; do not let that scroll the page
  box.focus = () => HTMLElement.prototype.focus.call(box, { preventScroll: true });
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 17, attribution: "© <a href='https://www.openstreetmap.org/copyright'>OpenStreetMap</a> contributors" }).addTo(map);
  const layer = L.geoJSON(tracts, {
    style: (f) => ({ color: "#0C1B48", weight: 0.5, opacity: 0.45, fillOpacity: 0.9, fillColor: f.properties.level == null ? "#ECE6DC" : FILL[f.properties.level], dashArray: f.properties.level == null ? "3 3" : null }),
    onEachFeature: (f, l) => l.on({ mouseover: () => l.setStyle({ weight: 2.5, opacity: 1 }), mouseout: () => layer.resetStyle(l) }).bindPopup(() => {
      const p = f.properties;
      return el("div", {}, el("strong", {}, `Census tract ${p.tract}`), el("br"), `Residents: ${p.population.toLocaleString()}`, el("br"),
        p.score == null ? "No vulnerability score" : `Vulnerability score: ${p.score.toFixed(2)} (fifth ${p.level + 1} of 5)`,
        ...(p.no_site_near ? [el("br"), "No possible site within 1 mile"] : []));
    }),
  }).addTo(map);
  farLayer = L.geoJSON(tracts, { filter: (f) => f.properties.no_site_near, interactive: false, style: { stroke: false, fillColor: "url(#hatch)", fillOpacity: 0.45 } }).addTo(map);
  city = layer.getBounds();
  map.fitBounds(city, { padding: [4, 4] });
  map.setMinZoom(map.getZoom() - 1); map.setMaxZoom(15); map.setMaxBounds(city.pad(0.5)); // keep the city in reach
}
/* A planned site that cannot run yet at the current time, such as one that opens at 4 PM. */
function opensLater(s) {
  const left = s.blocks.filter((b) => !b.past), next = left.find((b) => b.open);
  return ["open", "opened"].includes(s.status) && next && next !== left[0] ? `Not open yet. Opens at ${clock(`${BLOCK_HOURS[next.name][0]}:00`)}.` : null;
}
function sitePopup(s) {
  const blocks = s.blocks.filter((b) => !b.past);
  return el("div", {}, el("strong", {}, s.name), el("br"), STATUS[s.status][1], el("br"), ...(opensLater(s) ? [el("strong", {}, opensLater(s)), el("br")] : []), `${s.category}, ${s.address}`, el("br"),
    blocks.map((b) => `${b.name}: ${b.open ? b.room + " places" : "closed"}`).join("; "), el("br"),
    el("em", {}, `Places are assumed${s.reduced ? "; reduced by an update" : ""}`),
    stepNumber(s.id) ? el("div", { class: "row" }, el("button", { type: "button", onclick: () => jump($("replan-area"), $("results-title")) }, "Back to the steps")) : null);
}
/* Sites the last re-plan changed get a larger symbol. */
const wasChanged = (s) => ["opened", "closed_by_choice"].includes(s.status) || Boolean(state.result?.forced_closed.includes(s.id));
function drawSites() {
  if (!map) return;
  const height = map.getSize().y;
  map.invalidateSize({ pan: false });
  if (map.getSize().y !== height) map.fitBounds(city, { padding: [4, 4], animate: false }); // the legend grew, so keep the whole city in view
  Object.values(markers).forEach((m) => m.remove());
  markers = {};
  const order = ["not_used", "open", "forced_closed", "closed_by_choice", "opened"];
  for (const s of [...state.sites].sort((a, b) => order.indexOf(a.status) - order.indexOf(b.status))) {
    const number = stepNumber(s.id), node = symbol(s.status, number), changed = wasChanged(s), called = number ? `${number}. ${s.name}` : s.name;
    if (changed) node.classList.add("changed");
    const icon = L.divIcon({ className: "", html: node, iconSize: [24, 24] });
    const m = L.marker([s.lat, s.lon], { icon, zIndexOffset: 1000 * order.indexOf(s.status) }).bindPopup(() => sitePopup(s), { maxWidth: Math.min(300, map.getSize().x - 110), autoPanPaddingTopLeft: [50, 8], autoPanPaddingBottomRight: [8, 8] }).addTo(map);
    m.getElement().setAttribute("aria-label", `${called}: ${STATUS[s.status][1]}${opensLater(s) ? `. ${opensLater(s)}` : ""}`);
    m.bindTooltip(el("div", {}, el("strong", {}, called), el("br"), STATUS[s.status][1]), { className: "change", direction: "auto", offset: [changed ? 22 : 16, 0], opacity: 1 }); // on hover or keyboard focus
    m.on("popupopen", () => m.closeTooltip());
    markers[s.id] = m;
  }
}

/* ---------- page parts ---------- */
function renderSites() {
  $("site-legend").replaceChildren(...Object.entries(STATUS).filter(([key]) => state.sites.some((s) => s.status === key)).map(([key, [, label]]) =>
    el("li", {}, ...(steps().some((id) => site(id).status === key) ? steps().filter((id) => site(id).status === key).map((id) => symbol(key, stepNumber(id))) : [symbol(key)]), `${label} (${state.sites.filter((s) => s.status === key).length})`)));
  $("site-rows").replaceChildren(...[...state.sites].sort((a, b) => a.name.localeCompare(b.name)).map((s) =>
    el("tr", {}, el("th", { scope: "row" }, s.name), el("td", {}, `${STATUS[s.status][0]} ${STATUS[s.status][1]}`),
      ...s.blocks.filter((b) => !b.past).map((b) => el("td", {}, b.open ? String(b.room) : "closed")))));
  drawSites();
}

function quoted(message, parts) { // the server finds the quote, so the highlight and the check always agree
  if (!parts) return el("blockquote", {}, message);
  return el("blockquote", {}, "“", el("mark", {}, parts[1]), "”");
}

function picker(id, label, options, value) {
  const select = el("select", { id }, ...options.map(([v, text]) => el("option", { value: v, selected: v === (value ?? "") }, text)));
  return el("div", {}, el("label", { for: id }, label), select);
}
function timeOptions(first, value) {
  const list = [["", first]];
  for (let t = 9 * 60; t <= 21 * 60; t += 30) { const s = `${String(Math.floor(t / 60)).padStart(2, "0")}:${String(t % 60).padStart(2, "0")}`; list.push([s, clock(s)]); }
  if (/^([01]\d|2[0-3]):[0-5]\d$/.test(value || "") && !list.some(([v]) => v === value)) list.push([value, clock(value)]);
  return list;
}

/* The question, plus only the fields needed to answer it. */
function questionBox(c) {
  const about = new Set(c.questions.map((q) => q.about)), id = (n) => `u${c.id}-${n}`, fields = [];
  if (about.has("site")) fields.push(picker(id("site"), "Which site?", [["", "Choose a site"], ...setup.sites.map((s) => [s.id, s.name])], c.site_id));
  if (about.has("change")) fields.push(picker(id("change"), "What changed?", [["", "Choose a change"], ...Object.entries(CHANGES)], c.change_type));
  if (about.has("amount")) {
    fields.push(el("div", {}, el("label", { for: id("amount") }, "How much?"), el("input", { type: "number", id: id("amount"), min: 0, step: "any", value: c.amount })));
    fields.push(picker(id("unit"), "Measured in", Object.entries(UNITS[c.change_type]), c.amount_unit));
  }
  if (about.has("time")) {
    fields.push(picker(id("start"), c.change_type === "hours_changed" ? "Opens" : "Starts", timeOptions(c.change_type === "hours_changed" ? "Usual opening time" : "Now (12 PM)", c.start_time), c.start_time));
    fields.push(picker(id("end"), c.change_type === "hours_changed" ? "Closes" : "Ends", timeOptions(c.change_type === "hours_changed" ? "Usual closing time" : "End of the day", c.end_time), c.end_time));
  }
  const send = async (body) => {
    if (await act("Checking your answer…", `/api/updates/${c.id}/answer`, body, () => {
      const left = state.cards.find((x) => x.id === c.id).questions.length;
      return left ? `Update ${c.id} still has ${left} question${left > 1 ? "s" : ""}.` : `Update ${c.id} passed every check and is ready to approve.`;
    })) { const card = $(`card-${c.id}`); jump(card.closest(".card"), card, "nearest"); }
  };
  const submit = (event) => {
    event.preventDefault();
    const value = (n) => $(id(n)).value, body = {};
    if (about.has("site")) body.site_id = value("site");
    if (about.has("change")) body.change_type = value("change");
    if (about.has("amount")) { body.amount = value("amount") === "" ? null : Number(value("amount")); body.amount_unit = value("unit"); }
    if (about.has("time")) { body.start_time = value("start") || null; body.end_time = value("end") || null; }
    if (body.site_id === "" || body.change_type === "" || ("amount" in body && body.amount === null)) return showError(`Update ${c.id}: please fill in every answer first.`);
    send(body);
  };
  return el("form", { class: "ask", onsubmit: submit, id: id("ask") },
    el("p", { class: "flag" }, "Needs your answer"), el("ul", { class: "failed", "aria-label": "Checks not passed" }, ...c.checks.filter((k) => !k.passed).map(checkLine)), ...c.questions.map((q) => el("p", {}, plain(q.text))),
    fields.length ? el("div", { class: "fields" }, ...fields) : null,
    el("div", { class: "row" },
      fields.length ? el("button", { class: "dark" }, "Save answer") : null,
      c.can_replace_earlier ? el("button", { type: "button", onclick: () => send({ replace_earlier: true }) }, "Use this one instead of the earlier update") : null),
    !fields.length && !c.can_replace_earlier ? el("p", { class: "soft" }, about.has("conflict") ? "Reject the update that is wrong." : "Reject this update to continue.") : null);
}

/* The site, change and time as separate facts. The server decides when a time is not confirmed. */
function facts(c) {
  const unit = c.amount != null && UNITS[c.change_type]?.[c.amount_unit];
  const change = !c.change_type ? "Not clear" : CHANGES[c.change_type] + (unit ? `: ${c.amount}${unit.startsWith("%") ? "" : " "}${unit}` : "");
  const at = (t, otherwise) => t ? clock(t) : otherwise;
  const time = c.summary.endsWith("time not confirmed") ? null
    : c.change_type === "hours_changed" ? `Open ${at(c.start_time, "usual opening")} to ${at(c.end_time, "usual closing")}`
    : c.change_type === "reopened" ? `From ${clock(c.start_time || state.time)}`
    : `${clock(c.start_time || state.time)} to ${at(c.end_time, "end of day")}`;
  const fact = (label, value, open) => el("div", {}, el("dt", {}, label), el("dd", { class: open ? "open" : null }, value));
  return el("dl", { class: "facts" }, fact("Change", change, !c.change_type), fact("Time", time || "Not confirmed", !time));
}
/* Passed checks fold away. Anything else stays in view, next to its question. */
const UNSETTLED = { "Quote is in the message": "Quote", "Matches one known site": "Site", "Change and amount are clear": "Change or amount", "Time is clear": "Time", "No conflict with other updates": "Conflict check" };
function checkLine(k) {
  return el("li", {}, el("b", { "aria-hidden": "true" }, k.passed ? "✓" : k.passed === null ? "…" : "?"), `${k.passed ? k.label : UNSETTLED[k.label] || k.label}: ${k.passed ? "passed" : k.passed === null ? "waiting" : "needs an answer"}`);
}
function passedChecks(c) {
  const passed = c.checks.filter((k) => k.passed);
  return passed.length ? el("details", { class: "checks" }, el("summary", {}, `Show checks (${passed.length} passed)`), el("ul", {}, ...passed.map(checkLine)),
    el("p", {}, `Read by ${c.source}.`), el("p", {}, `Full message: “${c.message}”`)) : null;
}

function renderCard(c) {
  const pending = c.status === "pending", asking = c.questions.length > 0;
  const title = el("h3", { id: `card-${c.id}`, tabindex: "-1" }, el("span", {}, `Update ${c.id} `), c.site_id ? siteName(c.site_id) : `“${c.site_text}”`);
  const reader = el("p", { class: "reader" }, c.backup_reader ? "Read by keyword backup" : "Read by AI");
  if (!pending) return el("article", { class: "card done", "aria-labelledby": `card-${c.id}` }, title, reader, el("p", {}, plain(c.summary.slice(c.summary.indexOf(": ") + 2)).replace(/^./, (x) => x.toUpperCase())), el("p", { class: "tag" }, { approved: "✓ Approved", rejected: "× Rejected", superseded: "Replaced by a later update" }[c.status]));
  const decide = async (verb, done) => {
    if (await act(`Saving…`, `/api/updates/${c.id}/${verb}`, {}, done)) {
      const next = state.cards.find((x) => x.status === "pending");
      if (next) { const card = $(`card-${next.id}`); jump(card.closest(".card"), card, "nearest"); }
      else jump($("replan-area"), state.can_replan ? $("replan") : $("plan-title")); // everything is decided
    }
  };
  return el("article", { class: `card${asking ? " asking" : ""}`, "aria-labelledby": `card-${c.id}` }, title, reader, facts(c),
    c.backup_reader ? el("p", { class: "backup" }, "⚠ The AI was not available, so the simpler backup keyword parser read this message. Please check it carefully.") : null,
    quoted(c.message, c.quote_parts),
    asking ? questionBox(c) : null,
    el("div", { class: "row" },
      el("button", { class: "primary", "data-off": asking ? "yes" : "no", disabled: asking, "aria-label": `Approve update ${c.id}`, onclick: () => decide("approve", `Update ${c.id} approved. The plan has not changed yet.`) }, "Approve"),
      el("button", { "aria-label": `Reject update ${c.id}`, onclick: () => decide("reject", `Update ${c.id} rejected.`) }, "Reject")),
    asking ? el("p", { class: "soft" }, c.questions.some((q) => q.about === "quote") ? "This update cannot be approved." : "To turn on Approve, answer the questions above and save.") : null,
    passedChecks(c));
}

function renderCards() {
  $("cards").replaceChildren(...(state.cards.length ? [...state.cards].sort((a, b) => (b.status === "pending") - (a.status === "pending") || a.id - b.id).map(renderCard)
    : [el("p", {}, "Nothing to check yet. Read a message, and each update in it will appear here for you to approve or reject.")]));
  packCards(); $("cards").querySelectorAll(".card").forEach((card) => cardSizes.observe(card));
  $("skipped").replaceChildren(...state.skipped.map((text) => el("div", { class: "skipped" }, el("p", {}, el("strong", {}, "This part was not turned into an update: "), `“${text}”`),
    el("div", { class: "row" }, el("button", { type: "button", onclick: () => read(text) }, "Read this part on its own")))));
}

/* Fill the gaps under short cards: each card goes to the column that is free first. */
function packCards() {
  const grid = $("cards"), cards = [...grid.querySelectorAll(":scope > .card")], style = getComputedStyle(grid);
  const columns = style.gridTemplateColumns.split(" ").length, gap = parseFloat(style.columnGap), free = Array(columns).fill(0);
  grid.classList.toggle("packed", cards.length > 0 && columns > 1);
  for (const card of cards) {
    if (columns < 2) { card.style.gridArea = ""; continue; }
    const height = Math.ceil(card.getBoundingClientRect().height + gap),
      column = card.dataset.of === `${columns}` ? Number(card.dataset.column) : free.indexOf(Math.min(...free)); // stay put when a card only grows
    card.dataset.of = columns; card.dataset.column = column;
    card.style.gridArea = `${free[column] + 1} / ${column + 1} / span ${height} / auto`;
    free[column] += height;
  }
}
const cardSizes = new ResizeObserver(packCards); // a card opens its checks, or the window changes
cardSizes.observe($("cards"));

/* ---------- the decision ----------
   Everything below is read from the last result. Nothing here depends on which message was sent. */
const planShown = () => Boolean(state.result) && !state.can_replan; // a newer approved update makes the last result out of date
const shouldSwitch = (r) => r.changes_used > 0 && r.against.keep_old.planning_objective === "better";
/* The numbered steps, in order: sites to open, then sites to close. */
const steps = () => planShown() && shouldSwitch(state.result) ? [...state.result.opened, ...state.result.closed_by_choice] : [];
const stepNumber = (id) => steps().indexOf(id) + 1 || null;
/* When the advice is to stay, the map and lists must show the current plan, not one we do not recommend. */
function keepCurrentPlan() {
  if (!state.result || shouldSwitch(state.result)) return;
  for (const s of state.sites) s.status = { opened: "not_used", closed_by_choice: "open" }[s.status] || s.status;
}
const BLOCK_HOURS = { "9-12": [9, 12], "12-4": [12, 16], "4-7": [16, 19], "7-9": [19, 21] }; // as in src/blocks.py
const site = (id) => state.sites.find((s) => s.id === id);
const approvedFacts = (id, ...kinds) => state.cards.filter((c) => c.status === "approved" && c.site_id === id && kinds.includes(c.change_type));
const many = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
/* The blocks this site can still run in, joined up: "4 PM to 9 PM". */
function hours(s) {
  const runs = [];
  for (const b of s.blocks.filter((b) => b.open && !b.past)) {
    const [from, to] = BLOCK_HOURS[b.name], last = runs[runs.length - 1];
    if (last && last[1] === from) last[1] = to; else runs.push([from, to]);
  }
  return runs.map(([a, b]) => `${clock(`${a}:00`)} to ${clock(`${b}:00`)}`).join(" and ");
}
/* "Keep closed" only if an approved update has the site closed right now, so it is not open to be closed. */
const closedNow = (s) => !s.blocks.find((b) => !b.past).open && approvedFacts(s.id, "closed").some((c) => !c.start_time || c.start_time <= state.time);
function stepRow(id, n) {
  const s = site(id), opening = state.result.opened.includes(id), stay = !opening && closedNow(s);
  const verb = opening ? "Open" : stay ? "Keep closed" : "Close";
  const rooms = s.blocks.filter((b) => b.open && !b.past).map((b) => b.room), [low, high] = [Math.min(...rooms), Math.max(...rooms)];
  const when = `${opening ? "Open" : stay ? "Do not reopen" : "Closed"} ${hours(s)}`;
  const why = opening ? `Adds ${low === high ? "" : `${low} to `}${many(high, "place")} per time block (simulated)` : `Frees ${s.staff} staff (simulated)`;
  return el("li", { class: opening ? "opening" : "closing" }, el("span", { class: "num", "aria-hidden": "true" }, String(n)),
    el("div", { class: "what" }, el("h5", {}, el("span", {}, verb), " ", s.name), el("p", {}, s.address)),
    el("div", { class: "when" }, el("p", {}, el("strong", {}, when)), el("p", {}, why)),
    el("button", { type: "button", "aria-label": `Show ${s.name} on the map`, onclick: () => showOnMap(id) }, "Show on map"));
}
function showOnMap(id) {
  const m = markers[id];
  if (!m) { openSiteList(); return; } // the map did not load
  map.setView(m.getLatLng(), Math.max(map.getZoom(), 13), { animate: false });
  jump($("map-area"), m.getElement()); m.openPopup();
}
function openSiteList() { $("site-list").open = true; jump($("site-list"), $("site-list").querySelector("summary")); }
function forcedLine(id) {
  const cards = approvedFacts(id, "closed"), later = cards.find((c) => c.start_time > state.time), now = cards.find((c) => !(c.start_time > state.time));
  const [lead, when] = now ? ["Already closed", now.end_time ? `until ${clock(now.end_time)}` : "for the rest of the day"]
    : later ? ["Already closing", `from ${clock(later.start_time)}`] : ["Already unavailable", "because of an approved update"];
  return el("p", { class: "forced" }, symbol("forced_closed"), el("span", {}, `${lead}: `, el("strong", {}, siteName(id)), `, ${when}. No action needed.`));
}

/* One sentence for the header, matched to what the result really shows. */
function reason(r) {
  const than = r.against.keep_old;
  if (!shouldSwitch(r)) return r.status === "optimal" ? "No allowed change would do better right now." : "No better plan was found.";
  if (than.total_unserved === "better") return "It serves more people than keeping the current plan.";
  if (than.weighted_unserved === "better") return than.top_quarter_coverage === "worse" ? "It leaves less need unserved when vulnerable areas count more." : "It better serves the most vulnerable areas.";
  return "It holds up better across the simulated what-if scenarios.";
}
/* Differences between the rounded numbers on the bars, so the sentence and the bars always agree. */
function whySentence(r) {
  const [before, keep, ours] = [r.before, r.strategies.keep_old, r.strategies.oasis].map((s) => Math.round(1000 * s.weighted_unserved));
  const points = (n) => `${(Math.abs(n) / 10).toFixed(1)} points`, added = keep - before, won = keep - ours;
  const first = added > 0 ? `The updates added ${points(added)} of unserved need.` : added < 0 ? `The updates cut unserved need by ${points(added)}.` : "The updates changed unserved need by less than 0.1 points.";
  if (!shouldSwitch(r)) return `${first} Keeping the current plan leaves it at ${percent(r.strategies.keep_old.weighted_unserved)}.`;
  if (won > 0) return `${first} ${added <= 0 ? `This plan cuts it by ${added < 0 ? "another " : ""}${points(won)}.` : won > added ? `This plan more than makes up for that, cutting ${points(won)}.` : `This plan wins back ${points(won).replace(" points", "")}.`}`;
  if (r.against.keep_old.weighted_unserved === "better") return `${first} This plan cuts it by less than 0.1 points.`;
  return `${first} This plan ${won < 0 ? `adds ${points(won)} in expected conditions` : "changes it by less than 0.1 points in expected conditions"}, but does better across the simulated what-if scenarios.`;
}
const MEASURES = [["planning_objective", "Planning score", "lower is better"], ["weighted_unserved", "Need unserved, vulnerable areas count more", "lower is better"],
  ["total_unserved", "Need unserved, everyone equal", "lower is better"], ["top_quarter_coverage", "Most vulnerable quarter served", "higher is better"]];
const show = (key, n) => key === "planning_objective" ? n.toFixed(4) : percent(n);

function verdict(r) {
  const compare = (rival) => {
    const n = (what) => MEASURES.filter(([m]) => r.against[rival][m] === what).length;
    const [better, tie, worse] = [n("better"), n("tie"), n("worse")];
    if (tie === 4) return "ties";
    if (better === 4) return "beats";
    if (worse === 4) return "does worse than";
    return { mixed: [better && `is better on ${better}`, tie && `ties on ${tie}`, worse && `is worse on ${worse}`].filter(Boolean).join(", ") };
  };
  const phrase = (rival, name) => {
    const c = compare(rival);
    return typeof c === "string" ? `${c} ${name} on all four measures` : `compared with ${name}, it ${c.mixed} of the four measures`;
  };
  return `Oasis: ${phrase("keep_old", "keeping the current plan")}. It ${phrase("greedy", "greedy repair")}${r.same_plan_as_greedy ? ", because both chose the same sites" : ""}.`.replace(/^Oasis: (ties|beats|does)/, "Oasis $1").replace("It compared", "Compared").replace("Oasis: compared", "Compared");
}
/* A word a planner may not know, explained where it is used. */
const term = (word, meaning) => el("p", { class: "term" }, el("strong", {}, `${word}: `), meaning);

function renderResult() {
  const r = state.result;
  $("results").hidden = !planShown(); $("replan-area").classList.toggle("decided", planShown());
  if (!r) return;
  const { keep_old: keep, greedy, oasis } = r.strategies, change = shouldSwitch(r), todo = steps();
  const names = { keep_old: "Keep current plan", greedy: "Greedy repair", oasis: "Oasis" }, to = percent(oasis.weighted_unserved);
  const against = r.against.greedy, worse = MEASURES.filter(([m]) => against[m] === "worse").length;
  const versus = { tie: `Oasis tied greedy repair at ${to}${r.same_plan_as_greedy ? ". Both chose the same sites" : ""}.`,
    better: `Oasis beat greedy repair, ${to} to ${percent(greedy.weighted_unserved)}.`,
    worse: `Oasis lost to greedy repair, ${to} to ${percent(greedy.weighted_unserved)}.` }[against.weighted_unserved]
    + (worse && against.weighted_unserved !== "worse" ? ` It did worse on ${worse} of the four measures below.` : "");
  const cell = (name, key) => {
    const what = name !== "oasis" ? { better: "Oasis is better", worse: "Oasis is worse", tie: "Tie with Oasis" }[r.against[name][key]] : null;
    return el("td", {}, show(key, r.strategies[name][key]), what ? el("small", {}, what) : null);
  };
  const bar = (kind, label, m) => el("li", { class: kind }, el("span", { class: "name" }, label),
    el("span", { class: "track", "aria-hidden": "true" }, el("i", { style: `width:${100 * m.weighted_unserved}%` })), el("span", { class: "value" }, percent(m.weighted_unserved)));
  $("decision").className = change ? "switch" : "stay";
  $("decision-icon").textContent = change ? "→" : "✓";
  $("results-title").textContent = change ? "Switch to the Oasis plan" : "Stay with the current plan";
  $("decision-why").textContent = reason(r);
  const forced = r.forced_closed.map(forcedLine);
  const instructions = change
    ? [el("h4", {}, `Do ${todo.length === 1 ? "this 1 thing" : `these ${todo.length} things`}`), el("ol", { class: "todo" }, ...todo.map((id, i) => stepRow(id, i + 1))), ...forced]
    : [el("h4", {}, "Keep these sites running"),
      el("p", { class: "keep-going" }, el("strong", {}, `${many(keep.sites_open, "site")} in the plan`), " ", el("button", { type: "button", onclick: openSiteList }, "See the list")),
      ...forced, el("p", {}, forced.length ? "No other changes needed." : "No changes needed.")];
  $("result-body").replaceChildren(
    ...instructions,
    el("h4", { class: "why-title" }, "Why this plan"), el("p", { class: "because" }, whySentence(r)),
    term("Unserved need", "The share of people seeking cooling who would not get a spot. Vulnerable areas count more."),
    el("figure", { class: "bars" },
      el("figcaption", {}, el("strong", {}, "Need unserved. Lower is better."), " Simulated, noon to 9 PM."),
      el("ul", {}, bar("before", "Before updates", r.before), bar("keep", "Current plan, after updates", keep), bar("oasis", "Oasis, after updates", oasis)),
      el("div", { class: "axis", "aria-hidden": "true" }, el("div", {}, ...[0, 25, 50, 75, 100].map((n) => el("span", { style: `left:${n}%` }, `${n}%`))))),
    el("div", { class: "tie" }, el("p", {}, versus),
      r.status === "optimal" ? el("p", {}, `${against.weighted_unserved === "worse" ? "That compares expected conditions only. Counting" : "Counting"} the average and the worst scenario equally, Oasis is the best plan found under these assumptions.`) : null,
      term("Greedy repair", "A simpler method that makes the best single change, one at a time.")),
    el("details", { class: "compare" }, el("summary", {}, "Compare all three options"),
      el("p", {}, verdict(r)),
      el("div", { class: "scroll", tabindex: "0", role: "region", "aria-label": "Comparison table" }, el("table", {}, el("caption", {}, "Three ways to respond to the same updates, noon to 9 PM (simulated)"),
        el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "Option"), ...MEASURES.map(([, label, hint]) => el("th", { scope: "col" }, label, el("small", {}, hint))), el("th", { scope: "col" }, "Sites changed"), el("th", { scope: "col" }, "Sites open"))),
        el("tbody", {}, ...Object.keys(names).map((n) => el("tr", { class: n }, el("th", { scope: "row" }, names[n]), ...MEASURES.map(([m]) => cell(n, m)), el("td", {}, String(r.strategies[n].sites_changed)), el("td", {}, String(r.strategies[n].sites_open))))))),
      el("ul", { class: "notes" },
        el("li", {}, `The Oasis plan is ${r.status === "optimal" ? "proven to be the best possible under these assumptions" : "valid, but not proven to be the best possible"}.`),
        el("li", {}, `It used ${r.changes_used} of ${r.change_limit} allowed site changes and took ${r.seconds.toFixed(1)} seconds. Closures from updates do not count.`),
        el("li", {}, "The planning score also covers site failures and a demand spike. The other scores use expected conditions."),
        el("li", {}, "About 32% of residents live in census tracts whose center is over a mile from any possible site."))));
}

function renderAssumptions() {
  const LABEL = { modeled_day: "Day modeled", vulnerability_weight: "Vulnerability weight", missing_score_weight: "Weight when a score is missing", distance_limit_miles: "Distance limit (miles)", alpha: "Balance of average and worst case (alpha)", change_limit: "Most site changes per re-plan", capacity_per_block: "Places per time block", staff_needed: "Staff needed per site", demand_rate: "Residents seeking cooling per block", demand_rate_sensitivity: "Other demand rates tested", max_open_sites: "Most sites open at once", total_staff: "Total staff" };
  const share = (n) => (100 * n).toFixed(1) + "%";
  const text = (key, v) => key === "demand_rate" ? share(v) : key === "demand_rate_sensitivity" ? v.map(share).join(" and ") : typeof v === "object" ? Object.entries(v).map(([k, n]) => `${k.replaceAll("_", " ").replace("pha", "PHA")} ${n}`).join(", ") : String(v);
  $("assumptions").replaceChildren(...Object.entries(setup.assumptions).filter(([k]) => k !== "note").flatMap(([k, a]) =>
    [el("dt", {}, `${LABEL[k] || k}: ${text(k, a.value)}`), el("dd", { class: "why" }, a.reason)]));
}

function render() {
  keepCurrentPlan();
  renderSites(); renderCards(); renderResult();
  $("history").replaceChildren(...(state.history.length ? state.history.map((e) => el("li", {}, plain(e.text))) : [el("p", {}, "Nothing has happened yet.")]));
  $("replan").dataset.off = state.can_replan ? "no" : "yes";
  const waiting = state.cards.filter((c) => c.status === "pending").length, started = state.cards.length > 0 || state.skipped.length > 0;
  $("review").classList.toggle("quiet", !started); $("replan-area").classList.toggle("quiet", !started); $("plan-buttons").hidden = !started; $("replan").hidden = !state.can_replan && !waiting;
  const step = waiting ? 1 : state.cards.length ? 2 : 0;
  const done = [started, state.cards.length > 0 && !waiting, planShown()];
  $("steps").querySelectorAll("a").forEach((a, i) => {
    i === step ? a.setAttribute("aria-current", "step") : a.removeAttribute("aria-current");
    a.classList.toggle("done", done[i] && i !== step);
    if (done[i] && i !== step) a.setAttribute("aria-description", "Done"); else a.removeAttribute("aria-description");
  });
  $("review-note").hidden = !waiting;
  $("review-note").textContent = `${waiting} of ${state.cards.length} still need${waiting === 1 ? "s" : ""} your decision. The plan changes only after you approve.`;
  $("replan-help").textContent = state.can_replan ? `Your approved updates are ready.${waiting ? ` ${waiting} more still need${waiting > 1 ? "" : "s"} your decision and will not be used.` : ""}`
    : state.result ? "The plan is up to date." : waiting || !started ? "Approve a change first." : "No approved changes, so the plan stays the same.";
  lock();
}

/* ---------- actions ---------- */
function countLetters() { $("count").textContent = $("message").value.length; }
const sameText = (a, b) => [a, b].map((t) => t.trim().replace(/\s+/g, " ").toLowerCase()).reduce((x, y) => x === y);
async function read(text, stay = false) { // stay: keep the message in view instead of moving to its updates
  if (!text.trim()) { showError("Please type or paste a message first."); $("message").focus(); return; }
  const known = state.cards.filter((c) => sameText(c.message, text)), next = known.find((c) => c.status === "pending");
  if (!busy && (next || known.some((c) => c.status === "approved"))) { // reading it again would only repeat its updates
    showError(""); say(`You already read this message. Its updates are ${stay ? "in step 2" : "here"}.`);
    if (!stay) jump($("review"), next ? $(`card-${next.id}`) : $("review-title")); return;
  }
  const before = state.cards.length;
  if (await act("Reading the message…", "/api/updates", { message: text }, () => {
    const found = state.cards.length - before;
    const again = new Set(state.repeats).size, listed = `${again} ${again > 1 ? "updates are" : "update is"} already on your list.`;
    return `${found ? `Found ${found} ${again ? "new" : "proposed"} update${found > 1 ? "s" : ""}.${again ? ` ${listed}` : ""}` : again ? `Nothing new. ${listed}` : "No site changes found in that message."}${state.skipped.length ? " Part of the message did not become an update. Check it below." : ""}`;
  })) {
    const card = state.cards[before] || state.cards.find((c) => state.repeats.includes(c.id) && c.status === "pending");
    if (!stay) jump($("review"), card ? $(`card-${card.id}`) : $("review-title"));
  }
}
$("message").addEventListener("input", countLetters);
$("message-form").addEventListener("submit", (e) => { e.preventDefault(); read($("message").value); });
$("sample").addEventListener("click", () => { $("message").value = setup.sample; countLetters(); jump($("paste"), $("paste-title")); read(setup.sample, true); });
$("own").addEventListener("click", () => jump($("paste"), $("message")));
$("replan").addEventListener("click", async () => {
  if (await act("Comparing three plans. This can take a few seconds…", "/api/replan", {}, () => `${$("results-title").textContent}. ${reason(state.result)}`)) jump($("replan-area"), $("results-title"));
});
$("reset").addEventListener("click", () => { $("reset-dialog").returnValue = ""; $("reset-dialog").showModal(); });
$("reset-dialog").addEventListener("close", async () => {
  if ($("reset-dialog").returnValue !== "reset") return;
  if (await act("Resetting…", "/api/reset", {}, "Back to the original plan.")) { $("message").value = ""; countLetters(); jump($("paste"), $("message")); }
});
$("error-close").addEventListener("click", () => showError(""));
$("far-toggle").addEventListener("change", (e) => { if (farLayer) e.target.checked ? farLayer.addTo(map) : farLayer.remove(); });

(async function start() {
  history.scrollRestoration = "manual"; // a refresh starts at the top
  say("Loading the plan and map…", true);
  try {
    let tracts;
    state = await call("/api/reset"); // opening or refreshing the page always starts from the original plan
    $("message").value = ""; countLetters(); // some browsers refill the box after a refresh
    [setup, tracts] = await Promise.all([call("/api/setup", null, "GET"), call("/api/map", null, "GET")]);
    if (window.L) drawMap(tracts); else showError("The map could not load. The site list below has the same information.");
    const people = (list) => list.reduce((sum, f) => sum + f.properties.population, 0), all = tracts.features;
    $("stat-sites").textContent = state.sites.length; $("stat-tracts").textContent = all.length;
    $("stat-far").textContent = `${Math.round(100 * people(all.filter((f) => f.properties.no_site_near)) / people(all))}%`;
    renderAssumptions(); render(); say("");
  } catch (error) { say(""); showError(error.message); if (!$("stat-far").textContent) document.querySelector(".stats").hidden = true; } // no empty number boxes
})();
