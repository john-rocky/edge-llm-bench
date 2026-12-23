"""profile.json's content -> one HTML file without outside parts. The tables are plain HTML and read without a script; the
script only draws the flame graph."""
import html
import json

PHASE = {"decode": "Decode", "prefill": "Prompt"}
KIND = {"functions": "by function, of the thread that gives the answer", "operations": "by operation (the engine's own timers)"}
SPANS = ("An operation's time holds everything that happens while it runs, waiting for the other threads and repacking too; by function those stand "
         "in lines of their own. So the two tables give one kind of work different shares. ")
QUIET = ("waiting for the other threads", "not running", "not running, or in a sample that is missing", "not running, which includes waiting for the GPU", "between the operations")

CSS = """
:root{color-scheme:light;--bg:#f6f6f5;--card:#fff;--ink:#191919;--soft:#666;--line:#e4e4e2;--bar:#257de0;--quiet:#b9b9b6;--other:#f47230;
--more:#ec4647;--box:#cce3fd;--boxq:#e2e2df}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#111;--card:#191919;--ink:#efefef;--soft:#9c9c9c;--line:#333;--bar:#338ced;
--quiet:#5c5c5a;--other:#e76624;--more:#eb6263;--box:#0f4a96;--boxq:#3b3b39}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:60rem;margin:0 auto;padding:1.25rem 1rem 3rem}
h1{font-size:1rem;font-weight:600;color:var(--soft);margin:0 0 .5rem}
.head{font-size:1.6rem;line-height:1.25;font-weight:650;margin:0 0 .5rem;overflow-wrap:anywhere;text-wrap:balance}
.names{color:var(--soft);font-size:.875rem;overflow-wrap:anywhere}
details.side>summary{padding:.6rem 0;cursor:pointer}
h2{font-size:1.15rem;margin:0 0 .15rem}
h3{font-size:.95rem;margin:1.1rem 0 .1rem}
p{margin:.25rem 0}
.soft{color:var(--soft);font-size:.875rem}
section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:1rem;margin:1rem 0}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:.9rem;font-variant-numeric:tabular-nums}
th,td{text-align:right;padding:.35rem .5rem;border-top:1px solid var(--line);vertical-align:top}
th{font-weight:600;color:var(--soft);border-top:0}
td:not(:first-child){white-space:nowrap}
th:first-child,td:first-child{text-align:left;padding-left:0;overflow-wrap:break-word}
details.g{border-top:1px solid var(--line)}
details.g>summary{list-style:none;cursor:pointer;padding:.45rem 0;display:grid;grid-template-columns:1fr auto auto;gap:.1rem .75rem;align-items:baseline}
details.g>summary::-webkit-details-marker{display:none}
details.g>summary:focus-visible,button:focus-visible{outline:2px solid var(--bar);outline-offset:2px}
.track{grid-column:1/-1;height:10px}
.fill{height:10px;min-width:2px;border-radius:0 4px 4px 0;background:var(--bar)}
.fill.q{background:var(--quiet)}
.num{font-variant-numeric:tabular-nums;white-space:nowrap}
.items{padding:0 0 .6rem 1rem}
.items table{table-layout:fixed}
.items th:not(:first-child),.items td:not(:first-child){width:4.2rem}
.items td:first-child{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:.78rem;overflow-wrap:anywhere}
.d{display:grid;grid-template-columns:1fr auto auto;gap:.1rem .75rem;padding:.45rem 0;border-top:1px solid var(--line);align-items:baseline}
.d>:first-child{overflow-wrap:anywhere}
.d.name>:first-child{font:.78rem/1.45 ui-monospace,Menlo,Consolas,monospace}
.diff{grid-column:1/-1;display:grid;grid-template-columns:1fr 1fr;height:10px}
.diff i{display:block;height:10px;border-radius:4px 0 0 4px;background:var(--bar);justify-self:end}
.diff i.m{border-radius:0 4px 4px 0;background:var(--more);justify-self:start;grid-column:2}
#flame{position:relative;overflow:hidden;margin-top:.5rem}
#flame button{position:absolute;height:19px;border:0;border-radius:2px;background:var(--box);color:var(--ink);font:11px/19px ui-monospace,Menlo,Consolas,monospace;
text-align:left;padding:0 4px;overflow:hidden;white-space:nowrap;cursor:pointer}
#flame button.q{background:var(--boxq)}
#tell{min-height:3em;overflow-wrap:anywhere;font-size:.875rem}
.pick{display:flex;flex-wrap:wrap;gap:.4rem;margin:.5rem 0}
.pick button{border:1px solid var(--line);background:none;color:var(--ink);border-radius:6px;padding:.3rem .7rem;font:inherit;font-size:.875rem;cursor:pointer}
.pick button[aria-pressed=true]{border-color:var(--bar);box-shadow:inset 0 0 0 1px var(--bar)}
code{font:.78rem/1.45 ui-monospace,Menlo,Consolas,monospace;overflow-wrap:anywhere}
li{margin:.3rem 0}
"""

