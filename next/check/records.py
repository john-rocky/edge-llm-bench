"""Index records before looking at any reported destinations."""
from collections import defaultdict

TEST_SYSTEM = "Measured on a test version of the system, or not known to be a released one."


class Sources(dict):
    """Exact record links, plus path-only groups for older multi-record files."""
    def __init__(self):
        super().__init__()
        self.loose = {}
        self.groups = {}


def index(xs, records=None, inputs=None):
    """With no inputs, make deterministic stand-in keys for old launches.

    When auditing, an opaque record key on a shared path carries no launch
    identity. Resolve its destinations against the whole path instead.
    """
    result = Sources()
    explicit = defaultdict(list)
    for row in records or ():
        if isinstance(row,dict):
            lids = row.get("launches",row.get("launch",[]))
            for lid in ([lids] if isinstance(lids,str) else lids or []):
                explicit[row["source"],lid].append(row["record"])
    ids = {x["id"] for x in xs}
    unkeyed = defaultdict(lambda:defaultdict(list))
    for x in sorted(xs,key=lambda x:x["id"]):
        lid = x["id"]
        base = lid.removesuffix("#first")
        if base not in ids:
            base = lid
        if x.get("records"):
            keys = [(r["source"], r["record"]) for r in x["records"]]
            if len(keys)!=len(set(keys)) or set(x["source"])!={p for p,_ in keys}:
                raise ValueError(f"Inconsistent records for launch {lid}")
            for key in keys:
                result.setdefault(key,[]).append(x)
            continue
        for p in x["source"]:
            keys = explicit.get((p,lid)) or explicit.get((p,base))
            if keys:
                for k in keys:
                    result.setdefault((p,k),[]).append(x)
            else:
                unkeyed[p][base].append(x)

    by_path = defaultdict(list)
    for item in inputs or ():
        by_path[item.get("source")].append(item)
    exact = {p for p,_ in result}
    for p,groups in unkeyed.items():
        multi = (len(groups)>1 or p in exact or len(by_path[p])>1
                 or any("#" in base for base in groups))
        if inputs is not None and multi:
            result.groups[p] = list(groups.values())
            launches = result.loose[p] = [x for group in groups.values() for x in group]
            for item in by_path[p]:
                if item.get("went") not in ("duplicate","unreadable"):
                    result.setdefault((p,item.get("record")),launches)
        else:
            for pos,(base,group) in enumerate(groups.items(),1):
                record = group[0].get("record",base.rpartition("#")[2] if multi else None)
                if (p,record) in result:
                    record = pos
                    while (p,record) in result:
                        record += 1
                result[p,record] = group
    return result


def claimed_launches(numbers, ids, launches):
    """Resolve multi-destination claims by identity, independent of list order."""
    if len(launches) == 1:
        return [(i,launches[0]) for i in ids]
    matches = []
    for i in ids:
        n = numbers.get(str(i),{})
        members = n.get("launches") or [l["id"] for l in n.get("watch",{}).get("launches",[])]
        for x in launches:
            if x["id"] in members or (not members and x.get("conditions")==n.get("conditions")):
                matches.append((i,x))
    return matches


def launch_count(xs):
    """Split first and later replies share one start in an exclusion."""
    return len({x["id"].removesuffix("#first") for x in xs})


def described(key, xs):
    """What stands left out, in words: the model, the runtime, its release and the set."""
    _,_,model,_,rt,folder,release,_ = key
    return ", ".join(str(part) for part in (model,rt,release,folder) if part) or xs[0]["id"]


def receipts(b, xs, records):
    """What stands behind no launch: one entry for each set and sentence, with what every file of the group says. A file is listed where its machine is public,
    or where it names none and its set has launches, all of public machines. None: the list of the records is not there, or it does not tell the sets."""
    rows = [r for r in records or () if isinstance(r,dict)]
    told = [r for r in rows if not r.get("to") and r.get("went") != "duplicate"]
    if not rows or any("set" not in r for r in told):
        return None
    def hidden(machine):
        return b.lines("machines").get(machine,{}).get("public") is False and not b.options.get("inside")
    machines, groups = defaultdict(set), defaultdict(list)
    for x in xs:
        machines[x.get("set")].add(x.get("machine"))
    for r in told:
        mine = [r["machine"]] if r.get("machine") else machines.get(r["set"],())
        if mine and not any(map(hidden,mine)):
            groups[r.get("machine") if r["why"] == TEST_SYSTEM else r["set"],r["why"]].append(r)
    base = b.options.get("source_base") or ""
    result = []
    for (_,why),files in groups.items():
        first = min(r["source"] for r in files)
        same = {k:files[0][k] for k in ("machine","processor","model","task","runtime")
                if files[0].get(k) and all(r.get(k)==files[0][k] for r in files) and files[0][k] in b.catalog[k+"s"]}
        device = dict(machine=m,what=b.lines("machines")[m].get("label",m)) if (m:=same.get("machine")) in b.lines("machines") else dict(what=m or "Unknown machine")
        number = f"{len(files):,} " + ("record" if len(files)==1 else "records")        # a record can hold several launches, or none
        device["what"] = ", ".join((device["what"],number))
        result.append(dict(source=base+first,why=why) | (device if why==TEST_SYSTEM else dict(same,what=first)) | dict(launches=0))
    return result

def manifest(path):
    import json
    from .column import unique, invalid
    doc = json.loads(path.read_text(encoding="utf8"), object_pairs_hook=unique, parse_constant=invalid)
    if not isinstance(doc,list) or not all(isinstance(row,dict) and "source" in row and "record" in row
                                          for row in doc):
        raise ValueError("Expected a reader manifest of objects with source and record")
    return doc
