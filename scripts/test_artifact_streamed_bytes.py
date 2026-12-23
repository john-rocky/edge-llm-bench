#!/usr/bin/env python3
"""scripts/artifact_streamed_bytes.py: which table of a .litertlm a reply step only looks up (stand-in model, no file read)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import artifact_streamed_bytes as tool  # noqa: E402

LOOKUP, GATHER, DEQUANTIZE, FULLY_CONNECTED = 7, 36, 6, 9


class Schema:
    class BuiltinOperator:
        EMBEDDING_LOOKUP, GATHER, DEQUANTIZE = LOOKUP, GATHER, DEQUANTIZE


class Code:
    def __init__(self, code):
        self.code = code

    def BuiltinCode(self):
        return self.code

    def DeprecatedBuiltinCode(self):
        return 0


class Op:
    def __init__(self, code, inputs, output):
        self.code, self.inputs, self.output = code, inputs, output

    def OpcodeIndex(self):
        return self.code

    def InputsLength(self):
        return len(self.inputs)

    def Inputs(self, j):
        return self.inputs[j]

    def Outputs(self, j):
        return self.output


class Tensor:
    def __init__(self, external=0):
        self.external = external

    def Buffer(self):
        return 0

    def ExternalBuffer(self):
        return self.external


class Graph:
    def __init__(self, tensors, ops):
        self.tensors, self.ops = tensors, ops

    def TensorsLength(self):
        return len(self.tensors)

    def Tensors(self, k):
        return self.tensors[k]

    def OperatorsLength(self):
        return len(self.ops)

    def Operators(self, k):
        return self.ops[k]


class Model:
    codes = [LOOKUP, FULLY_CONNECTED]

    def __init__(self, graphs):
        self.graphs = graphs

    def OperatorCodesLength(self):
        return len(self.codes)

    def OperatorCodes(self, k):
        return Code(self.codes[k])

    def SubgraphsLength(self):
        return len(self.graphs)

    def Subgraphs(self, g):
        return self.graphs[g]


class LookupTables(unittest.TestCase):
    def test_a_table_the_output_layer_reads_in_another_graph_is_not_only_looked_up(self):
        # external buffers 1 and 2 are the same bytes under each graph's own id; 3 is a table of its own
        ext = {1: (0, 0, 100), 2: (0, 0, 100), 3: (0, 100, 100)}
        prefill = Graph([Tensor(1), Tensor(), Tensor(3)], [Op(0, [1, 0], 1), Op(0, [1, 2], 1)])
        decode = Graph([Tensor(2), Tensor()], [Op(1, [1, 0], 1)])
        self.assertEqual(tool.lookup_tables(Model([prefill, decode]), Schema, ext), {("ext", 0, 100)})


if __name__ == "__main__":
    unittest.main()