SCRIPT = """
const data=JSON.parse(document.getElementById('flames').textContent),box=document.getElementById('flame'),tell=document.getElementById('tell');
let now=Object.keys(data)[0],root=null;
const pct=v=>(100*v).toFixed(v<.01?2:1)+' %';
function draw(){const all=data[now].tree,top=root||all,wide=box.clientWidth;box.textContent='';let deep=0;
 const put=(n,x,w,d)=>{if(w<2)return;deep=Math.max(deep,d);const b=document.createElement('button');b.style.cssText=`left:${x}px;top:${d*21}px;width:${Math.max(1,w-2)}px`;
  if(data[now].quiet.includes(n.n))b.className='q';if(w>36)b.textContent=n.n;b.title=n.n+'  '+pct(n.v);b.setAttribute('aria-label',b.title);
  b.onclick=()=>{root=(n===top)?null:n;tell.textContent=n.n+(n.f?'  ('+n.f+')':'')+': '+pct(n.v)+' of the samples'+(root?'. Tap it again for the whole picture.':'');draw()};
  b.onmouseenter=()=>{tell.textContent=n.n+(n.f?'  ('+n.f+')':'')+': '+pct(n.v)+' of the samples'};
  box.append(b);let at=x;for(const c of n.c||[]){const cw=w*c.v/n.v;put(c,at,cw,d+1);at+=cw}};
 put(top,0,wide,0);box.style.height=(deep+1)*21+'px'}
document.querySelectorAll('.pick button').forEach(b=>b.onclick=()=>{now=b.dataset.k;root=null;tell.textContent='';
 document.querySelectorAll('.pick button').forEach(o=>o.setAttribute('aria-pressed',o===b));draw()});
addEventListener('resize',draw);draw();
"""


def e(text):
    return html.escape("" if text is None else str(text), quote=True)


def num(value, digits=1):
    return "" if value is None else f"{value:,.{digits}f}"


def ms(value):
    return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:.1f}" if abs(value) >= 10 else f"{value:.2f}"


def signed(value):
    return ("+" if value > 0 else "−" if value < 0 else "") + ms(abs(value))


def pct(value):
    return f"{100 * value:.0f} %"


def share(value):
    return f"{100 * value:.0f} %" if value >= .1 else f"{100 * value:.1f} %"


def group_list(table):
    top = max(g["share"] for g in table["groups"])
    out = []
    for g in table["groups"]:
        if g["share"] < .002:
            continue
        quiet = " q" if g["words"] in QUIET else ""
        named = [i for i in g["items"] if i["name"] and i["share"] >= .0005]
        rows = "".join(f"<tr><td>{e(i['name'])}{'<br><span class=soft>in ' + e(i['file']) + (', called by ' + e(i['from']) if i.get('from') else '') + '</span>' if i.get('file') else ''}</td>"
                       f"<td>{share(i['share'])}</td><td>{ms(i['ms'])}</td>"
                       + (f"<td>{num(i['calls'], 0)}</td>" if any(x.get("calls") for x in named) else "") + "</tr>" for i in named[:25])
        calls = "<th>times</th>" if any(i.get("calls") for i in named) else ""
        inner = f"<div class='items scroll'><table><tr><th>name</th><th>share</th><th>ms</th>{calls}</tr>{rows}</table></div>" if rows else ""
        out.append(f"<details class=g><summary><span>{e(g['words'][0].upper() + g['words'][1:])}</span><span class=num>{share(g['share'])}</span>"
                   f"<span class='num soft'>{ms(g['ms'])} ms</span><span class=track><span class='fill{quiet}' style='display:block;width:{100 * g['share'] / top:.2f}%'></span></span>"
                   f"</summary>{inner}</details>")
    return "".join(out)


def check(kind, table):
    if table["covered"] is None:
        return "The engine printed no time to hold the sum against."
    if kind == "operations":
        return f"The timed operations are {pct(table['covered'])} of {table['against']}."
    if table["how"] != "names on the stacks":
        return f"The phase is placed by the engine's own durations, back from its last computation; the thread ran for {pct(table['running'])} of it."
    return f"The sampled stretch is {pct(table['covered'])} of the time the engine measured."


