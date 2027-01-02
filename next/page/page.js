"use strict";

const filters = ["machine", "processor", "task"];

// Without `orders` in the file a table is numbers and their conditions. Then these fields, which only a comparison needs, are not read even where they stand.
const ordering = {
  view: ["compared", "changes", "unsettled", "unordered", "widths"],
  row: ["gap", "refused", "open", "undecided"],
  cell: ["best", "best_in", "beside_in"]
};

// The one column that a reader can have coloured, and how far behind the best number of a line a number may be, in percent.
const colour = { measure: "decode_tps", within: 5 };
const entities = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "\r": "&#13;" };

function esc(value) {
  const text = String(value ?? "");
  return /[&<>"'\r]/.test(text) ? text.replace(/[&<>"'\r]/g, ch => entities[ch]) : text;
}

function web(url) {
  if (!/^https:\/\/\S+$/i.test(url)) return false;
  try { return Boolean(new URL(url).hostname); } catch { return false; }
}

function link(url, label) {
  const text = esc(label);
  return web(url) ? `<a href="${esc(url)}">${text}</a>` : text;
}

function hint(item) {
  return item.about ? ` title="${esc(item.about)}"` : "";
}

function label(item) {
  return item.unit && !item.measures ? `${item.label} (${item.unit})` : item.label;
}

function fold(name) {
  return name.toLowerCase().replace(/[\s._\p{Dash_Punctuation}]+/gu, "");
}

function numberFormat(digits) {
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits, maximumFractionDigits: digits
  });
}

const formats = [0, 1, 2].map(numberFormat);

function formatValue(value, measure) {
  const size = Math.abs(value);
  let digits = measure.digits;
  if (digits == null) throw new Error(`Missing digits for ${measure.id}`);
  if (Array.isArray(digits)) digits = digits.find(([start]) => size >= start)[1];
  // No grouping or fractional rounding is needed in these common cases.
  if (digits === 0 && value >= 0 && value < 999.5) return String(Math.round(value));
  if (size < 1000 && Number.isInteger(value)) return value.toFixed(digits);
  if (!formats[digits]) formats[digits] = numberFormat(digits);
  return formats[digits].format(value);
}

function day(date, ctx) {
  if (!date) return "";
  if (ctx.dates.has(date)) return ctx.dates.get(date);
  const [year, month, d] = date.slice(0, 10).split("-");
  // Within ten months of the page's own day a month and a day say which year is meant.
  const apart = Date.parse(ctx.view.made.at.slice(0, 10)) - Date.parse(date.slice(0, 10));
  const result = ctx.words.months[Number(month) - 1] + " " + Number(d) +
    (Math.abs(apart) < 300 * 864e5 ? "" : ", " + esc(year));
  ctx.dates.set(date, result);
  return result;
}

// The date that stands beside a number: that on which the first launch of its set began, else its day.
const dated = record => record.began ?? record.day;

function availableMeasures(view, ids) {
  const found = new Set();
  for (const id of ids) {
    for (const key of Object.keys(view.numbers[id].values)) found.add(key);
    if (found.size === view.measures.length) break;
  }
  return view.measures.filter(m => found.has(m.id));
}

// A menu, a table or a single row can include both clocks.
function clockMeasures(measures, rows) {
  if (!rows.some(row => row.first_text || row.mixed_clocks)) return measures;
  const clock = rows.every(row => row.first_text) ? "first_text" : "mixed_clocks";
  return measures.map(m => m[clock] ? { ...m, ...m[clock] } : m);
}

function clockName(view, record) {
  const first = view.measures.find(m => m.first_text?.label);
  return record.first_text ? first?.first_text.label : first?.label;
}

// A left-out row knows since when, whose numbers it has in any view, and which runtimes it belongs to: those, or all.
function rowsInView(view, withheld) {
  const entries = new Map(withheld.map(entry => [entry.row, entry]));
  return view.rows.map(row => {
    if (!entries.has(row.id)) return row.withheld === undefined ? row : { ...row, withheld: undefined };
    const own = Object.keys(row.cells).filter(id => numbersOf(row.cells[id]).length);
    return { ...row, withheld: { since: entries.get(row.id).since, own, runtimes: own.length ? own : view.runtimes.map(rt => rt.id) } };
  });
}

// Keep a task of the earlier machine selectable even before the first measurement here.
function selectedRows(view, state, choose, rows) {
  let missing = [];
  for (const key of filters) {
    const ids = new Set(rows.map(row => row[key]));
    for (const entry of missing) ids.add(entry[key]);
    const items = view[key + "s"].filter(item => ids.has(item.id));
    if (items.length > 1 && key !== "task") items.unshift({ id: "*" });
    choose(key, items);
    if (state[key] === "*") continue;
    rows = rows.filter(row => row[key] === state[key]);
    if (key === "machine") missing = view.not_yet ?? [];
    missing = missing.filter(entry => entry[key] === state[key]);
  }
  if (rows.length || !missing.length) return { rows, offeredRows: rows };
  // Only the controls borrow these choices. No earlier number belongs in the newer table.
  const offeredRows = view.rows.filter(row => missing.some(entry =>
    row.machine === entry.at && row.processor === entry.processor && row.task === entry.task));
  return { rows, offeredRows };
}

function prepare(view, request = {}) {
  const choices = {};
  const defaults = {};
  const state = {};
  const pick = (key, items) => items.find(item => item.id === request[key]) ?? items[0];
  function choose(key, items, selected = pick(key, items)) {
    choices[key] = items;
    defaults[key] = items[0]?.id ?? "";
    state[key] = selected?.id ?? "";
    return selected;
  }

  const mode = pick("view", view.views);
  const withheld = view.withheld?.filter(entry => entry.view === mode.id) ?? [];
  const allRows = rowsInView(view, withheld);
  const differs = (Array.isArray(view.differs) ? view.differs : []).filter(entry => !withheld.some(({ row }) => row === entry.row));          // of a left-out line only the line speaks
  const { rows, offeredRows } = selectedRows(view, state, choose, allRows);
  const byRow = new Map(rows.map(row => [row.id, row]));
  const available = new Set();
  const ids = [];
  for (const row of offeredRows) {
    for (const [rt, cell] of Object.entries(row.cells)) {
      if (numbersOf(cell).length) available.add(rt);
      for (const id of numbersOf(cell)) ids.push(id);
    }
  }
  const offered = !ids.length && offeredRows.some(row => row.withheld) ? view.measures : availableMeasures(view, ids);
  const byId = new Map(offered.map(m => [m.id, m]));
  const together = (view.together ?? []).filter(group => group.measures.some(id => byId.has(id)));
  const choice = choose("measure", [...together, ...offered]);
  choices.measure = clockMeasures(choices.measure, offeredRows);
  const measures = together.includes(choice)
    ? choice.measures.map(id => byId.get(id)).filter(Boolean) : choice ? [choice] : [];
  choose("view", view.views, mode);
  if (typeof request.compare === "string" && !view.compares?.some(item => item.id === request.compare)) {
    const pair = view.compares?.find(item => item.id.replaceAll("~", ",") === request.compare);
    if (pair) request = { ...request, compare: pair.id };
  }
  const compare = choose("compare", view.compares?.length >= 2 ? view.compares.filter(item =>
    !item.runtimes || item.runtimes.every(id => available.has(id))) : []);
  const pair = compare?.runtimes?.length ? compare.runtimes : null;
  const runtimes = view.runtimes.filter(rt => !pair || pair.includes(rt.id));

  Object.assign(defaults, { find: "", sort: "", open: [], others: false, colour: false, changes: false, left: false });
  state.find = typeof request.find === "string" ? request.find : "";
  const query = fold(state.find);
  const matches = query && new Set(view.models.filter(m => fold(m.label).includes(query)).map(m => m.id));
  const open = Array.isArray(request.open) ? request.open : String(request.open ?? "").split(",");
  const expanded = new Set(open.filter(id => byRow.has(id) && !byRow.get(id).withheld));
  const others = [true, 1, "1"].includes(request.others);
  const conditions = indexById(view.conditions);
  const scope = { mode, measures, pair, runtimes, conditions, matches, expanded, others };
  const tables = groupRows(rows, scope);
  const sorts = request.sort === "*" ? measures.filter(m => tables.some(part => part.rows.some(row => gapOf(row, state, m.id))))
    : runtimes.some(rt => rt.id === request.sort && available.has(rt.id)) ? measures : [];
  state.sort = sorts.length ? request.sort : "";
  state.by = state.sort ? (sorts.find(m => m.id === request.by) ?? sorts[0]).id : "";
  state.open = [...expanded];
  state.others = others;
  state.colour = !view.orders && [true, 1, "1"].includes(request.colour);
  state.changes = request.changes === "all" ? "all" : [true, 1, "1"].includes(request.changes);
  state.left = [true, 1, "1"].includes(request.left);

  return { view, state, defaults, choices, byRow, allRows, withheld, differs, ...scope,
    tables: tables.filter(t => t.rows.length || t.folded),
    grouped: state.machine === "*" || state.processor === "*" };
}

function indexById(items) {
  return new Map(items.map((item, index) => [item.id, { ...item, index }]));
}

function fitsChoice(row, mode, measures, pair) {
  if (row.withheld) return !pair || pair.some(id => row.withheld.runtimes.includes(id));
  return measures.some(m => {
    const has = id => shown(lookup(row.cells, id), mode.id, m.id) != null;
    return pair ? pair.every(has) : Object.keys(row.cells).some(has);
  });
}

function groupRows(rows, { mode, measures, pair, conditions, matches, expanded, others }) {
  // The search changes the lines and counts, but not the runtime columns.
  const parts = new Map();
  // A left-out line decides nothing about the others: no column, no fold, no line beside which another one stands.
  const own = row => !row.withheld && conditions.get(row.condition).listed !== false && fitsChoice(row, mode, measures, pair);
  const has = (row, m) => id => shown(lookup(row.cells, id), mode.id, m.id) != null;
  const sides = row => Object.keys(row.cells).filter(id => (!pair || pair.includes(id)) && measures.some(m => has(row, m)(id)));
  const place = (row, ...rest) => JSON.stringify([row.machine, row.processor, row.task, row.model, ...rest]);
  const numbers = row => sides(row).flatMap(id => measures.filter(m => has(row, m)(id)).map(m => place(row, id, m.id)));
  const together = row => measures.some(m => sides(row).filter(has(row, m)).length > 1);          // two runtimes side by side
  const standing = new Set(rows.filter(own).map(row => place(row, row.condition)));
  const usual = new Set(rows.filter(row => own(row) && conditions.get(row.condition).under == null).flatMap(numbers));
  // A first reply stands below the usual lines of its model: never the only number of a runtime, and two runtimes side by side only where the line that it belongs under stands.
  const below = (row, { under }) => under != null && numbers(row).every(number => usual.has(number)) &&
    (sides(row).length < 2 || standing.has(place(row, under)));
  for (const row of rows) {
    const key = row.machine + " " + row.processor;
    if (!parts.has(key)) parts.set(key, { key, row, rows: [], seen: new Map(), missed: new Map(), all: new Set(), drawn: new Set(),
      told: new Set(), compared: new Set(), placed: new Set(), beside: new Set(), out: new Set(), left: false, folded: 0 });
    const part = parts.get(key);
    if (row.withheld) {
      if (!fitsChoice(row, mode, measures, pair)) continue;
      // It stands where it would, never folded: its model with those of several runtimes when it had several itself.
      const chosen = ids => ids.filter(id => !pair || pair.includes(id));
      if (chosen(row.withheld.runtimes).length > 1) part.placed.add(row.model);
      for (const id of chosen(row.withheld.own)) part.out.add(id);
      part.left = true;
      if (!matches || matches.has(row.model)) part.rows.push(row);
      continue;
    }
    const present = [];
    for (const [id, cell] of Object.entries(row.cells)) {
      if (pair && !pair.includes(id)) continue;
      // Why it has no number of the choice: with other numbers on some lines, these lines say it, not those where it was never measured.
      if (numbersOf(cell).length) present.push(id);
      for (const why of numbersOf(cell).length ? [part.seen, part.missed] : [part.seen]) {
        why.set(id, measures.reduce((all, m) => all.add(given(cell, mode.id, m.id)), why.get(id) ?? new Set()));
      }
      if (measures.some(m => has(row, m)(id))) part.all.add(id);
    }
    if (pair && !present.length) continue;
    if (own(row) && together(row)) part.compared.add(row.model);
    const folded = !own(row) || below(row, conditions.get(row.condition));
    const visible = !folded || others || expanded.has(row.id);
    if (visible) for (const rt of present) {
      part.drawn.add(rt);
      if (measures.some(m => has(row, m)(rt))) part.told.add(rt);
    }
    if (matches && !matches.has(row.model)) continue;
    if (folded && !expanded.has(row.id)) part.folded++;
    if (visible) part.rows.push(row);
    if (visible && together(row)) part.beside.add(row.model);
  }
  for (const part of parts.values()) {
    for (const model of part.compared) part.placed.add(model);
    part.lent = !part.drawn.size;
    if (part.lent) part.drawn = part.out;          // nothing else stands there: the columns are those of the left-out lines
  }
  return [...parts.values()];
}

