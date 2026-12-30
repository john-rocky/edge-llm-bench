"""Read the AICode dialect v2 in Core AI's MLIR bytecode v6 source assets.

Only the types, operations and constants a count of the stored weights needs are decoded; model_bits.py counts them.
MLIR sections, attribute/type offsets, properties, and SSA value IDs are read
from the file. Resource payloads are skipped by length (no model-sized allocations).
"""
from collections import namedtuple
from dataclasses import dataclass
from math import prod
import mmap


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


# AICode v2 scalar type ID (a dialect bytecode ID, not a builtin MLIR one): bits per element. Float32, Float16, Int32, Int8, Int4,
# UInt64, UInt32; UInt16, UInt8, UInt4 and UInt6 in assets with lookup tables.
DTYPES = {6: 32, 7: 16, 18: 32, 20: 8, 21: 4, 23: 64, 24: 32, 19: 16, 26: 8, 27: 4, 36: 6}
Constant = namedtuple("Constant", "key shape dtype bytes")
HANDLE = 31  # AICode type ID of a handle: a tensor that stays between two calls of a graph, such as a cache
# constants: {value: Constant}; nested: those of the ops' own bodies; states: the shapes of the graph's handles, an open dimension below 0
Graph = namedtuple("Graph", "name ops constants nested states")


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

    def tensor(self, typ, *, allow_layout=True):
        r = Cursor(self.types[typ])
        kind = r.integer()
        require(kind in (2, 3), "expected AICode ranked tensor")
        dims = r.integers(r.integer())
        # Signed zig-zag dimensions. ShapedType's dynamic sentinel is INT64_MIN.
        shape = tuple(-(n // 2) - 1 if n & 1 else n // 2 for n in dims)
        element = Cursor(self.types[r.integer()])
        if kind == 3:
            require(allow_layout, "unsupported AICode tensor layout on a constant")
            require(r.integer() < len(self.attrs), "invalid AICode tensor layout")
        r.finish()
        dtype = element.integer()
        element.finish()
        return shape, dtype

    def constant(self, op, types):
        """One stored constant; its key names the bytes: a resource by name, bytes in the graph by attribute and shape."""
        require(len(op.results) == len(op.properties) == 1 and not op.operands, "invalid AICode constant")
        # The byte count assumes tightly packed elements.
        shape, dtype = self.tensor(types[op.results[0]], allow_layout=False)
        require(dtype in DTYPES and all(d >= 0 for d in shape), f"constant of unknown type {dtype} or shape {shape}")
        width, index = DTYPES[dtype], op.properties[0]
        size = (prod(shape) * width + 7) // 8
        r = Cursor(self.attrs[index])
        tag = r.integer()
        if tag == 7:  # DenseResourceElements: the bytes are a resource of the file
            name, actual = self.resources[r.integer()]
            require(actual == size, f"resource {name} has {actual} bytes, expected {size}")
            return Constant(name, shape, dtype, size)
        require(tag == 6, "unsupported AICode constant encoding")
        splat, length = r.byte(), r.integer()
        require(length == (max(1, width // 8) if splat else size) and length == r.remaining(), "invalid AICode inline constant size")
        return Constant((index, shape), shape, dtype, length)

    def graph(self, op):
        require(op.name == "dataflow.graph_v1" and len(op.regions) == 1 and len(op.properties) == 9, "unsupported AICode graph")
        r, block = Cursor(self.attrs[op.properties[5]]), op.regions[0]
        require(r.integer() == 1, "expected AICode string attribute")
        nested, bodies = [], [b for o in block.ops for b in o.regions]
        while bodies:  # how an operation breaks down into simpler ones: a body of its own, which sees no value outside it
            body = bodies.pop()
            nested += self.constants(body).values()
            bodies += [b for o in body.ops for b in o.regions]
        handles = [h for t in block.args if (h := Cursor(self.types[t])).integer() == HANDLE]
        return Graph(self.strings[r.integer()], block.ops, self.constants(block), nested, [self.tensor(h.integer())[0] for h in handles])

    def constants(self, block):
        return {o.results[0]: self.constant(o, block.types) for o in block.ops if o.name == "primitive.constant_v1"}


def read(source):
    """([Graph], {resource: bytes}) of a path, or of a part of a file that is read like bytes. Where that part comes over a network, a
    failure of the network stays one: it says nothing about the file."""
    try:
        if not hasattr(source, "open"):
            code = Bytecode(source)
            return [code.graph(op) for op in code.graphs], dict(code.resources)
        with source.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return read(data)
    except (IndexError, KeyError, UnicodeError, OSError, TypeError, RecursionError) as exc:
        if isinstance(exc, OSError) and not hasattr(source, "open"):
            raise
        raise ValueError(f"Core AI: malformed or unsupported bytecode ({exc})") from exc