def others(table):
    """What the other threads did meanwhile, in one sentence and a short table."""
    o = table["others"]
    if not o["threads"] or o["worked"] is None:
        return ""
    threads = f"{o['threads']} thread{'s' if o['threads'] != 1 else ''}"
    room, whose = ("1 more core", "that core's") if o["cores"] == 1 else (f"{o['cores']} more cores", f"the {o['cores']} cores'")
    named = [("waiting for work" if g["words"] == QUIET[0] else g["words"], g["share"]) for g in o["groups"] if g["share"] >= .005]
    rows = "".join(f"<tr><td>{e(name[0].upper() + name[1:])}</td><td>{share(part)}</td></tr>" for name, part in named)
    return (f"<h3>The other threads</h3><p class=soft>{threads} on {room} worked for {share(min(1, o['worked']))} of that time. "
            f"Share of {whose} time:</p><div class=scroll><table>{rows}</table></div>")


def phase_section(side, phase, many):
    kinds = [k for k in (("operations", "functions") if side["backend"] == "gpu" else ("functions", "operations")) if side[k].get(phase)]
    if not kinds:
        return ""
    out = [f"<section><h2>{PHASE[phase]}: where the time goes{': ' + e(side['label']) if many else ''}</h2>"]
    for n, kind in enumerate(kinds):
        t = side[kind][phase]
        body = (f"<p class=soft>{ms(t['ms'])} ms per {t['per']}, {KIND[kind]}. {check(kind, t)} Every percentage is a share of the {ms(t['ms'])} ms. "
                f"{SPANS if kind == 'operations' and len(kinds) > 1 else ''}Tap a line for the names in it.</p>" + group_list(t))
        if t.get("ggml"):
            body += ("<h3>The same samples by graph operation</h3><div class=scroll><table><tr><th>operation</th><th>share</th><th>ms</th></tr>" +
                     "".join(f"<tr><td>{e(o['name'])}</td><td>{share(o['share'])}</td><td>{ms(o['ms'])}</td></tr>" for o in t["ggml"][:15]) + "</table></div>")
        if kind == "functions":
            body += others(t)
        out.append(body if n == 0 else f"<details><summary><b>The same {KIND[kind]}</b></summary>{body}</details>")
    return "".join(out) + "</section>"


def speed_section(result):
    stored = result["stored"]
    runs = f"median of {stored['runs']}{' ' + stored['regime'] if stored.get('regime') else ''}" if stored.get("runs") else "no run counts"
    rows = [("The stored row" + (f" ({stored['date']}, {runs})" if stored.get("date") else ""), stored.get("decode"), stored.get("prefill"))]
    for side in result["sides"]:
        name = f"{side['label']}: " if len(result["sides"]) > 1 else ""
        for kind, text in (("control", "the same command now"), ("functions", "with the sampler on"), ("timers", "with the engine's timers on")):
            s = side["speeds"].get(kind) or {}
            if s:
                rows.append((name + text, s.get("decode", {}).get("tps"), s.get("prefill", {}).get("tps")))
    cells = "".join(f"<tr><td>{e(a)}</td><td>{num(b)}</td><td>{num(c)}</td></tr>" for a, b, c in rows)
    return ("<section><h2>Speed, with and without a profiler</h2><p class=soft>Tokens a second. A launch with a profiler on is never a speed result; "
            "it is here to show what profiling costs.</p><div class=scroll><table><tr><th></th><th>decode</th><th>prompt</th></tr>" + cells + "</table></div></section>")