function without(item, keys) {
  return Object.fromEntries(Object.entries(item).filter(([key]) => !keys.includes(key)));
}

const simpler = new WeakMap();

function numbersAlone(view) {
  if (view.orders) return view;
  if (!simpler.has(view)) {
    const rows = view.rows.map(row => ({ ...without(row, ordering.row),
      cells: Object.fromEntries(Object.entries(row.cells).map(([id, cell]) => [id, without(cell, ordering.cell)])) }));
    const simple = { ...without(view, ordering.view), rows };
    simpler.set(view, simple).set(simple, simple);
  }
  return simpler.get(view);
}

let opened;

// The choices of the page without an address.
function opening(view) {
  if (opened?.view !== view) opened = { view, state: prepare(view).state };
  return opened.state;
}

// A choice stands in the address when it differs from the opening page, or when
// a reader who has only the choices before it would be offered another one first.
function fragment({ view, state, defaults, measures }) {
  const params = new URLSearchParams();
  const first = opening(view);
  for (const [key, value] of Object.entries(state)) {
    if (key === "by") {
      if (value && value !== measures[0].id) params.set(key, value);
    } else if (String(value) !== String(defaults[key]) || String(value) !== String(first[key])) {
      params.set(key, value === true ? "1" : String(value));
    }
  }
  const text = params.toString();
  return text ? "#" + text : "";
}

function address(view, state) {
  return fragment(prepare(numbersAlone(view), state));
}

function parseHash(text) {
  return text.startsWith("#") ? Object.fromEntries(new URLSearchParams(text.slice(1))) : {};
}

function readAddress(view, text) {
  return prepare(numbersAlone(view), parseHash(text)).state;
}

function controls({ view, choices, state, words }) {
  const keys = [...filters, "measure", "view"];
  if (view.compares?.length >= 2) keys.push("compare");
  const selects = keys.map(key => {
    const options = choices[key].map(item => {
      const selected = state[key] === item.id ? " selected" : "";
      const name = key === "measure" ? label(item) : item.label ?? words.all;
      return `<option data-set="${key}:${esc(item.id)}" value="${esc(item.id)}"${selected}${hint(item)}>${esc(name)}</option>`;
    });
    const current = choices[key].find(item => item.id === state[key]);
    const tip = current && [current.label ?? words.all, current.about].filter(Boolean).join(" · ");
    const title = key === "compare" && !view.orders ? words.runtimeChoice : words[key];
    return `<label>${title}<select name="${key}" title="${esc(tip)}">${options.join("")}</select></label>`;
  });
  return `<div class="controls">${selects.join("")}
    <label>${words.find}<input type="search" name="find" size="14" value="${esc(state.find)}"></label>
  </div>`;
}

// An id can also be the name of an inherited property.
// A cell without a number may have no list.
function numbersOf(cell) {
  return cell.all ?? [];
}

function lookup(map, id) {
  return map && Object.hasOwn(map, id) ? map[id] : undefined;
}

function shown(cell, mode, measure) {
  return lookup(lookup(cell?.show, mode), measure);
}

// How far the first runtime of the chosen comparison stands ahead or behind in a line.
function gapOf(row, state, measure) {
  return lookup(lookup(lookup(row.gap, state.compare), state.view), measure);
}

function given(cell, mode, measure) {
  for (const key of [mode, "*"]) {
    const reason = lookup(cell?.why, key);
    if (typeof reason === "string") return reason;
    if (lookup(reason, measure)) return reason[measure];
  }
}

function why(cell, mode, measure, words) {
  return given(cell, mode, measure) ?? words.missing;
}

function cut(text, most) {
  if (text.length <= most) return text;
  const letters = Array.from(text);
  return letters.length > most ? letters.slice(0, most - 1).join("") + "…" : text;
}

// The short name of a release from its list, else the release itself, cut.
function brief(record, most = 26) {
  return record.label ?? cut(record.release.replace(/[0-9a-f]{20,}/gi, digits => digits.slice(0, 9)), most);
}

// a ... z, aa ...
function letter(n) {
  return (n > 25 ? letter(Math.floor(n / 26) - 1) : "") + String.fromCharCode(97 + n % 26);
}

// The runtime that a text is about: the one with whose label and a colon it begins.
function subject(text, view) {
  return view.runtimes.find(rt => text.startsWith(rt.label + ": "));
}

// The runtime that a part of a text speaks of, wherever it is named: the first whose label stands in it as a word.
function named(part, view) {
  const apart = character => !character || !/[\p{L}\p{N}_-]/u.test(character);
  let first, at = part.length;
  for (const rt of view.runtimes) {
    for (let i = part.indexOf(rt.label); i >= 0 && i < at; i = part.indexOf(rt.label, i + 1)) {
      if (apart(part[i - 1]) && apart(part[i + rt.label.length])) [first, at] = [rt, i];
    }
  }
  return first;
}

// Quote the labels supplied with the note.
const quoted = labels => labels?.length ? ": " + labels.map(label => `"${label}"`).join(" / ") : "";

// Return notes for the selected view. The whole field includes any quoted labels.
// Combine the notes common to all comparisons with
// those of the chosen one. The parts of a text stand between "; ", and one about another runtime reaches up to the
// next that names one. Where two runtimes are compared, the parts about a third are left out here, for every place
// that prints a word; a word that has lost the only runtime that it named says nothing any more.
function besides(cell, { view, mode, pair, state }) {
  const entries = [];
  const own = pair ? lookup(lookup(cell?.beside_in, state.compare), mode.id) ?? [] : [];
  for (const entry of [...lookup(cell?.beside, mode.id) ?? [], ...own]) {
    const { text, ...rest } = entry.text ? entry : { text: entry };
    let keep = true;
    const told = [];
    const left = !pair ? text : text.split("; ").filter(part => {
      const about = named(part, view);
      if (about) told.push(keep = pair.includes(about.id));
      return keep;
    }).join("; ");
    if (left && (!told.length || told.includes(true))) entries.push({ ...rest, text: left, whole: left + quoted(rest.labels) });
  }
  return entries;
}

// Put a superscript letter on the value a note describes, even if another cell supplies the note.
// A note with letter set to true gets a letter for every applicable measure, even when it allows comparisons.
// Give blocking notes letters too. Summarize common notes below the table and use one star for the remaining notes shown in the expanded row.
function smallType(rows, runtimes, { mode, measures, view, pair, state }) {
  const at = new Map();          // by line and column: { words: each with the whole texts behind it, texts: of all of them, rest: the others }
  const spot = (row, m, rt) => {
    const key = row.id + " " + column(m, rt);
    if (!at.has(key)) at.set(key, { words: new Map(), texts: new Set(), sent: new Set(), rest: new Set(), grounded: new Set(), labels: [], column: column(m, rt) });
    return at.get(key);
  };
  const values = new Map();          // of a word that names another number: these numbers, each with its line
  const labels = new Map();          // Collect each distinct label once per note.
  const often = new Map();          // by word: how many numbers of each column say it
  const sizes = new Map();          // how many numbers a column has
  const count = (map, key) => map.set(key, (map.get(key) ?? 0) + 1);
  // "another file faster: 11,738": one letter for all lines, and each line's number below the table.
  const split = word => { const [, kind, value] = /^(.*?): (\d.*)$/s.exec(word) ?? []; return { kind: kind ?? word, value }; };
  for (const row of rows) {
    for (const m of measures) {
      const here = runtimes.filter(rt => shown(lookup(row.cells, rt.id), mode.id, m.id) != null);
      for (const rt of here) {
        count(sizes, column(m, rt));
        for (const entry of besides(lookup(row.cells, rt.id), { view, mode, pair, state })) {
          if (entry.details || entry.measure && entry.measure !== m.id) continue;
          const about = subject(entry.text, view);
          const target = here.includes(about) ? about : rt;
          const { words, texts, sent, rest, grounded } = spot(row, m, target);
          let word = entry.short ?? entry.text;
          if (about === target) word = word.slice(about.label.length + 2);          // a short form begins with the name, as its text does
          if (entry.letter === true || entry.holds?.includes(m.id)) {
            const { kind, value } = split(word);
            words.set(kind, (words.get(kind) ?? new Set()).add(entry.text));
            texts.add(entry.whole);
            if (entry.ground) grounded.add(kind);
            if (entry.labels) spot(row, m, target).labels.push([kind, entry.labels]);
            if (value) values.set(kind, [...values.get(kind) ?? [], [row, value]]);
            continue;
          }
          if (target !== rt) sent.add(entry.whole);          // Keep the source note for the target cell’s tooltip.
          if (!rest.has(word)) {
            rest.add(word);
            if (!often.has(word)) often.set(word, new Map());
            count(often.get(word), column(m, target));
          }
        }
      }
    }
  }

  // What more than half of the table's numbers say, else more than half of a column's, or of every column of a runtime.
  // A handful of numbers is not many.
  const sum = (map, keys = [...map.keys()]) => keys.reduce((n, key) => n + (map.get(key) ?? 0), 0);
  const many = (n, of) => n >= 6 && 2 * n > of;
  const every = [...sizes.keys()];
  const common = [];
  const share = (word, by, columns, about) => common.push({ word, columns, about, count: sum(by, columns), of: sum(sizes, columns) });
  const marked = new Set([...at.values()].flatMap(place => [...place.words.keys()]));
  for (const word of [...often.keys()]) if (marked.has(split(word).kind)) often.delete(word);          // Keep notes with letter markers out of the summary of common notes.
  for (const [word, by] of often) if (many(sum(by), sum(sizes))) share(word, by, every, []);
  for (const [word, by] of often) {
    if (common.some(c => c.word === word)) continue;
    for (const rt of runtimes) {
      const has = measures.filter(m => sizes.has(column(m, rt)));
      const says = has.filter(m => many(by.get(column(m, rt)), sizes.get(column(m, rt))));
      if (says.length && says.length === has.length) share(word, by, has.map(m => column(m, rt)), [rt.label]);
      else for (const m of says) share(word, by, [column(m, rt)], [rt.label, m.label.toLowerCase()]);
    }
  }

  const letters = new Map();          // in the order in which a reader meets the words
  const whole = new Map();          // by word: every text that it stands for
  let stars = false;
  for (const row of rows) for (const m of measures) for (const rt of runtimes) {
    // Unchecked answers alone call for a star only while the colour is on.
    const reasons = !view.orders && m.id === colour.measure &&
      view.numbers[shown(lookup(row.cells, rt.id), mode.id, m.id)]?.uncoloured || [];
    const other = reasons.some(reason => reason !== "unchecked");
    const bare = other || state.colour && reasons.length > 0;
    const place = bare ? spot(row, m, rt) : at.get(row.id + " " + column(m, rt));
    if (!place) continue;
    const words = [...place.words.keys()];
    for (const word of words) {
      const resting = place.labels.filter(([kind]) => kind === word).flatMap(([, own]) => own);
      if (!resting.length && words.some(other => other !== word && other.includes(word))) {          // Another note for this value already contains the same text.
        place.words.delete(word);
        continue;
      }
      if (!letters.has(word)) letters.set(word, letter(letters.size));
      whole.set(word, new Set([...whole.get(word) ?? [], ...place.words.get(word)]));
      if (resting.length) labels.set(word, new Set([...labels.get(word) ?? [], ...resting]));
    }
    for (const word of place.rest) {
      const known = common.some(c => c.word === word && c.columns.includes(place.column));
      if (known || words.some(other => other.includes(word))) place.rest.delete(word);
    }
    // That another file was not timed says nothing of why this number has no colour.
    const left = [...place.words.keys()];
    place.star = place.rest.size > 0 || bare && !left.length || other && left.every(word => place.grounded.has(word));
    stars ||= place.star;
  }
  return { letters, values, labels, whole, common, stars, of: (row, m, rt) => at.get(row.id + " " + column(m, rt)) };
}

function column(measure, runtime) {
  return measure.id + " " + runtime.id;
}

// The most frequent one; of two that are as frequent the one met first.
function most(values) {
  const counts = new Map();
  for (const value of values) counts.set(value, (counts.get(value) ?? 0) + 1);
  return [...counts].sort((a, b) => b[1] - a[1])[0]?.[0];
}

// The dates of the numbers that a line shows.
function lineDays(row, runtimes, { view, mode, measures }) {
  return measures.flatMap(m => runtimes.map(rt => shown(lookup(row.cells, rt.id), mode.id, m.id))
    .filter(id => id != null).map(id => dated(view.numbers[id])));
}

function isBest(cell, measure, { mode, pair, state }) {
  return Boolean(lookup(pair ? lookup(cell?.best_in, state.compare) : cell?.best, mode.id)?.includes(measure.id));
}

const newestNumbers = ({ pick, one_day }) => pick === "newest" && !one_day;

// In a view of one day: what the newest numbers have where that day has none.
function otherDay(cell, measure, { view, mode }) {
  const newest = mode.one_day && shown(cell, mode.id, measure.id) == null && view.views.find(newestNumbers);
  return { label: newest?.label, record: newest && view.numbers[shown(cell, newest.id, measure.id)] };
}

