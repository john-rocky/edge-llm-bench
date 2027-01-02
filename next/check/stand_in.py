"""Generate a reproducible test publication using only the independent checker."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys
if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    __package__ = "check"
from .column import lines, read
from .evidence import Evidence, AXES, ordered
from .rules import Replay
from .page import Page
from .records import described, index, launch_count, manifest


def produce(launches, lists, options=None, *, records=None):
    xs = list(launches)
    records = list(records or ())
    default_at = "2026-12-29T00:00:00Z"
    b = Evidence(xs, lists, options, made_at=default_at)
    replay = Replay(b)
    page = Page(replay)
    view = {k:list(lines.values()) for k,lines in b.catalog.items()}
    view.update(contract=3, together=list(b.lines("together").values()), made=dict(at=b.options.get("at",default_at), source=b.options.get("source","records"), link=""),
                notes=[], numbers={str(n.id):n.data for n in b.numbers}, rows=[],
                compares=page.compares, left_out=[])
    for name in ("title","legend"):
        if name in b.options:
            view[name] = b.options[name]
    base = b.options.get("source_base") or ""
    for key,group in b.left.items():
        axes = {k:v for k,v in zip((*AXES[:4],"runtime"),key) if v is not None}
        view["left_out"].append(dict(axes,what=described(key,group),why=key[-1],
                                     launches=launch_count(group),source=base+group[0]["source"][0]))
    for key,group in b.kept.items():
        axes = dict(zip((*AXES[:4],"runtime"),key))
        view.setdefault("kept_beside", []).append(dict(
            axes, what=described(key,group), why=key[-1], launches=launch_count(group),
            source=base+min(p for x in group for p in x["source"]),
            numbers=len({b.support[x["id"]] for x in group})))
    docs = add_rows(view, replay, page)
    if not b.orders:
        view["widths"] = []
    pairs = pair_entries(replay, docs) if b.orders else []
    inputs = input_entries(b, xs, records)
    return deepcopy(view),pairs,inputs


def add_rows(view, replay, page):
    from .table import refused, row_clock
    b = replay.book
    blocked = refused(replay,page.compares) if b.orders else {}
    docs = {}
    for coords,cells in b.rows.items():
        docs[coords] = row = dict(zip(AXES,coords),id=b.names[coords],cells={},
                                 day=replay.days.get(coords),coverage=replay.coverage.get(coords,{}))
        if clock := row_clock(replay, coords):
            row[clock] = True
        if b.orders:
            row["gap"] = page.gap.get(coords,{})
            for field, reasons in (("open",page.open),("undecided",page.undecided),("refused",blocked)):
                if coords in reasons:
                    row[field] = reasons[coords]
        view["rows"].append(row)
        for rt in sorted(cells,key=b.ranks["runtime"].get):
            row["cells"][rt] = make_cell(replay, page, coords, rt, cells[rt])
    return docs


def make_cell(replay, page, coords, rt, ns):
    from .table import beside_in
    b = replay.book
    cell = dict(all=[n.id for n in ordered(ns)], show={})
    if b.orders:
        cell["best"] = {}
    cell.update(why={}, beside={}, history=replay.history[coords,rt])
    if (coords,rt) in replay.memory_history:
        cell["memory_history"] = replay.memory_history[coords,rt]
    if b.orders:
        cell["best_in"] = page.best_in[coords,rt]
        extra = beside_in(replay,page,coords,rt)
        if extra:
            cell["beside_in"] = extra
    for mode in b.views:
        key = coords,mode,rt
        _,picks,why = replay.places[key]
        cell["show"][mode] = {m:n.id for m,n in picks.items()}
        if why:
            cell["why"][mode] = why
        if page.beside[key]:
            cell["beside"][mode] = page.beside[key]
        if b.orders:
            marks = [m for m,n in picks.items() if (mode,m,n) in replay.winners]
            if marks:
                cell["best"][mode] = marks
    every = list(cell["why"].values())
    if len(every) == len(b.views) and every.count(every[0]) == len(every):
        cell["why"] = {"*":every[0]}
    return cell


def pair_entries(replay, docs):
    pairs = []
    for match in replay.pairs:
        a,z = match.a,match.b
        pair = dict(row=docs[a.row]["id"],view=match.view,measure=match.measure,a=a.id,b=z.id,may=match.may,why=match.why,order=match.order,
                    **replay.grounds[match.view,match.measure,a,z])
        if a.row != z.row:
            pair["row_b"] = docs[z.row]["id"]
        if match.best:
            pair["for_best"] = match.best
        if match.veto:
            pair["veto"] = [n.id for n in (z,a) if n in match.veto]
        if match.strongest:
            pair["strongest"] = True
        pairs.append(pair)
    return pairs


def input_entries(b, xs, records):
    inputs = []
    sources = index(xs,records)
    for (p,record),group in sources.items():
        to = sorted({b.support[x["id"]].id for x in group if x["id"] in b.support})
        why = None if to else b.sources[p,group[0]["id"]]
        inputs.append(dict(source=p,record=record,went="number" if to else "left-out",why=why,to=to))
    for item in records or ():
        if (isinstance(item,dict) and item.get("went") in ("unreadable","duplicate","left-out")
                and (item["source"],item["record"]) not in sources):
            inputs.append(dict(item,to=[]))
    return inputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launches",required=True,type=Path)
    parser.add_argument("--lists",nargs="+",action="extend",required=True)
    parser.add_argument("--out",required=True,type=Path)
    parser.add_argument("--inside",action=argparse.BooleanOptionalAction,default=None)
    parser.add_argument("--orders",action=argparse.BooleanOptionalAction,default=None)
    parser.add_argument("--fastest-by",choices=["measure","time","reply"])
    parser.add_argument("--across",nargs="*")
    parser.add_argument("--at")
    parser.add_argument("--source")
    parser.add_argument("--records",type=Path,help="reader manifest JSON or records directory")
    args = parser.parse_args()
    opts = {k:v for k,v in vars(args).items() if k in ("inside","orders","fastest_by","across","at","source") and v is not None}
    try:
        folder = args.records if args.records and args.records.is_dir() else args.launches.parent
        records = manifest(args.records) if args.records and args.records.is_file() else None
        if args.records and not args.records.exists():
            raise ValueError("Records path does not exist")
        opts.setdefault("source",folder.resolve().name)
        docs = produce((x for _,x in lines(args.launches)),read(*args.lists),opts,records=records)
    except (OSError,ValueError) as e:
        parser.exit(1,str(e)+"\n")
    args.out.mkdir(exist_ok=True,parents=True)
    for name,doc in zip(("view","pairs","inputs"),docs):
        (args.out/(name+".json")).write_text(json.dumps(doc,allow_nan=False,ensure_ascii=False,
                                                        separators=(",",":")),encoding="utf8")

if __name__ == "__main__":
    main()