def difference_section(result, entry):
    first = result["sides"][0]
    other = next(s for s in result["sides"] if s["key"] == entry["key"])
    order = ("operations", "functions") if first["backend"] == "gpu" and other["backend"] == "gpu" else ("functions", "operations")
    out, profilers = [], []
    for phase in ("decode", "prefill"):
        kind = next((k for k in order if f"{k}/{phase}" in entry["tables"]), None)
        if not kind:
            continue
        t = entry["tables"][f"{kind}/{phase}"]
        lead = t["groups"][0]
        profilers.append("sampler" if kind == "functions" else "engine's timers")
        biggest = max(abs(r["diff"]) for r in t["groups"]) or 1

        def line(r, name=""):
            width = min(100, 100 * abs(r["diff"]) / biggest)
            return (f"<div class='d{name}'><span>{e(r['name'] if name else r['name'][0].upper() + r['name'][1:])}</span><span class='num soft'>{ms(r['a'])} → {ms(r['b'])}</span>"
                    f"<span class=num>{signed(r['diff'])}</span><span class=diff><i{' class=m' if r['diff'] > 0 else ''} style='width:{width:.1f}%'></i></span></div>")
        same = [r for r in t["items"] if abs(r["diff"]) >= .005 * t["a"]]
        shown = [r for r in t["groups"] if abs(r["diff"]) >= .002 * t["a"]]
        out.append(f"<h3>{PHASE[phase]}</h3><p>The part that differs most: {e(lead['name'])}.</p>"
                   f"<p class=soft>ms per {t['per']}, {KIND[kind]}, largest difference first. Blue, to the left: less time in {e(other['label'])}. Red, to the right: more.</p>"
                   + "".join(line(r) for r in shown) +
                   f"<details><summary><b>The same by name</b></summary>{''.join(line(r, ' name') for r in same)}</details>")
    if not out:
        return ""
    speeds = "".join(f"<p>{PHASE[phase]}, without a profiler: {e(entry['speeds'][phase])}</p>" for phase in ("decode", "prefill") if entry["speeds"].get(phase))
    return (f"<section><h2>{e(first['label'])} beside {e(other['label'])}</h2>{speeds}"
            f"<p class=soft>The parts below: with the {' and the '.join(dict.fromkeys(profilers))} on, one launch each: no order. "
            f"They say where each side's time went, not which side is faster.</p>{''.join(out)}</section>")


def flame_section(result, quiet):
    data = {}
    buttons = []
    for side in result["sides"]:
        for phase in ("decode", "prefill"):
            tree = side["flames"].get(phase)
            if tree:
                key = f"{side['key']}-{phase}"
                data[key] = {"tree": tree, "quiet": quiet}
                name = f"{side['label']}, {PHASE[phase].lower()}" if len(result["sides"]) > 1 else PHASE[phase]
                buttons.append(f"<button data-k='{key}' aria-pressed='{'false' if buttons else 'true'}'>{e(name)}</button>")
    if not data:
        return ""
    # inside <script> only "</" and "<!--" can end the block early
    packed = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("<", "\\u003c")
    return ("<section><h2>Flame graph</h2><p class=soft>Every thread. Width is the share of the samples; a caller stands above what it called. "
            f"Gray is waiting. Tap a box to widen it.</p><div class=pick>{''.join(buttons)}</div><div id=flame></div><p id=tell class=soft></p>"
            f"<script type='application/json' id=flames>{packed}</script><script>{SCRIPT}</script></section>")


def quiet_names(result):
    return sorted({name for side in result["sides"] for table in side["functions"].values() for name in table["waits"]})


def render(result):
    sides = result["sides"]
    where = result["device"] + (f" (lab phone {result['lab']})" if result.get("lab") else "")
    title = f"{sides[0]['label']}, {sides[0]['file']}, {result['task']}, {where}"
    parts = [f"<h1>{e(title)}</h1><p class=head>{e(result['headline'])}</p>" + (f"<p class=names>{e(result['names'])}</p>" if result["names"] else "")]
    parts += [difference_section(result, d) for d in result["differences"]]
    for n, side in enumerate(sides):
        own = "".join(phase_section(side, phase, len(sides) > 1) for phase in ("decode", "prefill"))
        parts.append(own if n == 0 or not own else f"<details class=side><summary><b>{e(side['label'])}: its own profile</b></summary>{own}</details>")
    parts += [flame_section(result, quiet_names(result)), speed_section(result)]
    if result["notes"]:
        parts.append("<section><h2>What to keep in mind</h2><ul>" + "".join(f"<li>{e(n)}</li>" for n in result["notes"]) + "</ul></section>")
    if result.get("next"):
        parts.append("<section><h2>What comes next</h2>" + "".join(f"<p>{e(words)}{f'<br><code>{e(command)}</code>' if command else ''}</p>"
                                                                   for words, command in result["next"]) + "</section>")
    launches = "".join(f"<p><b>{e(leg['name'])}</b><br><code>{e(leg['command'])}</code></p>" for leg in result["launches"])
    unit = "; ".join(f"{k} {v}" for k, v in result["unit"].items())
    parts.append(f"<section><details><summary><b>What ran</b></summary><p class=soft>{e(unit)}</p>{launches}</details></section>")
    return ("<!DOCTYPE html>\n<html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>Why: {e(title)}</title><style>{CSS}</style></head><body><main>{''.join(parts)}</main></body></html>\n")