function speed(record, measure) {
  const value = record.values[measure.id];
  return `${formatValue(value.v, measure)} ${measure.unit}${value.how === "estimate" ? " (estimate)" : ""}`;
}

// The sets of runs that a word beside the shown number names as faster.
function fasterSets(cell, { view, mode }, measure) {
  return (lookup(cell.beside, mode.id) ?? []).filter(entry => entry.number != null && entry.measure === measure.id).map(({ number }) => view.numbers[number]);
}

// The runtimes whose number is coloured in this line: with two numbers or more, the fastest one and those close behind it, from the numbers alone.
// Any reason in `uncoloured` rules out green. Where such a number is fastest, or the answers behind one that close are not checked yet, the line has no green.
// In a view of one day, a runtime without a speed for that day can take a green away with the one in the newest view. It never gives one.
// Elsewhere a faster set of runs that a word beside a number names takes the green of the other runtimes in the same way, never that of its own.
// by: the fastest such speed of a line that has lost a green to it. plain: by its speed alone a green would be left, but it has a reason to stay plain.
function coloured(row, ctx) {
  const measure = ctx.state.colour && ctx.measures.find(m => m.id === colour.measure);
  if (!measure) return { green: new Set() };
  const speeds = find => ctx.runtimes.map(({ id }) => ({ id, record: find(lookup(row.cells, id)) })).filter(({ record }) => record)
    .map(({ id, record }) => ({ id, record, value: record.values[measure.id].v, why: record.uncoloured ?? [], paused: Boolean(record.paused) }));
  const found = speeds(cell => ctx.view.numbers[shown(cell, ctx.mode.id, measure.id)]);
  const absent = speeds(cell => otherDay(cell, measure, ctx).record);
  // Where a pause between replies slows some runtimes, a speed with it and one without it have no fastest.
  if (new Set([...found, ...absent].map(({ paused }) => paused)).size > 1) return { green: new Set() };
  // A number exactly at the edge is inside, whatever its last binary digit.
  const close = (value, best) => 100 * (best - value) <= colour.within * best * (1 + 1e-12);
  const best = Math.max(...found.map(({ value }) => value));
  const near = found.filter(({ value }) => close(value, best));
  if (found.length < 2 || near.some(({ value, why }) => why.includes("unchecked") || why.length && value === best)) return { green: new Set() };
  const top = Math.max(best, ...absent.map(({ value }) => value));
  const barred = absent.some(({ value, why }) => why.length && value === top);
  const own = near.filter(({ why }) => !why.length), left = barred ? [] : own.filter(({ value }) => close(value, top));
  const quicker = ctx.mode.one_day ? [] : found.flatMap(({ id }) => fasterSets(lookup(row.cells, id), ctx, measure).map(record => ({ id, record, value: record.values[measure.id].v })));
  const takers = quicker.filter(other => left.some(({ id, value }) => id !== other.id && !close(value, other.value)));
  if (takers.length) {
    const kept = left.filter(({ id, value }) => takers.every(other => other.id === id || close(value, other.value)));
    return { green: new Set(kept.map(({ id }) => id)), by: takers.reduce((a, b) => b.value > a.value ? b : a), plain: false };
  }
  const firsts = absent.filter(({ value }) => value === top);
  const by = left.length < own.length && (firsts.find(({ why }) => why.length) ?? firsts[0]);
  return { green: new Set(left.map(({ id }) => id)), by, plain: barred && own.some(({ value }) => close(value, top)) };
}

function colourChoice({ state, measures, words, view }) {
  if (view.orders || !measures.some(m => m.id === colour.measure)) return "";
  return `<p class="colour"><button data-set="colour:1" aria-pressed="${state.colour}">${state.colour ? words.noColour : words.colour}</button>` +
    `${state.colour ? ` <span data-colour>${words.aboutColour}</span>` : ""}</p>`;
}

// What is said of a runtime or a condition that no list names.
function unusual({ view, words }) {
  return view.orders ? words.unlisted : words.unusual;
}

function inTable({ machine, processor, task }, model, runtime) {
  return JSON.stringify([machine, processor, task, model, runtime]);
}

// The newer machine has no number at all, whichever view named the pair.
function unmeasured(view) {
  return new Set((view.not_yet ?? []).flatMap(entry => Object.values(entry.views).flatMap(models =>
    Object.entries(models).flatMap(([model, runtimes]) => runtimes.map(rt => inTable(entry, model, rt))))));
}

// The links that the file wants once more behind the sentence at which a reader's search ends.
function onward(at, { view }) {
  const ways = (view.links ?? []).flatMap((way, i) => way.at?.includes(at)
    ? [`<a data-way="${i}" href="${esc(way.link)}">${esc(way.label)}</a>`] : []);
  return ways.length ? " " + ways.join(" · ") : "";
}

function place(row, rt, measure, ctx) {
  const { view, words, mode } = ctx;
  const cell = lookup(row.cells, rt.id);
  const id = shown(cell, mode.id, measure.id);
  const start = `<td data-row="${esc(row.id)}" data-runtime="${esc(rt.id)}" data-measure="${esc(measure.id)}"`;
  if (id == null) {
    const reason = why(cell, mode.id, measure.id, words);
    // A dash beside the numbers of others reads as "does not run it".
    if (reason === words.missing && ctx.yet.has(inTable(row, row.model, rt.id))) {
      return `${start} data-why data-yet title="${esc(words.notYet)}">${words.yet}</td>`;
    }
    const { label, record } = otherDay(cell, measure, ctx);
    const newest = record ? `. ${label}: ${speed(record, measure)}.` : "";
    return `${start} data-why title="${esc(newest ? reason.replace(/\.$/, "") + newest : reason)}">${words.dash}</td>`;
  }
  const record = view.numbers[id];
  const best = (view.orders ? isBest(cell, measure, ctx) : measure.id === colour.measure && ctx.green.has(rt.id)) ? " best" : "";
  const when = mode.one_day ? "" : " · " + day(dated(record), ctx);
  const small = ctx.small.of(row, measure, rt);
  const texts = besides(cell, ctx).filter(entry => !entry.measure || entry.measure === measure.id).map(entry => entry.whole);
  // Also what the number next to it says of this one, where this one does not say it itself.
  const next = [...small?.texts ?? [], ...small?.sent ?? []].filter(text => !texts.includes(text.slice(rt.label.length + 2)));
  const said = [...new Set([...texts, ...next])].map(text => " · " + esc(text));
  if (measure.first_text) said.unshift(" · " + esc(clockName(view, record)));
  const codes = [...ctx.small.letters].filter(([word]) => small?.words.has(word)).map(([, mark]) => mark);
  // Only what is not said for the column or the line stands below the number.
  const below = [];
  if (brief(record) !== ctx.heads.get(column(measure, rt))) below.push(`<span>${esc(brief(record))}</span>`);
  if (!mode.one_day && dated(record) !== ctx.lineDay) below.push(`<span class="date">${day(dated(record), ctx)}</span>`);
  const star = small?.star ? `<button data-star="${esc(row.id)}" aria-label="${words.star}">*</button>` : "";
  const value = formatValue(record.values[measure.id].v, measure);
  return `${start} data-number="${id}" title="${esc(record.release)}${when}${said.join("")}">` +
    `<div><span class="n${best}"><b class="v">${value}</b></span><span class="m">${codes.length ? `<sup>${codes.join()}</sup>` : ""}${star}</span>` +
    `${below.length ? `<small>${below.join(`<span class="dot"> · </span>`)}</small>` : ""}</div></td>`;
}

// One decimal below 10 and none from 10 on, sized after rounding.
function percentage(value) {
  const text = formats[value < 10 ? 1 : 0].format(value);
  return text === "10.0" ? "10" : text;
}

function gapPlace(row, measure, ctx) {
  const { view, state, words, pair } = ctx;
  const start = `<td data-gap="${esc(row.id)}" data-by="${esc(measure.id)}"`;
  const gap = gapOf(row, state, measure.id);
  const here = id => shown(lookup(row.cells, id), state.view, measure.id);
  if (!gap) {
    // Only what may not be compared is called so. Nothing is said where a number that the view hides keeps the distance back.
    const reasons = lookup(lookup(lookup(row.refused, state.compare), state.view), measure.id);
    return reasons ? `${start} title="${esc(reasons.join(" · "))}"><small>${words.unlisted}</small></td>` : `${start}>${words.dash}</td>`;
  }
  const rival = view.numbers[gap.to];
  const value = formatValue(rival.values[measure.id].v, measure);
  const size = percentage(Math.abs(gap.pct));
  const far = size === "0.0" ? "0%" : (gap.pct < 0 ? "−" : "+") + size + "%";
  const holds = line => Object.values(line.cells).some(cell => numbersOf(cell).includes(gap.to));
  const away = holds(row) ? null : view.rows.find(holds);          // the rival stands in another line of the model
  const where = away ? ", " + esc(view.conditions.find(c => c.id === away.condition).label) : "";
  const name = esc(view.runtimes.find(rt => rt.id === rival.runtime).label);
  const drawn = view.numbers[here(rival.runtime)];
  const other = !away && drawn && formatValue(drawn.values[measure.id].v, measure) !== value;
  let printed = !away && drawn && !other ? name : `${name} ${value}${where}`;          // the value stands in the line already
  if (other) {          // not the number of the line: what differs is said
    const release = brief(rival) !== brief(drawn), file = rival.file?.name !== drawn.file?.name;
    if (release) printed = `${name} ${esc(brief(rival, 14))}: ${value}`;
    if (file || !release) printed += `, ${file ? words.otherFile : day(dated(rival), ctx)}`;
  }
  const same = gap.pct < 0 && isBest(row.cells[pair ? pair[0] : view.runtimes[0].id], measure, ctx) ? " · " + words.tie : "";
  return `${start} data-to="${gap.to}" title="${name} ${esc(rival.release)} · ${day(dated(rival), ctx)} · ${value}${where}${same}">` +
    `<div><b>${far}</b> <small>${printed}</small></div></td>`;
}

function longText(value, render = esc) {
  const full = render(value);
  if (typeof value !== "string" || value.length <= 160 || Array.from(value).length <= 160) return full;
  return `<details><summary>${esc(cut(value, 81))}</summary>${full}</details>`;
}

function content(value, words, prefix = "") {
  if (value == null) return words.dash;
  if (typeof value !== "object") return longText(value);
  if (Array.isArray(value)) return value.map(v => content(v, words)).join(", ") || words.dash;
  return Object.entries(value).map(([key, v]) => {
    const name = prefix + esc(key);
    if (v && typeof v === "object" && !Array.isArray(v) && Object.keys(v).length) {
      return content(v, words, name + ".");
    }
    return name + " " + content(v, words);
  }).join(", ") || words.dash;
}

function source(path, words) {
  if (!path) return words.dash;
  if (web(path)) return link(path, words.source);
  return `<details><summary>${words.path}</summary><span class="path">${esc(path)}</span></details>`;
}

function measurement(value, measure, words, clock) {
  if (!value) return words.dash;
  const print = n => formatValue(n, measure);
  const { high } = value;
  const low = value.how === "estimate" && value.low === 0 ? null : value.low;
  let range = "";
  if (low != null && high != null) {
    if (print(low) !== print(high) || print(low) !== print(value.v)) range = print(low) + "–" + print(high);
  }
  else if (low != null) range = words.from + " " + print(low);
  else if (high != null) range = words.upTo + " " + print(high);
  // A value taken over fewer runs than the record has says so itself.
  return print(value.v) + [range, esc(clock), counts(value, words)].filter(Boolean).map(text => `<small>${text}</small>`).join("");
}

function counts({ runs, passes }, words) {
  return [runs != null && content(runs, words), passes != null && content(passes, words) + " " + (passes === 1 ? words.pass : words.passes)]
    .filter(Boolean).join(" · ");
}

const recordKeys = new Set(["runtime", "release", "label", "day", "began", "file", "draft", "context",
  "settings", "runs", "passes", "answers", "values", "words", "notes", "command", "source", "first_text"]);

function more(record, words) {
  const lines = [];
  for (const [key, value] of Object.entries(record)) {
    if (recordKeys.has(key)) continue;
    let field = value;
    if (key === "known") {
      field = Object.keys(value).filter(k => value[k] === "name");
      if (!field.length) continue;
    }
    if (key === "sources") field = value.length;
    const name = lookup(words.fields, key) ?? key;
    lines.push(`<div>${esc(name)}: ${content(field, words)}</div>`);
  }
  if (!lines.length) return words.dash;
  const count = `${lines.length} ${lines.length === 1 ? words.field : words.fieldCount}`;
  return `<details><summary>${count}</summary>${lines.join("")}</details>`;
}

function draft(value, words) {
  if (!value || typeof value !== "object") return content(value, words);
  const { name, link: url, ...settings } = value;
  const parts = [];
  if (name) parts.push(longText(name, text => link(url, text)));          // nothing stands in for a name that nobody told
  if (Object.keys(settings).length) parts.push(`<div class="sub">${content(settings, words)}</div>`);
  return parts.join("") || words.dash;
}

