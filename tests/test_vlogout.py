import os
import tempfile
import unittest

from sasic.clock import build_clock, clock_spec, layout
from sasic.defout import design_nets, placed_def
from sasic.fabric import build_fabric
from sasic.netlist import load_netlist
from sasic.pins import plan
from sasic.place import PlacementError, constructive
from sasic.repair import buffer_nets
from sasic.tile import load_tile
from sasic.vlogout import identifier, placed_verilog

from test_cli import sasic
from test_netlist import P, module, random_design, save
from test_tile import NAND2


def read_back(text):
    """the netlist written, read by the reader that reads a design's"""
    return load_netlist(save(text, "placed.v"))


def joins(nets):
    """what each net joins, whatever it is called"""
    return {frozenset(terms) for terms in nets.values()}


class VerilogOutTest(unittest.TestCase):
    def setUp(self):
        self.f = build_fabric(load_tile(NAND2), 3, 3)
        self.pins = plan(self.f.die_w, self.f.die_h)

    def test_a_name_is_plain_or_escaped(self):
        self.assertEqual(identifier("n_12"), "n_12")
        self.assertEqual(identifier("T0Y0__R0_T0"), "T0Y0__R0_T0")
        self.assertEqual(identifier("$g$40"), "\\$g$40 ")
        self.assertEqual(identifier("count[3]"), "\\count[3] ")
        self.assertEqual(identifier("u1.u2/q"), "\\u1.u2/q ")
        self.assertEqual(identifier("wire"), "\\wire ")
        for bad in ("", "a b"):
            with self.assertRaisesRegex(PlacementError, "cannot be written in Verilog"):
                identifier(bad)

    def test_the_netlist_of_a_placed_design(self):
        n = load_netlist(random_design(40, flops=3))
        pl = constructive(self.f, self.pins, n)
        text = placed_verilog(self.f, self.pins, n, pl)
        lines = text.splitlines()
        self.assertEqual(lines[:4], ["// sasic_top on nand2_11x66_3x3: 1305 cells, 47 of them the design's",
                                     "module sasic_top (", "  clk,", "  rst_n,"])
        self.assertEqual(lines[-1], "endmodule")
        self.assertIn("  input clk;", lines)
        self.assertIn("  output oeb_39;", lines)
        back = read_back(text)
        self.assertEqual(back.name, "sasic_top")
        # the fabric's pins are its ports, whether the design has them or not
        self.assertEqual(back.ports, {p.name: p.direction for p in self.pins})
        # every cell of the fabric, the design's under their own names
        slot_inst = {slot: inst for inst, slot in pl.items()}
        self.assertEqual(back.cells, {slot_inst.get(c.name, c.name): c.type for c in self.f.cells.values()})
        self.assertEqual({i: t for i, t in back.cells.items() if i in n.cells}, n.cells)
        # the design's nets, and a net of its own for each pin the design has no port for
        spare = {frozenset([(None, p.name)]) for p in self.pins if p.name not in n.ports}
        self.assertEqual(joins(back.nets), joins(n.nets) | spare)
        # a cell the design does not use is connected to nothing
        c = next(c for c in self.f.cells.values() if c.name not in slot_inst and c.role == "logic")
        self.assertIn(f"  {c.type} {c.name} ();", lines)

    def test_it_is_the_netlist_of_the_def(self):
        n = load_netlist(random_design(60, flops=30))
        pl = constructive(self.f, self.pins, n)
        spec = clock_spec(self.pins, fanout=4)
        tree = build_clock(layout(self.f, self.pins), n, pl, spec)
        repair, _ = buffer_nets(self.f, self.pins, n, pl, 8)
        for kw in ({}, {"clock": (spec, tree)}, {"repair": repair}, {"tie": True},
                   {"clock": (spec, tree), "repair": repair, "tie": True}):
            back = read_back(placed_verilog(self.f, self.pins, n, pl, **kw))
            nets = design_nets(self.f, n, pl, kw.get("clock"), kw.get("repair"), kw.get("tie", False))
            spare = {frozenset([(None, p.name)]) for p in self.pins if p.name not in n.ports}
            self.assertEqual(joins(back.nets), joins(nets) | spare, kw)
            # the same components as the DEF: one instance to a COMPONENTS line
            text = placed_def(self.f, self.pins, n, pl, kw.get("clock"), kw.get("repair"), kw.get("tie", False))
            start = text.index("COMPONENTS ")
            comps = {line.split()[1]: line.split()[2]
                     for line in text[start:text.index("END COMPONENTS")].splitlines()[1:]}
            self.assertEqual(back.cells, comps, kw)
        # with ties no input of a cell is left open
        tied = read_back(placed_verilog(self.f, self.pins, n, pl, tie=True))
        driven = {t for terms in tied.nets.values() for t in terms}
        self.assertTrue(all((inst, "A") in driven for inst, typ in tied.cells.items() if typ == P + "nand2_2"))

    def test_names_that_are_not_plain_identifiers(self):
        design = save({"modules": {"sasic_top": module(
            ports=[("clk", "input", [2]), ("in_0", "input", [3]), ("out_0", "output", [5])],
            cells=[("u1.a[3]", P + "inv_2", {"A": [3], "Y": [4]}), ("u1/b", P + "inv_2", {"A": [4], "Y": [5]})],
            wires=[("count[3]", [4], False)])}})
        n = load_netlist(design)
        pl = constructive(self.f, self.pins, n)
        text = placed_verilog(self.f, self.pins, n, pl)
        self.assertIn("  wire \\count[3] ;", text.splitlines())
        self.assertIn(f"  {P}inv_2 \\u1.a[3]  (.A(in_0), .Y(\\count[3] ));", text.splitlines())
        back = read_back(text)
        self.assertEqual(back.cells["u1.a[3]"], P + "inv_2")
        self.assertEqual(back.nets["count[3]"], [("u1.a[3]", "Y"), ("u1/b", "A")])

    def test_two_ports_on_one_net_are_joined(self):
        design = save({"modules": {"sasic_top": module(
            ports=[("in_0", "input", [2]), ("out_0", "output", [2]), ("out_1", "output", [3])],
            cells=[("u1", P + "inv_2", {"A": [2], "Y": [3]})])}})
        n = load_netlist(design)
        pl = constructive(self.f, self.pins, n)
        text = placed_verilog(self.f, self.pins, n, pl)
        self.assertIn("  assign out_0 = in_0;", text.splitlines())
        back = read_back(text)
        self.assertEqual(sorted(back.nets["in_0"], key=str), sorted([(None, "in_0"), (None, "out_0"), ("u1", "A")], key=str))

    def test_def_writes_it(self):
        design = random_design(60, flops=5)
        tile = "fabric/nand2_11x66.yaml"
        with tempfile.TemporaryDirectory() as d:
            placement, out_def, out_v = (os.path.join(d, x) for x in ("p.json", "p.def", "p.v"))
            sasic("place", tile, design, "--cols", "3", "--rows", "3", "--effort", "20", "-o", placement)
            rc, out, err = sasic("def", tile, design, placement, "--tie", "-o", out_def, "--verilog", out_v)
            self.assertEqual((rc, err), (0, ""))
            self.assertTrue(out.endswith(f" -> {out_def}, its netlist -> {out_v}\n"), out)
            n = load_netlist(design)
            from sasic.place import read_placement
            f, _, pl = read_placement(placement, load_tile(NAND2), n)
            pins = plan(f.die_w, f.die_h)
            with open(out_v) as fh:
                self.assertEqual(fh.read(), placed_verilog(f, pins, n, pl, tie=True))
            # without the option nothing but the DEF is written
            os.remove(out_v)
            rc, out, err = sasic("def", tile, design, placement, "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertFalse(os.path.exists(out_v))
            self.assertTrue(out.endswith(f" -> {out_def}\n"))


if __name__ == "__main__":
    unittest.main()
