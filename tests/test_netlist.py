import json
import os
import random
import tempfile
import unittest

from sasic.netlist import NetlistError, load_netlist

P = "sky130_fd_sc_hd__"
PINS = {"nand2_2": (("A", "B"), "Y"), "inv_2": (("A",), "Y"), "buf_2": (("A",), "X"), "dfbbp_1": (("D",), "Q")}


def save(doc, name="design.json"):
    path = os.path.join(tempfile.mkdtemp(), name)
    with open(path, "w") as f:
        json.dump(doc, f) if isinstance(doc, dict) else f.write(doc)
    return path


def module(ports=(), cells=(), wires=(), top=True):
    """A module as Yosys writes it: ports (name, direction, bits), cells (name, type, {pin: bits}) and
    wires (name, bits, hidden)."""
    return {"attributes": {"top": "00000000000000000000000000000001"} if top else {},
            "ports": {n: {"direction": d, "bits": bits} for n, d, bits in ports},
            "cells": {n: {"type": t, "connections": c} for n, t, c in cells},
            "netnames": {n: {"bits": bits, "hide_name": int(hidden)} for n, bits, hidden in wires}}


def random_design(gates, flops=0, inputs=4, outputs=4, seed=0):
    """A synthesized-looking design as a Yosys JSON file: ``gates`` nand2 and inv cells and ``flops`` flip-flops,
    each fed by earlier cells or by the inputs in_0.., the last cells driving out_0.."""
    rng = random.Random(seed)
    ports = [("clk", "input", [2]), ("rst_n", "input", [3])]
    ports += [(f"in_{i}", "input", [4 + i]) for i in range(inputs)]
    drivers = [4 + i for i in range(inputs)]
    bit = 4 + inputs
    cells = []
    for k in range(gates + flops):
        kind = "dfbbp_1" if k >= gates else rng.choice(("nand2_2", "nand2_2", "inv_2"))
        ins, out = PINS[kind]
        conn = {pin: [drivers[rng.randrange(max(0, len(drivers) - 12), len(drivers))]] for pin in ins}
        if kind == "dfbbp_1":
            conn.update(CLK=[2], RESET_B=[3])
        conn[out] = [bit]
        cells.append((f"$g${k}", P + kind, conn))
        drivers.append(bit)
        bit += 1
    for i in range(outputs):
        cells.append((f"$o${i}", P + "buf_2", {"A": [drivers[-1 - i]], "X": [bit]}))
        ports.append((f"out_{i}", "output", [bit]))
        bit += 1
    return save({"modules": {"sasic_top": module(ports, cells)}})


class NetlistTest(unittest.TestCase):
    def test_cells_ports_and_nets(self):
        n = load_netlist(save({"modules": {"m": module(
            ports=[("a", "input", [2]), ("y", "output", [5])],
            cells=[("u1", "inv", {"A": [2], "Y": [3]}), ("u2", "nand", {"A": [3], "B": [2], "Y": [5]})])}}))
        self.assertEqual(n.name, "m")
        self.assertEqual(n.cells, {"u1": "inv", "u2": "nand"})
        self.assertEqual(n.ports, {"a": "INPUT", "y": "OUTPUT"})
        self.assertEqual(n.nets, {"a": [(None, "a"), ("u1", "A"), ("u2", "B")],
                                  "y": [(None, "y"), ("u2", "Y")],
                                  "$net$3": [("u1", "Y"), ("u2", "A")]})

    def test_a_net_is_named_by_its_port_then_the_authors_wire_then_yosyss(self):
        n = load_netlist(save({"modules": {"m": module(
            ports=[("a", "input", [2])],
            cells=[("u1", "inv", {"A": [2], "Y": [3]}), ("u2", "inv", {"A": [3], "Y": [4]}),
                   ("u3", "inv", {"A": [4], "Y": [5]})],
            wires=[("$auto$1", [3], True), ("mid", [3], False), ("also_a", [2], False), ("$auto$2", [4], True)])}}))
        self.assertEqual(list(n.nets), ["a", "mid", "$auto$2", "$net$5"])

    def test_bits_of_buses_are_indexed(self):
        doc = {"modules": {"m": module(
            ports=[("d", "input", [2, 3])],
            cells=[("u", "c", {"A": [2], "B": [3], "Q": [4, 5]})],
            wires=[("q", [4, 5], False)])}}
        doc["modules"]["m"]["netnames"]["q"].update(offset=4, upto=1)
        n = load_netlist(save(doc))
        self.assertEqual(n.ports, {"d[0]": "INPUT", "d[1]": "INPUT"})
        self.assertEqual(n.nets, {"d[0]": [(None, "d[0]"), ("u", "A")], "d[1]": [(None, "d[1]"), ("u", "B")],
                                  "q[5]": [("u", "Q[0]")], "q[4]": [("u", "Q[1]")]})

    def test_two_ports_on_one_net(self):
        n = load_netlist(save({"modules": {"m": module(ports=[("a", "input", [2]), ("y", "output", [2])])}}))
        self.assertEqual(n.nets, {"a": [(None, "a"), (None, "y")]})

    def test_which_module(self):
        lib = module(top=False)
        two = {"modules": {"lib": lib, "x": module(cells=[("u", "c", {})], top=False),
                           "y": module(cells=[("u", "c", {})], top=False)}}
        path = save(two)
        self.assertEqual(load_netlist(path, "y").name, "y")
        with self.assertRaisesRegex(NetlistError, "cannot tell which module is the design, name one of lib, x, y$"):
            load_netlist(path)
        with self.assertRaisesRegex(NetlistError, "no module z, it has lib, x, y$"):
            load_netlist(path, "z")
        # the one Yosys marked, else the only one with cells
        two["modules"]["y"]["attributes"]["top"] = "00000000000000000000000000000001"
        self.assertEqual(load_netlist(save(two)).name, "y")
        self.assertEqual(load_netlist(save({"modules": {"lib": lib, "x": two["modules"]["x"]}})).name, "x")

    def test_constants_and_open_pins(self):
        n = load_netlist(save({"modules": {"m": module(cells=[("u", "inv", {"A": ["x"], "Y": [2]})])}}))
        self.assertEqual(n.nets, {"$net$2": [("u", "Y")]})
        path = save({"modules": {"m": module(cells=[("u", "inv", {"A": ["1"], "Y": [2]})])}})
        with self.assertRaisesRegex(NetlistError, f"^{path}: pin A of u is the constant 1; .*hilomap"):
            load_netlist(path)
        path = save({"modules": {"m": module(ports=[("y", "output", ["0"])])}})
        with self.assertRaisesRegex(NetlistError, f"^{path}: port y is the constant 0; "):
            load_netlist(path)

    def test_files_that_are_not_netlists(self):
        # Verilog is known by its file name (test_verilog.py); anything else has to be JSON
        path = save("module m; endmodule\n", "m.txt")
        with self.assertRaisesRegex(NetlistError, f"^{path}: not JSON"):
            load_netlist(path)
        path = save({"cells": {}})
        with self.assertRaisesRegex(NetlistError, f"^{path}: no modules, is this a Yosys JSON netlist"):
            load_netlist(path)

    def test_the_random_design_looks_synthesized(self):
        n = load_netlist(random_design(30, flops=4))
        self.assertEqual(len(n.cells), 38)
        self.assertEqual(len(n.nets["clk"]), 5)
        self.assertEqual(n.ports["out_3"], "OUTPUT")


if __name__ == "__main__":
    unittest.main()