function bitShares(text) {
  const match = /^(.+); (\d+(?:\.\d+)? bits per weight)$/.exec(text);
  if (!match) return text;
  const parts = match[1].split(", ").map(part => /^(\d+ bit) (0\.\d+|1\.0+)$/.exec(part));
  if (parts.some(part => !part)) return text;
  // Shift the decimal point before converting to binary, keeping half-up ties.
  const shares = parts.map(([, kind, fraction]) =>
    parts.length === 1 ? kind : percentage(Number(fraction + "e2")) + "% " + kind);
  return shares.join(", ") + " · " + match[2];
}

function detailMeasures(measures, ctx, chosen) {
  return measures.filter(m => ctx.measures.some(pick => pick.id === m.id) === chosen);
}

function detailRow(row, runtime, id, measures, ctx) {
  const { words, view, state } = ctx;
  const record = view.numbers[id];
  const file = record.file;
  const current = lookup(row.cells[runtime.id].show, state.view);
  const marks = measures.filter(m => lookup(current, m.id) === id);
  const partial = measures.some(m => lookup(record.values, m.id) && !marks.includes(m));
  const labels = partial ? " · " + clockMeasures(marks, [record]).map(m => esc(m.label)).join(", ") : "";
  const mark = marks.length ? `<small>${words.shown}${labels}</small>` : "";
  const notes = [...(record.words ?? []), ...(record.notes ?? [])];
  const command = record.command && longText(record.command, text => `<code>${esc(text)}</code>`);
  const values = chosen => detailMeasures(measures, ctx, chosen)
    .map(m => measurement(lookup(record.values, m.id), m, words, m.first_text && clockName(view, record)));
  const cells = [
    link(runtime.link, runtime.label) + mark,
    record.label ? `${esc(record.label)}<small>${longText(record.release)}</small>` : longText(record.release),
    day(dated(record), ctx),
    ...values(true),
    counts(record, words) || words.dash, content(record.answers, words),
    file ? longText(file.name, text => link(file.link, text)) +
      (file.mark ? `<div class="sub" title="${esc(file.mark)}">${esc(cut(file.mark, 24))}</div>` : "") : words.dash,
    content(bitShares(file?.bits), words),
    command ? `${command}<button data-copy>${words.copy}</button>` : null,
    content(record.settings, words), content(record.context, words), draft(record.draft, words),
    notes.map(text => longText(text)).join("<br>") || words.dash,
    ...values(false),
    more(record, words),
    source(record.source, words)
  ];
  const start = `<tr data-more-of="${esc(row.id)}" data-number="${id}" data-shown="${marks.map(m => esc(m.id)).join(" ")}">`;
  return { start, cells };
}

function historyPlot(row, rt, measure, ctx) {
  const { view } = ctx;
  const points = [];
  let peak = 0;
  let step = 88;
  const cell = lookup(row.cells, rt.id);
  const memory = ["memory_mb", "memory_steady_mb"].includes(measure.id);
  for (const id of (memory && cell?.memory_history) || cell?.history || []) {
    const record = view.numbers[id];
    const value = lookup(record.values, measure.id);
    if (!value) continue;
    const text = formatValue(value.v, measure);
    const short = brief(record, 12);
    step = Math.max(step, text.length * 9 + 12, Array.from(short).length * 11 + 12);
    peak = Math.max(peak, value.v);
    points.push({ id, release: record.release, short, text, value: value.v });
  }
  if (points.length < 2) return "";
  // Reserve separate bands for values and releases, even for steep slopes.
  points.reverse();
  const path = [];
  const labels = points.map(({ id, text, value, release, short }, i) => {
    const x = step * (i + 0.5);
    const y = 86 - Math.round(value / (peak || 1) * 580) / 10;
    path.push(`${x},${y}`);
    return `<g><title>${esc(release)}</title><circle data-number="${id}" cx="${x}" cy="${y}" r="3"></circle>` +
      `<text x="${x}" y="14">${text}</text><text x="${x}" y="106">${esc(short)}</text></g>`;
  });
  const width = step * points.length;
  const caption = ctx.measures.length > 1 ? rt.label + " · " + measure.label : rt.label;
  return `<figure tabindex="0"><figcaption>${esc(caption)}</figcaption>` +
    `<svg data-history="${esc(row.id)} ${esc(rt.id)} ${esc(measure.id)}" width="${width}" height="112" text-anchor="middle">` +
    `<line x1="0" x2="${width}" y1="86" y2="86"></line><polyline points="${path.join(" ")}"></polyline>` +
    labels.join("") + "</svg></figure>";
}

function aboutNumbers(row, runtimes, ctx) {
  const { mode, measures, words } = ctx;
  const lines = [];
  for (const rt of runtimes) {
    const cell = lookup(row.cells, rt.id);
    const notes = new Map();
    const reasons = new Map();
    const grounded = new Set();          // these are read here or nowhere: never folded
    function add(messages, text, m) {
      if (!messages.has(text)) messages.set(text, new Set());
      messages.get(text).add(m);
    }
    for (const { whole, measure, ground } of besides(cell, ctx)) {
      const text = ground ? `${whole} (${ground})` : whole;
      if (ground) grounded.add(text);
      for (const m of measures) {
        if ((!measure || measure === m.id) && shown(cell, mode.id, m.id) != null) add(notes, text, m);
      }
    }
    for (const m of measures) {
      if (shown(cell, mode.id, m.id) == null) add(reasons, why(cell, mode.id, m.id, words), m);
    }
    const messages = [...notes, ...reasons];
    if (!messages.length) continue;
    const texts = [];
    for (const [text, group] of messages) {
      const prefix = group.size === measures.length ? "" :
        measures.filter(m => group.has(m)).map(m => esc(m.label)).join(", ") + ": ";
      texts.push(prefix + (grounded.has(text) ? esc(text) : longText(text)));
    }
    lines.push(`<li data-about="${esc(row.id)} ${esc(rt.id)}"><strong>${esc(rt.label)}</strong> · ${texts.join(" · ")}</li>`);
  }
  return lines.length ? `<section><h2>${words.about}</h2><ul>${lines.join("")}</ul></section>` : "";
}

// What the head of the line had to cut, for a reader without a mouse.
function wholeNames(row, ctx) {
  const names = [ctx.models.get(row.model).label, ctx.conditions.get(row.condition).label];
  return names.filter(name => cut(name, 40) !== name).map(name => `<p data-whole>${esc(name)}</p>`).join("");
}

function details(row, runtimes, columns, ctx) {
  const { words, view, state } = ctx;
  const numbers = [];
  const plots = [];
  for (const rt of runtimes) {
    for (const id of lookup(row.cells, rt.id)?.all ?? []) numbers.push([rt, id]);
    for (const m of ctx.measures) plots.push(historyPlot(row, rt, m, ctx));
  }
  const ids = numbers.map(([, id]) => id);
  const measures = availableMeasures(view, ids);
  const clocks = ids.map(id => view.numbers[id]).filter(n => n.values.ttft_ms || n.values.prefill_tps);
  const values = chosen => clockMeasures(detailMeasures(measures, ctx, chosen), clocks)
    .map(m => [esc(label(m)), 116, true]);
  const heads = [
    [words.runtime, 120, true], [words.release, 108, true], [words.day, 90, true], ...values(true),
    [words.runs, 60], [words.answers, 180], [words.file, 200], [words.bits, 170],
    [words.command, 220], [words.settings, 192], [words.context, 90], [words.draft, 160],
    [words.notes, 200], ...values(false), [words.more, 220], [words.source, 80]
  ];
  const rows = numbers.map(([rt, id]) => detailRow(row, rt, id, measures, ctx));
  // Decide once for the whole line, before giving missing commands their caption.
  const kept = heads.map(([, , required], i) => required ||
    rows.some(({ cells }) => cells[i] != null && cells[i] !== words.dash));
  const visible = heads.filter((_, i) => kept[i]);
  const width = visible.reduce((sum, [, w]) => sum + w, 0);
  const header = visible.map(([name, w]) => `<th scope="col" style="width:${w}px">${name}</th>`);
  const body = rows.map(({ start, cells }) => start + cells.filter((_, i) => kept[i])
    .map(cell => `<td>${cell ?? words.notRecorded}</td>`).join("") + "</tr>");
  const command = numbers.some(([, id]) => view.numbers[id].command);
  const reasons = lookup(row.open, state.view);
  return `<tr data-details="${esc(row.id)}"><td colspan="${columns + 1}"><div class="detail" style="--hide:'${words.hide}'">` +
    wholeNames(row, ctx) + aboutNumbers(row, runtimes, ctx) +
    (plots.some(Boolean) ? `<div class="plots">${plots.join("")}</div>` : "") +
    `<div class="records" tabindex="0"><table aria-label="${words.details}" style="width:${width}px">` +
    `<thead><tr>${header.join("")}</tr></thead><tbody>${body.join("")}</tbody></table></div>` +
    (command ? "" : `<small class="no-command">${words.noCommand}${onward("command", ctx)}</small>`) +
    [[words.unresolved, reasons], [words.undecided, lookup(row.undecided, state.view)]].map(([title, said]) => said?.length
      ? `<section><h2>${title}</h2>${said.map(r => `<div>${longText(r)}</div>`).join("")}</section>` : "").join("") +
    "</div></td></tr>";
}

// Two lines of a table in the order of the lists.
function listed(a, b, { models, conditions }) {
  return models.get(a.model).index - models.get(b.model).index ||
    conditions.get(a.condition).index - conditions.get(b.condition).index;
}

function orderedRows(part, ctx) {
  const { view, state } = ctx;
  const values = new Map();
  if (state.sort) {
    const measure = ctx.measures.find(m => m.id === state.by);
    const sign = measure.better === "low" ? 1 : -1;
    for (const row of part.rows) {
      const id = shown(lookup(row.cells, state.sort), state.view, state.by);
      values.set(row, state.sort === "*" ? gapOf(row, state, state.by)?.pct ?? Infinity
        : id == null ? Infinity : sign * view.numbers[id].values[state.by].v);
    }
  }
  // Without a sort the models that can be compared stand first, each part in the order of the lists.
  const alone = row => part.placed.has(row.model) ? 0 : 1;
  return part.rows.sort((a, b) =>
    (state.sort ? values.get(a) - values.get(b) : alone(a) - alone(b)) || listed(a, b, ctx));
}

function partName(row, ctx) {
  return esc(ctx.machines.get(row.machine).label) + " · " + esc(ctx.processors.get(row.processor).label);
}

// The measures whose group ends, in this table, with the distance to the best other number.
function measuresWithGap(part, { measures, state }) {
  return measures.filter(m => part.rows.some(row => gapOf(row, state, m.id)));
}

function gapHead(m, { view, state, words, pair }) {
  const name = id => view.runtimes.find(rt => rt.id === id).label;
  const pressed = state.sort === "*" && state.by === m.id;
  const first = name(pair ? pair[0] : view.runtimes[0].id);
  const title = first + " " + (pair ? `${words.versus} ${name(pair[1])}` : words.behind);
  const tip = [`${first} ${words.distance}`, pressed ? words.reset : words.sortBehind].join(" · ");
  return `<th scope="col"${pressed ? ' aria-sort="ascending"' : ""}><button data-sort="*" data-by="${esc(m.id)}"` +
    ` aria-pressed="${pressed}" title="${esc(tip)}">${esc(title)}</button></th>`;
}

// The name of a runtime, whole at every width: it breaks between two words only.
function tag(rt, view) {
  const words = rt.label.split(" ").map(word => `<span>${esc(word)}</span>`);
  return `<span class="rt${view.orders && rt.id === view.runtimes[0].id ? " home" : ""}">${words.join(" ")}</span>`;
}

// Convert the width to a percentage of the larger value for the green threshold label.
function untilGreenEnds(m, place, { view, words }) {
  const found = view.widths?.find(w => w.measure === m.id && w.machine === place[0] && w.processor === place[1] && w.task === place[2]);
  if (!found || m.between === false) return "";
  const { percent } = found;
  const distance = 100 * (percent / (100 + percent));
  return ` <small data-width>${words.greenWithin} ${percentage(distance)}% ${words.ofTheBest}</small>`;
}

