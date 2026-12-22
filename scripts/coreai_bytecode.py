"""Read the AICode dialect v2 in Core AI's MLIR bytecode v6 source assets.

Only the types, operations and storage needed for the weight census are decoded.
MLIR sections, attribute/type offsets, properties, and SSA value IDs are read
from the file. Resource payloads are skipped by length (no model-sized allocations).
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import prod
import mmap


MIN_WEIGHTS = 65536


def require(condition, reason):
    if not condition:
        raise ValueError(f"Core AI: {reason}")


class Cursor:
    def __init__(self, data, pos=0, end=None):
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else end

    def remaining(self):
        return self.end - self.pos

    def take(self, n):
        section = self.sub(n)
        return section.data[section.pos:section.end]

    def sub(self, n):
        require(0 <= n <= self.remaining(), "truncated MLIR bytecode section")
        section = Cursor(self.data, self.pos, self.pos + n)
        self.pos += n
        return section

    def byte(self):
        return self.take(1)[0]

    def integer(self):
        # MLIR's unsigned prefix varint: the first set bit indicates byte count.
        require(self.remaining() > 0, "truncated MLIR integer")
        first = self.data[self.pos]
        length = (first & -first).bit_length() if first else 9
        return int.from_bytes(self.take(length), "little") >> min(length, 8)

    def integers(self, n):
        require(n <= self.remaining(), "invalid MLIR vector count")
        return [self.integer() for _ in range(n)]

    def align(self, boundary):
        require(boundary and boundary <= 4096 and boundary & (boundary - 1) == 0,
                "invalid MLIR resource alignment")
        padding = (-self.pos) % boundary
        require(all(b == 0xcb for b in self.take(padding)), "invalid MLIR alignment padding")

    def finish(self):
        require(self.remaining() == 0, "unaccounted MLIR section bytes")


@dataclass
class Op:
    name: str
    properties: tuple
    operands: list
    results: list
    regions: list


@dataclass
class Block:
    args: list
    types: list
    ops: list


# AICode v2 scalar type IDs. These are dialect bytecode IDs, not builtin MLIR
# IDs or a checkpoint's dimensions.
DTYPES = {6: ("Float32", 32), 7: ("Float16", 16), 18: ("Int32", 32),
          20: ("Int8", 8), 21: ("Int4", 4), 23: ("UInt64", 64), 24: ("UInt32", 32)}
CONST = "primitive.constant_v1"
QUANT = "primitive.blockwise_shift_scale_v2"
GRAPH = "dataflow.graph_v1"
OUTPUT = "dataflow.output_v1"
MATMUL = "broadcasting_batch_matmul_v1"


class Bytecode:
    def __init__(self, data):
        r = Cursor(data)
        require(r.take(4) == b"ML\xefR" and r.integer() == 6, "unsupported MLIR bytecode version")
        end = data.find(b"\0", r.pos, min(r.pos + 256, r.end))
        require(end >= r.pos, "missing MLIR producer string")
        r.take(end - r.pos + 1)
        sections = {}
        while r.remaining():
            tag, length = r.byte(), r.integer()
            if tag & 128:
                r.align(r.integer())
            key = tag & 127
            require(key not in sections, "duplicate MLIR section")
            sections[key] = r.sub(length)
        require(set(sections) == {0, 1, 2, 3, 4, 5, 6, 8}, "unsupported MLIR sections")

        r = sections[0]
        lengths = r.integers(r.integer())
        self.strings = []
        for size in reversed(lengths):
            value = r.take(size)
            require(value.endswith(b"\0") and b"\0" not in value[:-1], "invalid MLIR string")
            self.strings.append(value[:-1].decode())
        r.finish()

        r = sections[1]
        require(r.integers(5) == [1, 1, 3, 1, 2] and self.strings[0] == "aicode",
                "unsupported AICode dialect/version")
        count = r.integer()
        require(r.integer() == 0 and r.integer() == count, "unsupported AICode op name table")
        names = r.integers(count)
        require(all(n & 1 for n in names), "unregistered AICode operation")
        self.names = [self.strings[n >> 1] for n in names]
        require(len(set(self.names)) == count, "duplicate AICode operation name")
        r.finish()

        r, contents = sections[3], sections[2]
        na, nt = r.integers(2)
        self.attrs, self.types = [], []
        for total, entries in ((na, self.attrs), (nt, self.types)):
            require(r.integer() == 0 and r.integer() == total, "unsupported attribute/type dialect")
            for size in r.integers(total):
                require(size & 1, "unsupported textual attribute/type")
                entries.append(contents.take(size >> 1))
        r.finish()
        contents.finish()

        r = sections[8]
        self.props = []
        for _ in range(r.integer()):
            entry = r.sub(r.integer())
            values = []
            while entry.remaining():
                values.append(entry.integer())
            self.props.append(tuple(values))
        r.finish()

        r, resources = sections[6], sections[5]
        require(r.integers(2) == [0, 0], "unsupported MLIR external resources")
        self.resources = []
        for _ in range(r.integer()):
            name, length = r.integers(2)
            require(r.byte() == 0, "unsupported MLIR resource kind")
            entry = resources.sub(length)
            alignment, size = entry.integers(2)
            entry.align(alignment)
            entry.sub(size)
            entry.finish()
            self.resources.append((self.strings[name], size))
        require(len({name for name, _ in self.resources}) == len(self.resources), "duplicate MLIR resources")
        r.finish()
        resources.finish()

        r = sections[4]
        require(r.integer() == 2, "unsupported AICode asset root")
        root, result_types = self.operation(r, 0, 0)
        r.finish()
        require(root.name == "serialization.asset" and not result_types and not root.operands
                and len(root.regions) == 1 and not root.regions[0].args, "unsupported AICode asset root")
        self.graphs = root.regions[0].ops
        self.used_resources = {}
        self.census = Counter()
        self.inline = {}

    def operation(self, r, current, depth):
        require(depth < 32, "excessive MLIR region nesting")
        name, mask, location = r.integer(), r.byte(), r.integer()
        require(not mask & ~0x56 and location < len(self.attrs), "unsupported MLIR operation flags")
        props = self.props[r.integer()] if mask & 64 else ()
        types = r.integers(r.integer()) if mask & 2 else []
        require(all(i < len(self.types) for i in types), "invalid MLIR result type")
        operands = r.integers(r.integer()) if mask & 4 else []
        require(all(i < current for i in operands), "unresolved MLIR SSA operand")
        regions = []
        if mask & 16:
            require(r.integer() == 3 and r.byte() == 4, "unsupported MLIR region layout")
            regions.append(self.block(r.sub(r.integer()), depth + 1))
        return Op(self.names[name], props, operands, list(range(current, current + len(types))), regions), types

    def block(self, r, depth):
        blocks, count, header = r.integers(3)
        require(blocks == 1, "unsupported MLIR multi-block region")
        args = []
        if header & 1:
            for _ in range(r.integer()):
                type_loc, loc = r.integers(2)
                require(type_loc & 1 and loc < len(self.attrs) and type_loc >> 1 < len(self.types),
                        "invalid MLIR block argument")
                args.append(type_loc >> 1)
            require(r.byte() == 0, "unsupported MLIR block argument properties")
        types, ops = list(args), []
        for _ in range(header >> 1):
            op, result_types = self.operation(r, len(types), depth)
            ops.append(op)
            types.extend(result_types)
        require(len(types) == count, "MLIR SSA value count mismatch")
        r.finish()
        return Block(args, types, ops)

    def tensor(self, typ):
        r = Cursor(self.types[typ])
        require(r.integer() == 2, "expected AICode ranked tensor")
        dims = r.integers(r.integer())
        # Signed zig-zag dimensions. ShapedType's dynamic sentinel is INT64_MIN.
        shape = tuple(-(n // 2) - 1 if n & 1 else n // 2 for n in dims)
        element = Cursor(self.types[r.integer()])
        r.finish()
        dtype = element.integer()
        element.finish()
        return shape, dtype

    def string_attr(self, index):
        r = Cursor(self.attrs[index])
        require(r.integer() == 1, "expected AICode string attribute")
        name = self.strings[r.integer()]
        r.finish()
        return name

    def constant(self, op, block):
        require(len(op.results) == len(op.properties) == 1 and not op.operands and not op.regions,
                "invalid AICode constant")
        shape, dtype = self.tensor(block.types[op.results[0]])
        require(dtype in DTYPES and all(d >= 0 for d in shape), f"unknown or dynamic constant tensor type {shape}, {dtype}")
        label, width = DTYPES[dtype]
        size = (prod(shape) * width + 7) // 8
        index = op.properties[0]
        r = Cursor(self.attrs[index])
        tag = r.integer()
        if tag == 7:  # DenseResourceElements, type supplied by constant result
            resource = r.integer()
            name, actual = self.resources[resource]
            require(actual == size, f"resource {name} has {actual} bytes, expected {size}")
            key = (shape, dtype)
            require(self.used_resources.setdefault(resource, key) == key, "resource has inconsistent tensor types")
            r.finish()
            return shape, dtype, resource, None
        require(tag == 6, "unsupported AICode constant encoding")
        splat, length = r.byte(), r.integer()
        require(splat in (0, 1) and length == (max(1, width // 8) if splat else size),
                "invalid AICode inline constant size")
        raw = r.take(length)
        r.finish()
        # One attribute is one physical payload, even when result types differ.
        # Attribute the shared payload to the widest observed element type.
        previous = self.inline.get(index)
        if previous is None or width > DTYPES[previous[0]][1]:
            self.inline[index] = (dtype, () if splat else shape)
        return shape, dtype, None, (bool(splat), raw)

    def constants(self, block):
        out = {}
        for op in block.ops:
            if op.name == CONST:
                out[op.results[0]] = self.constant(op, block)
            for region in op.regions:
                nested = self.constants(region)
                self.check_matrix_operands(region, set())
                require(all(c[1] not in (20, 21) and prod(c[0]) < MIN_WEIGHTS
                            for c in nested.values()),
                        "unattributed nested weight constant")
        return out

    def check_matrix_operands(self, block, projections):
        # Track constants through storage/layout conversions. Runtime activations
        # (including the result of a token gather or a counted matmul) are not
        # constant operands of later attention products.
        derived = set()
        for op in block.ops:
            name = op.name.lower()
            if "matmul" in name or "linear" in name:
                for value in op.operands:
                    require(value not in derived or
                            (len(op.results) == 1 and (op.results[0], value) in projections),
                            "unattributed constant matrix operand")
            if op.name == CONST or (op.operands and op.operands[0] in derived and
                    (op.name == QUANT or any(t in name for t in
                     ("reshape", "transpose", "dequant", "cast", "broadcast", "expand_dims", "squeeze")))):
                derived.update(op.results)

    def weights(self, block, constants, main):
        require(len(block.args) == 4 and block.ops[-1].name == OUTPUT and
                len(block.ops[-1].operands) == (3 if main else 2), "missing decoder inputs or output")
        for t in block.args[:2]:
            shape, dtype = self.tensor(t)
            require(len(shape) == 2 and shape[0] == 1 and dtype == 18, "unexpected decoder input type")
        logits = block.ops[-1].operands[-1] if main else None
        owners = {v: op for op in block.ops for v in op.results}
        consumers = defaultdict(list)
        for op in block.ops:
            for slot, value in enumerate(op.operands):
                consumers[value].append((op, slot))
        rows, assigned, lookup, offsets = [], set(), None, set()
        projections = set()
        for index, op in enumerate(block.ops):
            if op.name != QUANT:
                continue
            require(len(op.operands) == 4 and len(op.results) == 1 and not op.regions and not op.properties,
                    "unsupported blockwise shift-scale parameters")
            w, s, z, b = op.operands
            shape, dtype, codes, _ = constants[w]
            scales, scale_type, scale_resource, _ = constants[s]
            require(dtype in (20, 21) and codes is not None and scale_resource is not None and
                    len(shape) == len(scales) == 2 and min(shape + scales) > 0 and
                    shape[0] == scales[0] and shape[1] % scales[1] == 0 and
                    scale_type == 7 and self.tensor(block.types[op.results[0]]) == (shape, 7),
                    "invalid blockwise weight or scale tensor")
            group = shape[1] // scales[1]
            offset_bits, offset_attrs = 0, {}
            for operand, expected_type in ((z, dtype), (b, 7)):
                offset_shape, offset_type, resource, inline = constants[operand]
                require(offset_shape == scales and offset_type == expected_type and resource is None and
                        inline is not None and inline[0] and not any(inline[1]), "nonzero or nonuniform block offset")
                attr = owners[operand].properties[0]
                offset_attrs[attr] = len(inline[1]) * 8
                if attr not in offsets:
                    offset_bits += len(inline[1]) * 8
                    offsets.add(attr)
            for operand in (w, s, z, b):
                expected_slot = op.operands.index(operand)
                require(all(o.name == QUANT and slot == expected_slot for o, slot in consumers[operand]),
                        "ambiguous weight or metadata consumer")
            assigned.update(op.operands)
            uses = consumers[op.results[0]]
            gather = [(o, slot) for o, slot in uses if o.name == "primitive.gather_nd_v1"]
            transpose = [(o, slot) for o, slot in uses if o.name == "primitive.transpose_v1"]
            require(len(uses) == len(gather) + len(transpose) and len(gather) <= 1 and len(transpose) <= 1,
                    "ambiguous blockwise weight consumer")
            if gather:
                gather_op, slot = gather[0]
                ids = owners[gather_op.operands[1]]
                require(lookup is None and slot == 0 and len(gather_op.results) == 1 and
                        ids.name == "primitive.expand_dims_v1" and ids.operands[0] == 0,
                        "missing or ambiguous token lookup")
                lookup = gather_op.results[0]
            projection = None
            if transpose:
                tr, slot = transpose[0]
                require(slot == 0 and len(tr.operands) == 2 and len(tr.results) == 1 and
                        self.tensor(block.types[tr.results[0]]) == (shape[::-1], 7) and
                        constants[tr.operands[1]] == ((2,), 24, None, (False, b"\x01\0\0\0\0\0\0\0")),
                        "invalid projection transpose")
                products = consumers[tr.results[0]]
                require(len(products) == 1 and products[0][1] == 1 and products[0][0].name == MATMUL,
                        "missing projection matmul")
                projection = products[0][0]
                projections.add((projection.results[0], tr.results[0]))
                require(len(projection.results) == 1 and
                        self.tensor(block.types[projection.results[0]])[0][-1] == shape[0] and
                        self.tensor(block.types[projection.operands[0]])[0][-1] == shape[1],
                        "projection feature dimensions disagree")
            if gather:
                require((projection is not None) == main and (not main or projection.results == [logits]),
                        "missing tied logits head")
                role = "embedding"
            else:
                require(projection is not None and projection.results != [logits], "missing projection or separate head")
                if len(rows) == 1:
                    norm = owners[projection.operands[0]]
                    require(norm.name == "dataflow.invoke_v1" and norm.operands[0] == lookup,
                            "token lookup does not feed first decoder projection")
                role = "body"
            rows.append(dict(role=role, shape=shape, width=DTYPES[dtype][1], group=group,
                             storage=self.resources[codes][0], metadata=self.resources[scale_resource][0],
                             offset_attrs=offset_attrs,
                             code_bits=self.resources[codes][1] * 8,
                             metadata_bits=self.resources[scale_resource][1] * 8 + offset_bits,
                             evidence=f"{'main' if main else 'prefill'}[{index}]",
                             consumer="gather_nd + logits matmul" if gather else "matmul"))
        for v, (shape, dtype, resource, _) in constants.items():
            if v not in assigned:
                require(dtype not in (20, 21) and prod(shape) < MIN_WEIGHTS,
                        "unattributed decoder constant")
        self.check_matrix_operands(block, projections)
        require(lookup is not None, "missing token lookup")
        # The state handles declare the layer count, KV head count and head dimension.
        cache = []
        for t in block.args[2:]:
            r = Cursor(self.types[t])
            require(r.integer() == 31, "unsupported decoder cache handle")
            shape, dtype = self.tensor(r.integer())
            r.finish()
            require(len(shape) == 5 and min(shape) > 0 and shape[1] == 1 and dtype == 7,
                    "unsupported decoder cache tensor")
            cache.append(shape)
        require(cache[0] == cache[1] and sum(o.name == "dataflow.write_handle_v1" for o in block.ops) == 2 * cache[0][0],
                "incomplete decoder cache inventory")
        return rows, cache[0]

    def inventory(self, vocab=None):
        graphs = {}
        for op in self.graphs:
            require(op.name == GRAPH and len(op.regions) == 1 and len(op.properties) == 9,
                    "unsupported AICode graph")
            name = self.string_attr(op.properties[5])
            require(name not in graphs, "duplicate AICode graph")
            block = op.regions[0]
            constants = self.constants(block)
            if name in ("main", "prefill"):
                graphs[name] = self.weights(block, constants, name == "main")
            else:
                require(all(c[1] not in (20, 21) and prod(c[0]) < MIN_WEIGHTS
                            for c in constants.values()), "weight in auxiliary graph")
                self.check_matrix_operands(block, set())
                graphs[name] = None
        require(graphs.get("main") and graphs.get("prefill"), "missing main or prefill graph")
        require(self.used_resources.keys() == set(range(len(self.resources))), "unreferenced AICode resources")
        main, cache = graphs["main"]
        prefill, prefill_cache = graphs["prefill"]
        require(cache == prefill_cache, "prefill cache differs")
        check_inventory(main, prefill, vocab, cache)
        charged = {attr for row in main for attr in row["offset_attrs"]}
        for row, other in zip(main, prefill):
            for attr, bits in other["offset_attrs"].items():
                if attr not in charged:
                    row["metadata_bits"] += bits
                    charged.add(attr)
        for row in main:
            del row["offset_attrs"]
        for shape, dtype in self.used_resources.values():
            self.census[DTYPES[dtype][0]] += prod(shape)
        # Count inline payload elements at their physical size (a splat stores one element).
        for dtype, shape in self.inline.values():
            self.census[DTYPES[dtype][0]] += prod(shape)
        return main, dict(self.census)


def check_inventory(main, prefill, vocab, cache):
    require(len(main) >= 6 and main[0]["role"] == "embedding" and all(r["role"] == "body" for r in main[1:]),
            "incomplete decoder inventory")
    table_rows, hidden = main[0]["shape"]
    require(vocab is None or vocab == table_rows, "embedding vocabulary differs from manifest")
    layer = [r["shape"] for r in main[1:6]]
    fused, query, ff = layer[0][0], layer[1][1], layer[2][0]
    layers, _, kv_heads, _, head_dim = cache
    require(query % head_dim == 0 and fused == query + 2 * kv_heads * head_dim and
            layer == [(fused, hidden), (hidden, query), (ff, hidden), (ff, hidden), (hidden, ff)] and
            [r["shape"] for r in main[1:]] == layer * layers,
            "incomplete or ambiguous decoder layer inventory")
    identity = lambda row: tuple(row[k] for k in ("role", "shape", "width", "group", "storage", "metadata"))
    require([identity(r) for r in prefill] == [identity(r) for r in main[:-4]], "prefill weights differ")
    require(len({r[k] for r in main for k in ("storage", "metadata")}) == 2 * len(main), "aliased decoder resources")


def read(path, vocab=None):
    try:
        with path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return Bytecode(data).inventory(vocab)
    except (IndexError, KeyError, UnicodeError, OSError, TypeError, RecursionError) as exc:
        raise ValueError(f"Core AI: malformed or unsupported bytecode ({exc})") from exc