function tableHead(part, runtimes, withGap, ctx) {
  const { state, measures, words } = ctx;
  const name = partName(part.row, ctx);
  if (!runtimes.length) return `<thead><tr><th${part.rows.some(row => row.withheld) ? ' colspan="2"' : ""}>${name}</th></tr></thead>`;
  const green = ctx.view.orders && part.rows.some(row => runtimes.some(rt => measures.some(m => isBest(lookup(row.cells, rt.id), m, ctx))));
  const groups = [];
  const heads = [];
  const place = [part.row.machine, part.row.processor, part.row.task];
  let widths = "";
  for (const m of measures) {
    const count = runtimes.length + withGap.includes(m);
    widths += "<colgroup>" + "<col>".repeat(count) + "</colgroup>";
    groups.push(`<th data-group="${esc(m.id)}" scope="colgroup" colspan="${count}"${hint(m)}>` +
      `${esc(m.label)} <small>${esc(m.unit)}</small>${green ? untilGreenEnds(m, place, ctx) : ""}</th>`);
    for (const rt of runtimes) {
      const pressed = state.sort === rt.id && state.by === m.id;
      const order = m.better === "low" ? "ascending" : "descending";
      const tip = [rt.label, rt.about, rt.listed === false && unusual(ctx), pressed ? words.reset : ctx.view.orders ? words.sort : words.sortHere].filter(Boolean).join(" · ");
      heads.push(`<th scope="col"${pressed ? ` aria-sort="${order}"` : ""}>` +
        `<button data-sort="${esc(rt.id)}" data-by="${esc(m.id)}" aria-pressed="${pressed}"` +
        ` title="${esc(tip)}">${tag(rt, ctx.view)}</button>` +
        `<small>${esc(ctx.heads.get(column(m, rt)) ?? "")}</small></th>`);
    }
    if (withGap.includes(m)) heads.push(gapHead(m, ctx));
  }
  return `<colgroup><col class="first"></colgroup>${widths}` +
    `<thead><tr><th rowspan="2">${name}${green ? `<small class="key"><b class="n best">${words.green}</b></small>` : ""}</th>${groups.join("")}</tr><tr>${heads.join("")}</tr></thead>`;
}

// What the letters and the star of a table mean, and what most of its numbers have in common: below it.
function legend(rows, ctx) {
  const { view, words, models, conditions, measures } = ctx;
  const { letters, values, labels, whole, common, stars } = ctx.small;
  const line = row => `${models.get(row.model).label} ${conditions.get(row.condition).label}`;
  const said = [...letters].map(([text, mark]) => `<p data-mark="${mark}" title="${esc([...whole.get(text)].join(" · "))}"><sup>${mark}</sup> ${esc(text + quoted([...labels.get(text) ?? []]))}` +
    `${values.has(text) ? ": " + values.get(text).map(([row, value]) => esc(`${line(row)} ${value}`)).join(", ") : ""}</p>`);
  if (stars) said.push(`<p data-stars><sup>*</sup> ${words.star}</p>`);
  for (const { word, about, count, of } of common) {
    said.push(`<p data-common>${about.length ? esc(about.join(", ")) + ": " : ""}${esc(word)} (${count} ${words.of} ${of} ${words.numbers})</p>`);
  }
  // Why a green is missing. The runtime can be one without a column here.
  const missing = rows.filter(row => !row.withheld).map(row => [row, coloured(row, ctx)]).filter(([, { by }]) => by);
  if (missing.length) {
    const measure = measures.find(m => m.id === colour.measure);
    const why = ctx.mode.one_day ? words.lessGreen.replace("{view}", () => view.views.find(newestNumbers).label) : words.lessGreenFaster;
    said.push(`<p data-less>${esc(why)}: ${missing.map(([row, { by, plain }]) =>
      esc(`${line(row)}: ${ctx.runtimes.find(rt => rt.id === by.id).label}, ${speed(by.record, measure)}${plain ? ` (${words.plainToo})` : ""}`)).join("; ")}</p>`);
  }
  return said.length ? `<div data-said>${said.join("")}</div>` : "";
}

function lineHead(row, first, open, ctx) {
  const { mode, words, models, conditions } = ctx;
  const model = models.get(row.model);
  const condition = conditions.get(row.condition);
  const title = [model.label, model.about].filter(Boolean).join(" · ");
  const kind = first ? "strong" : "span";          // whole at the first of its lines, faint at the others: a reader may begin anywhere
  const name = `<${kind} data-model title="${esc(title)}">${link(model.link, cut(model.label, 40))}</${kind}>`;
  const tip = [condition.label, condition.about].filter(Boolean).join(" · ");
  const sub = `<span title="${esc(tip)}">${esc(cut(condition.label, 40))}</span>` +
    (condition.listed === false ? `<small>${unusual(ctx)}</small>` : "");
  const more = row.withheld ? "" : `<button data-open="${esc(row.id)}" aria-expanded="${open}">${open ? words.hide : words.details}</button>`;
  let date = mode.one_day || !ctx.lineDay ? "" : day(ctx.lineDay, ctx);
  if (mode.one_day && !row.withheld) {
    // One day of measuring can go past midnight. The line says when its records began, as Details does.
    const [first, ...later] = [...new Set(ctx.lineDays)].sort();
    const when = first ?? (typeof row.day === "string" ? row.day : lookup(row.day, mode.id));
    const coverage = lookup(row.coverage, mode.id);
    if (when) date = [when, ...later.slice(-1)].map(d => day(d, ctx)).join("–");
    if (coverage) date += ` · ${coverage[0]} ${words.of} ${coverage[1]} ${words.runtimes}`;
  }
  return `<th scope="row"><div>${name}${sub}${date ? `<small>${date}</small>` : ""}${more}</div></th>`;
}

// The reason that all places of a runtime without any number share.
function because(reasons) {
  const [only] = reasons;
  if (reasons.size !== 1 || !only) return "";
  const text = cut(only, 60);
  return text === only ? ` (${esc(only)})` : ` <span title="${esc(only)}">(${esc(text)})</span>`;
}

// The notes that belong to this table, below it.
function tableNotes(part, { view, machines, mode }) {
  const { id, kind } = machines.get(part.row.machine);
  const fits = ({ table }) => table && (table.machine?.includes(id) ?? true) && (table.kind?.includes(kind) ?? true) &&
    (table.one_day ?? Boolean(mode.one_day)) === Boolean(mode.one_day);
  return (view.notes ?? []).map((note, i) => fits(note)
    ? `<p data-note="${i}">${esc(note.text)}</p>` : "").join("");
}

// The tasks to look in for runtimes that have no number in this table: for each the first one with a number on the same machine and processor.
function elsewhere(part, empty, { view, mode, measures }) {
  const near = view.rows.filter(row => row.machine === part.row.machine && row.processor === part.row.processor);
  const first = empty.map(rt => view.tasks.find(task => near.some(row => row.task === task.id &&
    measures.some(m => shown(lookup(row.cells, rt.id), mode.id, m.id) != null))));
  return view.tasks.filter(task => first.includes(task));
}

function earlierAddress({ at, processor, task }, models, { view, state }) {
  const there = { ...state, machine: at, processor, task };
  let target = prepare(view, there);
  const rows = target.tables.flatMap(part => part.rows);
  // A visible condition may show only another measure of the same runtime.
  const all = [...target.byRow.values()];
  function onlyFolded(model, rt, measure) {
    const has = row => row.model === model && shown(lookup(row.cells, rt.id), target.mode.id, measure.id) != null;
    return !rows.some(has) && all.some(has);
  }
  if (!target.others && models.some(({ id, missing }) => missing.some(rt =>
    target.measures.some(m => onlyFolded(id, rt, m))))) {
    // Opening these lines may make the requested gap sort available.
    target = prepare(view, { ...there, others: true });
  }
  const params = new URLSearchParams(fragment(target).slice(1));
  for (const key of filters) params.set(key, target.state[key]);
  return "#" + params;
}

function missingNotice(entry, ctx) {
  const { view, state, matches, runtimes, words, machines } = ctx;
  const missing = lookup(entry.views, state.view);
  if (!missing) return "";
  const models = [];
  const whole = [], short = [];
  for (const model of view.models) {
    if (matches && !matches.has(model.id)) continue;
    const ids = lookup(missing, model.id);
    if (!ids) continue;
    const absent = runtimes.filter(rt => ids.includes(rt.id));
    if (!absent.length) continue;
    models.push({ id: model.id, missing: absent });
    const names = absent.map(rt => rt.label).join(", ");
    whole.push(model.label + ": " + names);
    if (short.length === 5) continue;
    const here = view.rows.some(row => row.machine === entry.machine && row.processor === entry.processor &&
      row.task === entry.task && row.model === model.id && Object.values(row.cells).some(cell => numbersOf(cell).length));
    short.push(model.label + (here ? ` (${names})` : ""));
  }
  if (!models.length) return "";
  const rest = models.length - short.length;
  const more = rest ? ` ${words.and} ${rest} ${words.morePlaces}` : "";
  const way = earlierAddress(entry, models, ctx);
  return `<small data-not-yet title="${esc(whole.join(" · "))}">${words.notYet}: ${esc(short.join(", "))}${more}. ` +
    `${words.see} <a data-place href="${esc(way)}">${esc(machines.get(entry.at).label)}</a></small>`;
}

function notYet(ctx, part, drawn = []) {
  const { machine, processor, task } = part?.row ?? ctx.state;
  const notices = [];
  for (const entry of ctx.view.not_yet ?? []) {
    if (entry.machine !== machine || entry.task !== task || processor !== "*" && entry.processor !== processor) continue;
    if (drawn.some(t => t.row.processor === entry.processor)) continue;
    const notice = missingNotice(entry, ctx);
    if (!notice) continue;
    // Without a table heading, two processors can otherwise give identical links.
    const label = processor === "*" ? `<b>${esc(ctx.processors.get(entry.processor).label)}</b> ` : "";
    notices.push(label ? `<div class="missing">${label}${notice}</div>` : notice);
  }
  return notices.join("");
}

function table(part, widest, ctx) {
  ctx = { ...ctx, measures: clockMeasures(ctx.measures, part.rows) };
  const { measures, words, state } = ctx;
  // The columns: who has a number of the choice on a drawn line; where nobody has one, who has any number there. An opened line has all of these.
  const present = ctx.runtimes.filter(rt => part.rows.length && part.drawn.has(rt.id));
  const runtimes = part.told.size ? present.filter(rt => part.told.has(rt.id)) : present;
  const alone = part.rows.every(row => row.withheld);          // no line with a place under these columns tells why it is empty
  const empty = ctx.runtimes.filter(rt => part.seen.has(rt.id) && !part.all.has(rt.id) && (alone || !runtimes.includes(rt)));
  const withGap = measuresWithGap(part, ctx);
  const columns = measures.length * runtimes.length + withGap.length;
  const span = columns || Number(part.rows.some(row => row.withheld));          // the sentence of a left-out line needs one cell
  const rows = [...part.rows].sort((a, b) => listed(a, b, ctx));          // as a reader meets them, whatever the table is sorted by
  ctx.small = smallType(rows, runtimes, ctx);
  ctx.heads = new Map(measures.flatMap(m => runtimes.map(rt => [column(m, rt), most(rows
    .map(row => shown(lookup(row.cells, rt.id), ctx.mode.id, m.id)).filter(id => id != null).map(id => brief(ctx.view.numbers[id])))])));
  const body = [];
  // Else the sentence is not true of a line that somebody opened, or it stands below left-out lines alone.
  const divided = [...part.beside].every(model => part.compared.has(model)) && (part.beside.size || !part.left);
  let previous, above;          // the model of the line before, and of the last one before with numbers
  for (const row of orderedRows(part, ctx)) {
    const open = ctx.expanded.has(row.id);
    ctx.lineDays = lineDays(row, runtimes, ctx);
    ctx.lineDay = ctx.mode.one_day ? "" : most(ctx.lineDays);
    ctx.green = coloured(row, ctx).green;
    if (divided && !state.sort && !row.withheld && part.placed.has(above) && !part.placed.has(row.model)) {
      body.push(`<tr data-alone><td colspan="${columns + 1}"><div>${words.alone}</div></td></tr>`);
    }
    const head = lineHead(row, previous !== row.model, open, ctx);
    previous = row.model;
    if (!row.withheld) above = row.model;
    const cells = [];
    if (row.withheld) {
      const sentence = words.withheld.replace("{day}", day(row.withheld.since, ctx));
      cells.push(`<td colspan="${span}"><div>${sentence}</div></td>`);
    } else for (const m of measures) {
      for (const rt of runtimes) cells.push(place(row, rt, m, ctx));
      if (withGap.includes(m)) cells.push(gapPlace(row, m, ctx));
    }
    if (!cells.length && span) cells.push("<td></td>");
    body.push(`<tr data-${row.withheld ? "withheld" : "line"}="${esc(row.id)}">${head}${cells.join("")}</tr>`);
    if (open) body.push(details(row, part.lent ? [] : present, span, ctx));
  }
  let foot = "";
  if (part.rows.length && empty.length) {
    const there = elsewhere(part, empty, ctx).map(task => `<button data-task="${esc(task.id)}">${esc(task.label)}</button>`);
    foot += `<small>${words.none}: ${empty.map(rt => esc(rt.label) + because(part.missed.get(rt.id) ?? part.seen.get(rt.id))).join(", ")}` +
      `${there.length ? `. ${words.see} ${there.join(" · ")}` : ""}</small>`;
  }
  if (part.folded) {
    const count = part.folded + " " + (part.folded === 1 ? words.line : words.lines);
    const action = state.others ? words.hide + " " + count :
      part.folded + " " + (part.folded === 1 ? words.moreLine : words.moreLines);
    foot += `<button data-folded="${part.folded}" aria-pressed="${state.others}">` +
      `${action} (${words.folded})</button>`;
  }
  foot += notYet(ctx, part);
  if (foot) foot = `<tfoot><tr><td colspan="${span + 1}"><div>${foot}</div></td></tr></tfoot>`;
  const sizes = `--columns:${widest};--count:${columns};--gaps:${withGap.length}`;
  return `<div class="scroll"><table data-part="${esc(part.key)}" style="${sizes}">` +
    tableHead(part, runtimes, withGap, ctx) + `<tbody>${body.join("")}</tbody>${foot}</table></div>` +
    (part.rows.some(row => !row.withheld) ? legend(rows, ctx) + tableNotes(part, ctx) : "") +
    newReleases(part.row, ctx);
}

// Where a model that was looked for has numbers, when the chosen table has none: the first places in the order of the lists.
// Two compared runtimes stay chosen where a line has both; elsewhere the way leads to all runtimes, and says so.
function places(ctx) {
  const { view, state, words, mode, measures, matches, pair } = ctx;
  if (!matches) return words.empty;
  const rows = ctx.allRows.filter(row => matches.has(row.model));
  const found = new Map();
  for (const row of rows) {
    if (!fitsChoice(row, mode, measures)) continue;
    const at = filters.map(key => view[key + "s"].findIndex(item => item.id === row[key]));
    const place = found.get(at.join()) ?? { at, both: !pair, measured: false };
    // A left-out line leads somewhere only by itself: where there are numbers, they decide what the way shows.
    if (row.withheld ? !place.measured : true) {
      if (!row.withheld && !place.measured) Object.assign(place, { both: !pair, measured: true });
      place.both ||= fitsChoice(row, mode, measures, pair);
    }
    found.set(at.join(), place);
  }
  if (!found.size) return rows.length ? words.unused : words.nowhere + onward("model", ctx);
  const near = [...found.values()].sort(({ at: a }, { at: b }) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
  const everyone = view.compares?.find(line => !line.runtimes?.length);
  const links = near.slice(0, 6).map(({ at, both, measured }) => {
    const items = filters.map((key, i) => view[key + "s"][at[i]]);
    const there = { ...state, ...Object.fromEntries(filters.map((key, i) => [key, items[i].id])) };
    if (!both) there.compare = everyone.id;
    const target = prepare(view, there);
    const everybody = pair && !target.pair;          // a line that a check left out can stand where the two are no choice
    if (everybody) there.compare = everyone.id;
    const seen = row => !row.withheld && fitsChoice(row, target.mode, measures, target.pair);
    if (measured && !target.tables.some(part => part.rows.some(seen))) there.others = true;          // the lines that have the number are folded there
    return `<a data-place href="${esc(address(view, there))}">${items.map(item => esc(item.label)).join(" · ")}` +
      `${everybody ? ` (${esc(everyone.label)})` : ""}</a>`;
  });
  return `${words.notHere}. ${words.see} ${links.join(", ")}${near.length > 6 ? ` ${words.and} ${near.length - 6} ${words.morePlaces}` : ""}`;
}

function machineTables(drawn, widest, below, ctx) {
  const { machines, state, words, targets = ctx.expanded, preferences } = ctx;
  const groups = new Map(), earlier = new Map();
  for (const part of drawn) {
    const id = part.row.machine;
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push(part);
  }
  if (state.machine === "*") for (const id of groups.keys()) {
    const { behind } = machines.get(id);
    if (!behind) continue;
    if (!earlier.has(behind)) earlier.set(behind, []);
    earlier.get(behind).push(id);
  }
  const order = [...machines.values()].filter(m => state.machine !== "*" || !m.behind);
  let first = drawn.find(t => state.machine !== "*" || !machines.get(t.row.machine).behind);
  const drawGroup = parts => parts.map(part => {
    first ??= part;          // every table is in a fold
    return table(part, widest, ctx) + (part === first ? below : "");
  }).join("");
  let html = "", lines = 0;
  for (const machine of order) {
    if (ctx.brief && lines >= 45) break;          // more than a screen holds
    const parts = groups.get(machine.id) ?? [];
    for (const { rows } of parts) lines += rows.length;
    html += drawGroup(parts);
    for (const id of earlier.get(machine.id) ?? []) {
      const tables = groups.get(id);
      for (const { rows } of tables) lines += rows.length;
      const count = tables.length + " " + (tables.length === 1 ? words.table : words.tables);
      const open = (preferences?.get(id) ?? !parts.length) || tables.some(t => t.rows.some(row => targets.has(row.id)));
      html += `<details data-behind="${esc(id)}"${open ? " open" : ""}>` +
        `<summary>${esc(machines.get(id).label)}: ${count}</summary>${drawGroup(tables)}</details>`;
    }
  }
  return html;
}

function tables(ctx) {
  const { tables, machines, processors, view, mode } = ctx;
  const about = [mode?.about, view.legend].filter(Boolean).map(esc).join(" · ");
  const below = (about ? `<p class="about">${about}</p>` : "") + differs(ctx);
  if (!tables.length) return `<p role="status">${places(ctx)}</p>` + notYet(ctx) + below;
  tables.sort((a, b) =>
    machines.get(a.row.machine).index - machines.get(b.row.machine).index ||
    processors.get(a.row.processor).index - processors.get(b.row.processor).index);
  // Where two runtimes are compared, a table without a line for both is only named.
  const apart = ctx.pair ? tables.filter(t => !t.rows.length) : [];
  const drawn = tables.filter(t => !apart.includes(t));
  const widest = Math.max(...drawn.map(t => t.rows.length ? t.drawn.size * ctx.measures.length + measuresWithGap(t, ctx).length : 0));
  let html = machineTables(drawn, widest, below, ctx);
  if (ctx.brief) return html;
  if (apart.length) {
    const count = apart.reduce((sum, t) => sum + t.folded, 0);
    const names = apart.map(t => `<span data-apart="${esc(t.key)}">${partName(t.row, ctx)}</span>`);
    html += `<p class="apart"><button data-folded="${count}" aria-pressed="false">${ctx.view.orders ? ctx.words.noBoth : ctx.words.noLine}: ` +
      `${names.join(", ")} (${count} ${count === 1 ? ctx.words.line : ctx.words.lines})</button></p>`;
  }
  return html + notYet(ctx, null, drawn) + (drawn.length ? "" : below);
}

// Summarize differences found by the second checker for the page header and the expandable list.
function differing({ words, differs: entries }) {
  // One cell can differ in several views and measures: it counts once. An entry that names no cell counts by itself.
  const inCells = entries.filter(entry => entry.row && entry.runtime);
  const cells = new Set(inCells.map(entry => JSON.stringify([entry.row, entry.runtime]))).size;
  const others = entries.length - inCells.length;
  const count = (n, one, many) => n ? [`${n} ${n === 1 ? one : many}`] : [];
  const counted = [...count(cells, words.cell, words.cells),
    ...(cells ? count(others, words.otherPlace, words.otherPlaces) : count(others, words.place, words.places))].join(` ${words.and} `);
  return `${words.differs} ${counted}`;
}

function differs(ctx) {
  const { view } = ctx;
  if (!ctx.differs.length) return "";
  const rows = new Map(view.rows.map(row => [row.id, row]));
  const lines = ctx.differs.map(entry => {
    const parts = [];
    const row = rows.get(entry.row);
    if (row) parts.push(partName(row, ctx), esc(ctx.models.get(row.model).label),
      esc(ctx.conditions.get(row.condition).label));
    for (const key of ["runtime", "measure", "view"]) {
      if (entry[key]) parts.push(esc(view[key + "s"].find(item => item.id === entry[key]).label));
    }
    parts.push(esc(entry.text));
    return `<li data-differ="${view.differs.indexOf(entry)}">${parts.join(" · ")}</li>`;
  });
  return `<details class="differs" data-differs><summary>${differing(ctx)}</summary>` +
    `<ul>${lines.join("")}</ul></details>`;
}

function toggle(key, title, state) {
  const expanded = Boolean(state[key]);
  return `<button data-set="${key}:1" aria-pressed="${expanded}" aria-expanded="${expanded}">${title}</button>`;
}

// A build without a place among the releases has no earlier one: how many shown numbers that leaves uncompared.
function unordered({ view, runtimes, words }) {
  const count = formats[0];
  const names = [];
  for (const entry of view.unordered ?? []) {
    const runtime = runtimes.find(rt => rt.id === entry.runtime);
    if (runtime) names.push(`${count.format(entry.numbers)} ${words.of} ${count.format(entry.of)} ${words.numbersOf} ${esc(runtime.label)}`
      + (entry.program ? ` (${esc(entry.program)})` : ""));
  }
  return names.length ? `<p data-unordered>${words.noEarlier}: ${names.join(", ")}. ${words.noNumber}</p>` : "";
}

// An unnamed entry covers the programs that share their release order.
function inGroup(rt, entry, number) {
  return entry.program ? number.program === entry.program : !rt.counted_apart?.includes(number.program);
}

function compared(ctx) {
  const { view, words, state, machines } = ctx;
  if (!view.compared?.length) return "";
  const allChanges = () => esc(fragment({ ...ctx, state: { ...state, changes: "all" } }));
  const byMachine = view.compared[0].machines != null;
  const single = byMachine && machines.has(state.machine);
  const count = n => formats[0].format(n);
  const measures = clockMeasures(view.measures, view.rows).filter(m => view.compared.some(entry => lookup(entry.measures, m.id)));
  // Builds of one release have several short names. Two programs of a runtime can share one, and then each line says whose count it is.
  const shortName = entry => {
    const names = new Set(Object.values(view.numbers).filter(n => n.runtime === entry.runtime && n.release === entry.release)
      .filter(n => {
        const rt = view.runtimes.find(r => r.id === entry.runtime);
        return !rt.counted_apart || inGroup(rt, entry, n);
      }).map(n => n.label ?? n.release));
    return names.size === 1 ? [...names][0] : null;
  };
  const nameKey = entry => JSON.stringify([entry.runtime, shortName(entry) ?? entry.release]);
  const programs = new Map();
  for (const entry of view.compared) programs.set(nameKey(entry), (programs.get(nameKey(entry)) ?? new Set()).add(entry.program));
  function cell(m, found) {
    if (!found) return `<td>${words.dash}</td>`;
    const apart = found.apart + found.alone, done = found.of - apart;
    const worse = esc(m.worse ?? words.slower);
    const ofThem = n => `${count(n)} ${words.ofThem} ${worse}`;
    const told = [`${count(found.worse)} ${worse}`, `${count(found.better)} ${esc(m.improved ?? words.faster)}`];
    if (found.little) told.push(`${count(found.little)} ${words.alike}`);
    if (found.open) {
      const detail = found.open_worse ? ` (${ofThem(found.open_worse)})` : "";
      told.push(`${count(found.open)} ${words.notCertain}${detail}`);
    }
    // How much was compared comes first: "0 slower" alone reads like an answer for all of them.
    const rest = [];
    if (apart) {
      const open = found.again ? `${ofThem(found.again)}, ${words.notSettled}` : "";
      const again = open && ` (${view.unsettled?.length ? `<a data-unsettled href="${allChanges()}">${open}</a>` : open})`;
      const parts = [found.apart && `${count(found.apart)} ${words.otherWay}${again}`, found.alone && `${count(found.alone)} ${words.noOlder}`];
      rest.push(`${words.unlisted[0].toUpperCase() + words.unlisted.slice(1)}: ${parts.filter(Boolean).join(", ")}.`);
    }
    if (byMachine && found.older) rest.push(`${count(found.older)} ${words.stillOlder}.`);
    return `<td>${count(done)} ${words.of} ${count(found.of)} ${words.compared}${done ? ": " + told.join(", ") : ""}${rest.length ? `<small>${rest.join(" ")}</small>` : ""}</td>`;
  }

  function row(rt, entry) {
    const short = shortName(entry);
    const name = short != null && programs.get(nameKey(entry)).size === 1 ? short : (short ?? entry.release) + (entry.program ? ` (${entry.program})` : "");
    const cells = measures.map(m => cell(m, lookup(entry.measures, m.id)));
    // Choosing one machine selects the release. Its counts still cover every machine named here.
    const on = byMachine ? `<small data-on>${entry.machines.map(id => esc(machines.get(id).label)).join(", ")}</small>` : "";
    // Which release is new: the day of its first number here.
    const days = Object.values(view.numbers).filter(n => n.runtime === entry.runtime && n.release === entry.release && inGroup(rt, entry, n))
      .map(dated).filter(Boolean).sort();
    const since = days.length ? `<small data-since>${words.firstMeasured} ${day(days[0], ctx)}</small>` : "";
    return `<tr><th scope="row">${tag(rt, view)} ${esc(name)}${since}${on}</th>${cells.join("")}</tr>`;
  }

  const first = [], more = [];
  for (const rt of view.runtimes) {
    const met = new Set();
    for (const entry of view.compared) {
      if (entry.runtime !== rt.id || single && !entry.machines.includes(state.machine)) continue;
      // The file gives newest first, even when release names have no natural order.
      const rows = byMachine && !single && met.has(entry.program) ? more : first;
      rows.push(row(rt, entry));
      met.add(entry.program);
    }
  }
  if (!first.length) return "";
  function table(rows) {
    return `<table data-compared><thead><tr><th scope="col">${words.newestRelease}</th>` +
      `${measures.map(m => `<th scope="col">${esc(m.label)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table>`;
  }
  const about = single ? words.newReleasesHere : words.newReleasesAbout;
  const main = byMachine ? table(first) : `<div class="scroll">${table(first)}</div>`;
  const extra = more.length ? `<details data-compared-more><summary>${count(more.length)} ${words.moreReleases}</summary>${table(more)}</details>` : "";
  return `<section class="compared"><h2>${words.newReleases}</h2><p>${about}</p>${main}${extra}</section>`;
}

// List confirmed changes first, then possible regressions, including those involving different files or settings.
const moves = view => [...(view.changes ?? []), ...(view.unsettled ?? [])];

function changeLine({ entry, index, row, unsettled }, away, ctx) {
  const { view, words } = ctx;
  const measure = clockMeasures(view.measures, [row]).find(m => m.id === entry.measure);
  const runtime = view.runtimes.find(rt => rt.id === entry.runtime);
  const point = (id, value) => {
    const record = view.numbers[id];
    return `${formatValue(value ?? record.values[measure.id].v, measure)} (${esc(record.label ?? record.release)})`;
  };
  const parts = [
    esc(ctx.models.get(row.model).label), esc(ctx.conditions.get(row.condition).label),
    esc(runtime.label) + (entry.variant ? ", " + esc(entry.variant) : ""),
    ...(entry.facts?.packages ? [entry.facts.packages.map(esc).join(" → ")] : []),
    `${esc(label(measure))} ${point(entry.from, entry.from_value)} → ${point(entry.to, entry.to_value)}` + (entry.clock ? " " + words[entry.clock + "Clock"] : ""),
    `${percentage(entry.percent)}% ${esc(entry.word ?? words[entry.way])}` + (entry.shown === false ? ", " + words.notShown : "")
  ];
  if (unsettled) parts.push([words.notSettled, words[{ file: "fileChanged", settings: "settingChanged", unsure: "fileUnsure" }[entry.changed]]].filter(Boolean).join(": "));
  else if (entry.in_turns === false) parts.push(words.notInTurns);
  if (away) parts.unshift(esc(view.tasks.find(t => t.id === row.task).label));
  if (away || ctx.grouped) parts.unshift(partName(row, ctx));
  const reasons = unsettled ? [...(entry.what ?? []), entry.why].filter(Boolean) : [];
  const what = reasons.length ? `<small data-what>${reasons.map(esc).join(" · ")}</small>` : "";
  return `<button data-change="${index}">${parts.join(" · ")}${what}</button>`;
}

function changeHeading(here, { view, words, state }) {
  if (!here.length) return `<h2>${words.changes} · ${words.noneHere}</h2>`;
  const moved = new Map();
  for (const { entry, unsettled } of here) {
    const count = moved.get(entry.runtime) ?? [0, 0, 0];
    count[unsettled ? 2 : entry.way === "slower" ? 0 : 1]++;
    moved.set(entry.runtime, count);
  }
  const told = view.runtimes.filter(rt => moved.has(rt.id)).map(rt => {
    const [worse, better, open] = moved.get(rt.id);
    return `${esc(rt.label)}: ${[worse && `${worse} ${words.worse}`, better && `${better} ${words.better}`, open && `${open} ${words.worse}, ${words.notSettled}`].filter(Boolean).join(", ")}`;
  });
  return toggle("changes", `${words.changes} · ${told.join(" · ")}`, state);
}

function changes(ctx) {
  const { view, state, words, byRow, matches, pair } = ctx;
  const entries = moves(view);
  if (!entries.length) return { section: "", apart: unordered(ctx) };
  const rows = new Map(ctx.allRows.map(row => [row.id, row]));
  const here = [], away = [];
  // Keep the index in the whole file even when the two lists interleave.
  for (const [index, entry] of entries.entries()) {
    const row = rows.get(entry.row);
    if (!row || row.withheld) continue;
    const fits = byRow.has(entry.row) && (!matches || matches.has(row.model)) && (!pair || pair.includes(entry.runtime));
    const unsettled = index >= (view.changes?.length ?? 0);
    (fits ? here : away).push({ entry, index, row, unsettled });
  }
  if (!here.length && !away.length) return { section: "", apart: unordered(ctx) };
  const all = state.changes === "all";
  const lines = [changeHeading(here, ctx)];
  if (state.changes) for (const line of here) lines.push(changeLine(line, false, ctx));
  if (away.length) {
    lines.push(`<button data-set="changes:all" aria-pressed="${all}">${away.length} ${words.elsewhere}</button>`);
    if (all) for (const line of away) lines.push(changeLine(line, true, ctx));
  }
  // With no local heading button, keep the note about earlier builds in the footer.
  if (here.length && state.changes) lines.push(unordered(ctx));
  return { section: `<section class="changes">${lines.join("")}</section>`, apart: here.length ? "" : unordered(ctx) };
}

function newReleases({ machine, processor }, ctx) {
  const { view, mode, words, machines, processors, allRows } = ctx;
  const lines = [];
  for (const [index, entry] of (view.new_releases ?? []).entries()) {
    if (entry.machine !== machine || entry.processor !== processor) continue;
    const rt = view.runtimes.find(r => r.id === entry.runtime);
    // Count each row once across all tasks and measures, even when the row is folded or a search hides it.
    const today = view.made.at.slice(0, 10);
    const own = id => {
      const record = view.numbers[id];
      return !record.apart && dated(record) <= today && inGroup(rt, entry, record);
    };
    const names = new Map();
    let total = 0, n = 0;
    for (const row of allRows) {
      if (row.withheld || row.machine !== machine || row.processor !== processor) continue;
      const cell = lookup(row.cells, rt.id);
      if (!cell) continue;
      const ids = Object.values(lookup(cell.show, mode.id) ?? {}).filter(own);
      if (ids.length) total++;
      if (ids.some(id => view.numbers[id].release === entry.release)) n++;
      for (const id of numbersOf(cell).filter(own)) {
        const record = view.numbers[id];
        if (record.release !== entry.release && record.release !== entry.before) continue;
        const name = brief(record);
        names.set(record.release, names.has(record.release) && names.get(record.release) !== name ? record.release : name);
      }
    }
    if (!n) continue;
    let runtime = rt.label, release = names.get(entry.release) ?? entry.release;
    if (entry.program) {
      // Some short names already begin with the program.
      if (release.endsWith(" " + entry.release)) {
        runtime += " " + release.slice(0, -entry.release.length - 1);
        release = entry.release;
      } else if (entry.program.startsWith(rt.id + "-")) {
        const program = entry.program.slice(rt.id.length + 1);
        runtime += " " + program.charAt(0).toUpperCase() + program.slice(1);
      } else runtime += " " + entry.program;
    }
    const values = { runtime, release, machine: machines.get(machine).label, processor: processors.get(processor).label,
      since: day(entry.since, ctx), regular: day(entry.regular_since, ctx),
      before: names.get(entry.before) ?? entry.before, n: formats[0].format(n), total: formats[0].format(total) };
    const move = entry.regular_since ? words.releaseRegular + (entry.before ? words.releaseBefore : "") : "";
    const count = total === 1 ? words.releaseOne : n === total ? words.releaseAll : words.releaseSome;
    const text = (words.releaseFirst + move + ". " + count).replace(/\{(\w+)\}/g, (_, key) => values[key]);
    lines.push(`<p data-new-release="${index}">${esc(text)}</p>`);
  }
  return lines.join("");
}

function footer({ view, words, state, matches, pair }, apart) {
  const notes = (view.notes ?? []).filter(note => !note.table).map(note =>
    `<section><h2>${link(note.link, note.title)}</h2><p>${esc(note.text)}</p></section>`
  );
  if (apart) notes.push(apart);
  if (view.left_out?.length) {
    let count, found;
    const excluded = new Map();
    // What no line of the table has, no choice names: such a line fits every choice, like one that says nothing there.
    const known = Object.fromEntries(filters.map(k => [k, new Set(view.rows.map(row => row[k]))]));
    for (const [index, item] of view.left_out.entries()) {
      if (filters.some(k => known[k].has(item[k]) && state[k] !== "*" && state[k] && item[k] !== state[k])) continue;
      if (matches && item.model && !matches.has(item.model)) continue;
      if (pair && item.runtime && !pair.includes(item.runtime)) continue;
      const launches = item.launches ?? 1;
      found = true;
      count = (count ?? 0) + launches;
      if (state.left) {
        const times = launches >= 2 ? ` (${launches} ${words.launches})` : "";
        const record = item.source ? " " + source(item.source, words) : "";
        if (!excluded.has(item.why)) excluded.set(item.why, { why: item.why, total: 0, lines: [] });
        const group = excluded.get(item.why);
        group.total += launches;
        group.lines.push(`<li data-left="${index}">${esc(item.what)}${times}${record}</li>`);
      }
    }
    if (found) notes.push(toggle("left", words.leftOut + (count ? ` (${count})` : ""), state));
    const groups = [...excluded.values()].sort((a, b) => b.total - a.total);
    groups.forEach(({ why, total, lines }, i) => {
      const count = total ? ` (${formats[0].format(total)} ${total === 1 ? words.launch : words.launches})` : "";
      notes.push(`<details data-why="${i}"><summary>${esc(why)}${count}</summary><ul>${lines.join("")}</ul></details>`);
    });
  }
  return `<footer>${notes.join("")}</footer>`;
}

// Every row of this view is left out: one sentence stands for the tables.
function wholeViewOut({ withheld, mode, view }) {
  return withheld.length > 0 && withheld.length === view.withheld_of[mode.id];
}

function withheldNotes(ctx) {
  const { withheld, mode, view, words } = ctx;
  const n = withheld.length;
  if (wholeViewOut(ctx)) return "";
  const notes = (view.withheld_parts ?? []).filter(part => part.view === mode.id).map(({ of }) => {
    const text = words.withheldPart.replace("{part}", words.withheldParts[of]).replace("{day}", day(view.made.at, ctx));
    return `<p data-left-out="${esc(of)}">${text}${!n && ["totals", "list"].includes(of) ? " " + words.rowsStand : ""}</p>`;
  });
  if (n) {
    const text = n === 1 ? words.withheldOne : words.withheldMany;
    notes.unshift(`<p data-left-out>${text.replace("{n}", formats[0].format(n)).replace("{N}", formats[0].format(view.withheld_of[mode.id]))}</p>`);
  }
  return notes.join("");
}

function markup(ctx, words) {
  const { view } = ctx;
  ctx.words = words;
  ctx.dates = new Map();
  ctx.yet = unmeasured(view);
  for (const key of ["machines", "processors", "models"]) {
    ctx[key] = indexById(view[key]);
  }
  const made = view.made;
  const ways = (view.links ?? []).map((way, i) =>
    `<a data-link="${i}" href="${esc(way.link)}">${esc(way.label)}</a>`).join("");
  const results = wholeViewOut(ctx) ? `<p data-left-out="view">${words.withheldView.replace("{day}", day(made.at, ctx))}</p>` : tables(ctx);
  const moved = changes(ctx);
  return `<header><h1>${esc(view.title || words.title)}</h1>` +
    `<div>${words.updated} ${day(made.at, ctx)} · ${link(made.link, made.source)}</div>` +
    ways + `<button data-theme-button>${words.dark}</button></header>` +
    (ctx.differs.length ? `<p data-differs-count>${differing(ctx)}</p>` : "") +
    controls(ctx) + colourChoice(ctx) + withheldNotes(ctx) + results + (ctx.brief ? "" : compared(ctx) + moved.section + footer(ctx, moved.apart));
}

function draw(view, state, words) {
  return markup(prepare(numbersAlone(view), state), words);
}

// The beginning of the page at its plain address, more than a screen holds, for the file to carry as it is.
function first(view, words) {
  return markup(Object.assign(prepare(numbersAlone(view)), { brief: true }), words);
}

function daylight() {
  try { return localStorage.getItem("theme") !== "dark"; } catch { return true; }
}

// The file begins with its first tables, so that they stand on the screen while the data still comes. They can be read and moved, but no control works yet.
function welcome(main) {
  // The address asks for something else, or the browser brings the reader back to a place further down.
  const back = ["reload", "back_forward"].includes(globalThis.performance?.getEntriesByType("navigation")[0]?.type);
  if (location.hash || back) main.textContent = "";
  document.documentElement.dataset.theme = daylight() ? "light" : "dark";
  for (const control of main.querySelectorAll("button, select, input, summary")) control.inert = true;          // until the page draws them anew
  fitting(main).fit();
  delete document.documentElement.dataset.early;          // now it may be seen: in its colours, its widths and at its own address
  document.addEventListener("DOMContentLoaded", start);
}

async function copyCommand(button, words) {
  const code = button.parentElement.querySelector("code");
  try {
    await navigator.clipboard.writeText(code.textContent);
    button.textContent = words.copied;
  } catch {
    const folded = code.closest("details");
    if (folded) folded.open = true;
    const selection = window.getSelection();
    selection.selectAllChildren(code);
    button.textContent = document.execCommand("copy") ? words.copied : words.manual;
  }
}


// The view as build.py folded it. A number is put together when it is first asked for: the opening table needs few of them.
function unfolded({ beside, ...view }) {
  const { ids, fields } = view.numbers, columns = Object.entries(fields), numbers = {};
  ids.forEach((id, i) => Object.defineProperty(numbers, id, { configurable: true, enumerable: true, get() {
    const value = {};
    for (const [field, [table, places]] of columns) if (places[i] >= 0) value[field] = table[places[i]];
    Object.defineProperty(numbers, id, { value, enumerable: true });
    return value;
  } }));
  for (const row of view.rows) for (const cell of Object.values(row.cells)) {
    for (const mode of Object.keys(cell.beside || {})) cell.beside[mode] = beside[cell.beside[mode]];
  }
  return { ...view, numbers };
}

// Gives the tables in `main` their widths. `stale` says whether the page has changed its size since.
function fitting(main) {
  function plain(box) {
    const table = box.firstElementChild;
    table.style.minWidth = "";
    for (const col of table.querySelectorAll("col")) col.style.width = "";
    for (const cell of box.querySelectorAll("td[data-number]")) cell.style.removeProperty("--marks");
  }

  function dateWidth(cell, own, need, tight) {
    const date = cell.querySelector(".date");
    if (!date) return 0;
    const width = date.getBoundingClientRect().width;
    // In a tight table nothing else uses the space below the marks.
    if (tight) return width + 5;
    const borrowed = date.parentElement.getBoundingClientRect().width - own;
    return width + need + 8 - borrowed;
  }

  // Align the digits on the widest marks and allow for dates even on other lines.
  function marks(box, tight) {
    const table = box.firstElementChild, columns = new Map(), widths = [...table.querySelectorAll("col")];
    for (const cell of box.querySelectorAll("td[data-number]")) {
      if (!columns.has(cell.cellIndex)) columns.set(cell.cellIndex, []);
      columns.get(cell.cellIndex).push(cell);
    }
    const all = [...columns].map(([at, cells]) => {
      const need = Math.max(...cells.map(cell => cell.querySelector(".m").scrollWidth));
      const digits = Math.max(...cells.map(cell => cell.querySelector(".v").offsetWidth)) + (tight ? 7 : 10);
      const own = cells[0].getBoundingClientRect().width;
      const minimum = Math.max(digits + need, ...cells.map(cell => dateWidth(cell, own, need, tight)));
      return { at, cells, need, own, more: minimum > own ? Math.ceil(minimum) - own : 0 };
    });
    const wide = all.filter(({ cells, need }) => need > cells[0].querySelector(".m").clientWidth);
    for (const { cells, need } of wide) for (const cell of cells) cell.style.setProperty("--marks", `${need}px`);
    const short = all.filter(({ more }) => more > 0);
    // Use spare width in the gap columns before widening the table.
    const least = Math.min(...all.map(({ own }) => own));
    const gaps = [...table.querySelectorAll("[data-gap]")].filter((cell, i, list) => cell.parentNode === list[0].parentNode);
    const spare = gaps.reduce((sum, cell) => sum + Math.max(0, cell.offsetWidth - least), 0);
    const grow = short.reduce((sum, { more }) => sum + more, 0) - spare;
    if (grow > 0) table.style.minWidth = `${table.offsetWidth + Math.ceil(grow)}px`;
    for (const { at, own, more } of short) widths[at].style.width = `${own + more}px`;
  }

  // A line where the name of a release would be cut has the day below it.
  function days() {
    const lines = [...main.querySelectorAll("[data-line]")].filter(visible);
    for (const line of lines) line.classList.remove("two");
    const cut = lines.filter(line => [...line.querySelectorAll("[data-row] small > :first-child:not(.date)")].some(name => name.scrollWidth > name.clientWidth));
    for (const line of cut) line.classList.add("two");
  }

  function visible(el) {
    return el.closest?.("details[data-behind]")?.open !== false;
  }

  let fitted = "";
  const size = () => `${main.offsetWidth} ${main.offsetHeight}`;

  // Overflow on a wide screen would make this box the sticky header's scroll parent.
  function fit() {
    const boxes = [...main.querySelectorAll(".scroll")].filter(visible);
    boxes.forEach(plain);
    // One narrow column is enough: the look is the table's, and what a column gets for its letters does not change it.
    const tight = boxes.map(box => [...box.querySelectorAll("[data-row]")].some(cell => cell.offsetWidth < 100));
    boxes.forEach((box, i) => {
      box.classList.toggle("tight", tight[i]);
      marks(box, tight[i]);
    });
    const narrow = boxes.map(box => box.firstElementChild.offsetWidth > box.offsetWidth);          // its own bar for scrolling counted in
    boxes.forEach((box, i) => {
      box.classList.toggle("narrow", narrow[i]);
      box.tabIndex = narrow[i] ? 0 : -1;
    });
    days();          // a taller line can bring the bar
    const bars = boxes.map(box => box.offsetWidth - box.clientWidth);
    // Without a bar the style sheet's own 0 stands: a value on the box would style all of its cells once more.
    boxes.forEach((box, i) => { bars[i] ? box.style.setProperty("--bar", `${bars[i]}px`) : box.style.removeProperty("--bar"); });
    fitted = size();
  }

  return { fit, stale: () => size() !== fitted };
}

function start() {
  const data = id => JSON.parse(document.getElementById(id).textContent);
  const view = numbersAlone(unfolded(data("view")));
  const words = data("words");
  const main = document.querySelector("main");
  const { fit, stale } = fitting(main);
  let state, lastHash;
  let light = daylight();

  function theme() {
    document.documentElement.dataset.theme = light ? "light" : "dark";
    main.querySelector("[data-theme-button]").textContent = light ? words.dark : words.light;
  }


  // A control by its table, its place there and its own marks, whichever drawing it stands in.
  function identity(el) {
    const { folded, ...marks } = el.dataset;
    const place = el.closest("[data-row], [data-more-of]")?.dataset ?? {};
    return JSON.stringify([el.closest("[data-part]")?.dataset.part, { ...place }, el.name, marks, folded != null]);
  }

  // Every fold by the number, the line or the list it stands in, and its turn there.
  function folds() {
    const turns = new Map();
    return [...main.querySelectorAll("details")].map(el => {
      if (el.dataset?.behind != null) return [el.dataset.behind, el];
      if (el.dataset?.comparedMore != null) return [comparedMore, el];
      // Filtering can change both a reason's rank and its launch count.
      if (el.hasAttribute("data-why")) {
        const index = el.querySelector("[data-left]").dataset.left;
        return [JSON.stringify(["reason", view.left_out[index].why]), el];
      }
      const home = el.closest("[data-more-of], [data-details], [data-left]");
      const place = home ? JSON.stringify({ ...home.dataset }) : el.className;
      turns.set(place, (turns.get(place) ?? 0) + 1);
      return [place + turns.get(place), el];
    });
  }

  // Only a reader's choice survives a change of task. The default depends on the new tables.
  const preferences = new Map(), initial = new WeakMap();
  const comparedMore = Symbol("comparedMore");
  function rememberMachine(el) {
    // The tables that the file began with were not drawn here, and nobody could open or close one.
    if (initial.has(el) && el.open !== initial.get(el)) preferences.set(el.dataset.behind, el.open);
    initial.set(el, el.open);
  }

  function remember() {
    const unfolded = new Set();
    for (const [key, el] of folds()) {
      if (el.dataset?.behind != null) rememberMachine(el);
      else if (key === comparedMore) preferences.set(key, el.open);
      else if (el.open) unfolded.add(key);
    }
    return unfolded;
  }

  function restoreFolds(unfolded) {
    for (const [key, el] of folds()) {
      if (key === comparedMore) el.open = preferences.get(key) ?? false;
      else if (el.dataset?.behind == null) el.open = unfolded.has(key);
      else initial.set(el, el.open);
    }
  }

  function boxes() {
    return [...main.querySelectorAll(".scroll, .records")].map(box =>
      [box.closest("[data-details]")?.dataset.details ?? box.firstElementChild.dataset.part, box]);
  }

  function restore(focus) {
    const part = focus.closest("[data-part]")?.dataset.part ?? focus.querySelector("[data-apart]")?.dataset.apart;
    const table = [...main.querySelectorAll("[data-part]")].find(el => el.dataset.part === part);
    const same = identity(focus);
    const active = [...main.querySelectorAll("button, select, [name=find]")].find(el => identity(el) === same)
      ?? table?.querySelector("[data-folded]") ?? table?.parentElement;
    active?.focus({ preventScroll: true });
    if (focus.name === "find") active?.setSelectionRange(focus.selectionStart, focus.selectionEnd);
    if (active && table) active.scrollIntoView({ block: "nearest", inline: "nearest" });
  }

  function render(change, focus, revealId) {
    if (!change && state && lastHash === location.hash) return;
    if (!change && document.activeElement?.matches("button, select, [name=find]")) {
      focus = document.activeElement;
    }
    const positions = new Map(boxes().map(([key, box]) => [key, [box.scrollLeft, box.scrollTop]]));
    const unfolded = remember();
    const ctx = prepare(view, change ? { ...state, ...change } : parseHash(location.hash));
    if (change) {
      // A control can retain open Details without asking to jump to any of them.
      revealId ??= null;
      const hash = fragment(ctx);
      if (hash !== location.hash) {
        // A fragment-only URL leaves the hosting page's query intact.
        try {
          history.pushState({ pageReveal: revealId }, "", hash || "#");
        } catch {
          location.hash = hash;
        }
      }
    }
    lastHash = location.hash;
    state = ctx.state;
    // An unmarked address is a direct link to its expanded rows.
    ctx.targets = revealId === undefined ? ctx.expanded : new Set(revealId ? [revealId] : []);
    ctx.preferences = preferences;
    main.innerHTML = markup(ctx, words);
    restoreFolds(unfolded);
    theme();
    fit();
    for (const [key, box] of boxes()) [box.scrollLeft, box.scrollTop] = positions.get(key) ?? [0, 0];
    if (focus) restore(focus);
  }

  function reveal(entry) {
    const id = entry.row;
    const change = { open: [...state.open, id] };
    const row = view.rows.find(r => r.id === id);
    for (const key of filters) if (state[key] !== "*") change[key] = row[key];
    const model = view.models.find(m => m.id === row.model);
    if (!fold(model.label).includes(fold(state.find))) change.find = "";
    const pair = view.compares?.find(c => c.id === state.compare)?.runtimes;
    if (pair?.length && !pair.includes(entry.runtime)) change.compare = view.compares[0].id;
    render(change, null, id);
    const button = [...main.querySelectorAll("[data-open]")].find(el => el.dataset.open === id);
    button?.focus({ preventScroll: true });
    button?.scrollIntoView({ block: "center", inline: "nearest" });
  }

  // A details toggle does not bubble, and opening it need not resize the page.
  main.addEventListener("toggle", ({ target }) => {
    if (target.dataset?.behind == null) return;
    rememberMachine(target);
    if (target.open) fit();
  }, true);
  main.addEventListener("change", ({ target }) => {
    if (target.matches("select")) render({ [target.name]: target.value }, target);
  });
  main.addEventListener("input", event => {
    if (!event.isComposing && event.target.name === "find") render({ find: event.target.value }, event.target);
  });
  main.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) {
      // The fragment encodes choices, so the browser has no element to scroll to.
      if (!event.target.closest("a[data-unsettled]") || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (state.changes !== "all") render({ changes: "all" });
      const first = main.querySelector(".changes button");
      first?.focus({ preventScroll: true });
      first?.scrollIntoView({ block: "start" });
      return;
    }
    const machine = button.closest("details[data-behind]")?.dataset.behind;
    if (machine != null) preferences.set(machine, true);
    const { set, task, open, copy, change, themeButton, sort, by, folded, star } = button.dataset;
    if (themeButton != null) {
      light = !light;
      theme();
      try { localStorage.setItem("theme", light ? "light" : "dark"); } catch {}
      return;
    }
    if (copy != null) return copyCommand(button, words);
    if (change != null) return reveal(moves(view)[change]);
    if (folded != null) return render({ others: !state.others }, button);
    if (sort) {
      const reset = state.sort === sort && state.by === by;
      return render({ sort: reset ? "" : sort, by }, button);
    }
    if (star) return render({ open: [...state.open, star] }, button);
    if (task != null) return render({ task }, button);
    if (open) {
      const ids = state.open.includes(open) ? state.open.filter(id => id !== open) : [...state.open, open];
      return render({ open: ids }, button);
    }
    if (set === "changes:all") return render({ changes: state.changes === "all" ? true : "all" }, button);
    if (set) {
      const key = set.split(":")[0];
      render({ [key]: !state[key] }, button);
    }
  });
  // It also reports once after each drawing, which has just been fitted.
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(() => { if (stale()) fit(); }).observe(main);
  else window.addEventListener("resize", fit);
  window.addEventListener("popstate", event => render(null, null, (event?.state ?? history.state)?.pageReveal));
  window.addEventListener("hashchange", () => render());
  render();
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = Object.assign(draw, { draw, first, address, readAddress, formatValue, unfolded });
} else if (document.getElementById("view")) {
  start();
} else {
  welcome(document.querySelector("main"));
}
