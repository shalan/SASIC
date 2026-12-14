import os
import re
import tempfile
import unittest
from dataclasses import replace

from sasic.clock import build_clock, clock_spec, layout, split_net, trunk_nets
from sasic.defout import design_nets, placed_def, tree_def
from sasic.draw import placement_svg
from sasic.fabric import build_fabric
from sasic.netlist import load_netlist
from sasic.pins import plan as pin_plan
from sasic.place import constructive
from sasic.tile import load_tile
from sasic.treewires import Wires, WiresError, geometry, read_wires, routed_tree, shapes, unrouted, wires_def
from sasic.vlogout import placed_verilog, tree_verilog

from test_netlist import random_design
from test_tile import HERE, NAND2

NAND2H = os.path.join(HERE, "..", "fabric", "nand2h_11x66.yaml")


def fake_route(text: str) -> str:
    """A stand-in for a router: every net of a DEF sasic wrote that joins two things or more, and has no wires
    yet, gets one wire of 1.5 um with a via, at a place of its own."""
    out, inside, k = [], False, 0
    for line in text.splitlines():
        if line.startswith("NETS "):
            inside = True
        elif line == "END NETS":
            inside = False
        elif inside and line.startswith("- ") and line.endswith(" ;") and line.count("(") >= 2:
            k += 1
            x = 1000 * k
            line = (line[:-2] + f"\n  + ROUTED met1 ( {x} 2000 ) ( * 3000 ) M1M2_PR\n"
                                f"    NEW met2 ( {x} 3000 ) ( {x + 500} * ) ;")
        out.append(line)
    return "\n".join(out) + "\n"


def statements(text: str) -> dict[str, str]:
    """the statement of each net of a DEF, by the net's name"""
    body = text[text.index("\nNETS "):text.index("\nEND NETS")]
    return {st.split()[1]: " ".join(st.split()) for st in body.split(";")[1:] if st.strip()}


class WiresTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = build_fabric(load_tile(NAND2H), 12, 12)
        cls.pins = pin_plan(cls.f.die_w, cls.f.die_h)
        cls.lay = layout(cls.f, cls.pins)
        cls.n = load_netlist(random_design(100, flops=40))
        cls.pl = constructive(cls.f, cls.pins, cls.n)
        cls.spec = clock_spec(cls.pins)
        cls.tree = build_clock(cls.lay, cls.n, cls.pl, cls.spec)
        cls.trunk = trunk_nets(cls.f, "clk")
        cls.routed = fake_route(tree_def(cls.f, cls.pins))
        cls.wires = routed_tree(cls.routed, cls.f, cls.pins)

    def test_the_nets_no_design_changes(self):
        p = self.f.clock_plan
        # one from the pin, and one from every buffer and gate that drives another cell of the tree
        self.assertEqual(len(self.trunk), 1 + len(p.buffers) + len(p.gates) - len(p.leaf))
        self.assertEqual(self.trunk["clk"][0], (None, "clk"))
        gate = next(g for g in p.gates if g.endswith("__R5_N2R_0"))
        self.assertEqual(self.trunk[f"clk_{gate}"], [(gate, "Y"), (gate.replace("N2R_0", "CB"), "A")])
        self.assertFalse(any(net.endswith("__R5_CB") for net in self.trunk))  # a leaf buffer's net is the design's
        # they are what a design's clock net is cut into, less the nets to the design's own cells
        cut = split_net(self.f, self.n, self.spec, self.tree)
        for net, terms in self.trunk.items():
            self.assertEqual(cut[net], terms)
        self.assertEqual({n for n in cut if n.startswith("clk")} - set(self.trunk),
                         {n for n in cut if n.endswith("__R5_CB")})
        # under another name, and clear of names that are taken
        other = trunk_nets(self.f, "clk", "ck", taken={f"ck_{gate}"})
        self.assertEqual(other["ck"], self.trunk["clk"])
        self.assertEqual(other[f"ck_{gate}_1"], self.trunk[f"clk_{gate}"])

    def test_the_fabric_for_the_router(self):
        text = tree_def(self.f, self.pins)
        nets = statements(text)
        for net, terms in self.trunk.items():
            self.assertIn(" + USE CLOCK", nets[net])
            for inst, pin in terms:
                self.assertIn(f"( PIN {pin} )" if inst is None else f"( {inst} {pin} )", nets[net])
        self.assertNotIn("+ FIXED met", text)
        self.assertNotIn("- clk ( PIN clk ) ;", text)
        self.assertEqual(int(re.search(r"\nNETS (\d+) ;", text).group(1)), len(nets))
        # every input is tied as in a design, the gates shut
        where = {t: net for net, st in nets.items() for t in re.findall(r"\( (\S+) (\S+) \)", st)}
        for g in self.f.clock_plan.gates:
            self.assertRegex(where[g, "B"], r"^tie_lo_")
            self.assertRegex(where[g, "A"], r"^clk")
        self.assertRegex(where["T3Y3__R0_N2L_1", "A"], r"^tie_")  # a cell that is no part of the tree
        # and the netlist is the DEF's
        v = tree_verilog(self.f, self.pins)
        self.assertIn(f"module {self.f.name} (", v)
        self.assertEqual(len(re.findall(r"^  wire ", v, re.M)), len(nets) - len(self.pins))
        # untied, there is nothing but the tree and the pins
        bare = statements(tree_def(self.f, self.pins, tie=False))
        self.assertEqual(len(bare), len(self.trunk) + len(self.pins) - 1)
        self.assertEqual(tree_def(self.f, self.pins, "top", tie=False).count("DESIGN top ;"), 1)
        with self.assertRaisesRegex(WiresError, "describes no clock tree of its own"):
            tree_def(build_fabric(load_tile(NAND2), 3, 3), pin_plan(self.f.die_w, self.f.die_h))

    def test_what_wiring_is_made_of(self):
        w = "met2 ( 100 200 0 ) ( * 900 ) ( 400 * ) M2M3_PR NEW met1 TAPER ( 5 5 ) RECT ( -70 -70 70 70 ) NEW met3 ( 0 0 ) VIRTUAL ( 50 0 ) ( 50 30 ) via_x N"
        self.assertEqual(list(shapes(w)), [
            ("seg", "met2", (100, 200), (100, 900)), ("seg", "met2", (100, 900), (400, 900)),
            ("via", "M2M3_PR", (400, 900), None), ("rect", "met1", (5, 5), (-70, -70, 70, 70)),
            ("seg", "met3", (50, 0), (50, 30)), ("via", "via_x", (50, 30), None)])
        one = Wires("clk", {frozenset({("a", "X")}): w})
        self.assertEqual((one.length(), one.vias(), one.routed), (700 + 300 + 30, 2, True))

    def test_the_same_metal_written_another_way_is_the_same(self):
        one = "met1 ( 0 0 ) ( 100 * ) ( * 50 ) M1M2_PR ( 300 50 ) NEW met1 ( 0 0 ) RECT ( -70 -70 70 70 )"
        # the corner cut into two paths, the long wire into two pieces, the wire after the via a path of its own
        two = ("met1 ( 100 0 ) ( 0 0 ) NEW met1 ( 100 0 ) ( 100 50 ) NEW met1 ( 100 50 ) M1M2_PR "
               "NEW met2 ( 100 50 ) ( 200 * ) NEW met2 ( 150 50 ) ( 300 50 ) NEW met1 ( 0 0 ) RECT ( -70 -70 70 70 )")
        self.assertEqual(geometry(one), geometry(two))
        self.assertIn((("met2", "h", 50), 100, 300), geometry(one)[0])
        for other in (one.replace("( 300 50 )", "( 310 50 )"), one.replace("M1M2_PR", "M1M2_PR_M"),
                      one.replace("RECT ( -70", "RECT ( -80"), one + " NEW met3 ( 0 0 ) ( 0 9 )"):
            self.assertNotEqual(geometry(one), geometry(other))
        a, b = frozenset({("x", "A")}), frozenset({("y", "A")})
        kept = Wires("clk", {a: one, b: one})
        self.assertEqual(kept.moved(Wires("clk", {a: two, b: one})), [])
        self.assertEqual(kept.moved(Wires("clk", {a: two, b: one + " NEW met3 ( 0 0 ) ( 0 9 )"})), [b])
        self.assertEqual(kept.moved(Wires("clk", {b: one})), [a])
        self.assertEqual(self.wires.moved(routed_tree(wires_def(self.f, self.pins, self.wires), self.f, self.pins)), [])

    def test_the_wires_out_of_a_routed_def(self):
        w = self.wires
        self.assertEqual((w.pin, len(w.routes), w.routed), ("clk", len(self.trunk), True))
        self.assertEqual((w.length(), w.vias()), (1500 * len(self.trunk), len(self.trunk)))
        self.assertFalse(unrouted(self.f, self.pins).routed)
        self.assertEqual(set(unrouted(self.f, self.pins).routes), set(w.routes))
        # the tie nets were routed too, and are no part of it
        self.assertGreater(self.routed.count("+ ROUTED"), 10 * len(self.trunk))
        text = wires_def(self.f, self.pins, w)
        self.assertEqual(text.count("+ ROUTED"), len(self.trunk))
        self.assertIn(f"# The clock tree of {self.f.name} as routed: {len(self.trunk)} nets, "
                      f"{1.5 * len(self.trunk):.1f} um of wire and {len(self.trunk)} vias.", text)
        self.assertEqual(routed_tree(text, self.f, self.pins), w)
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "wires.def")
            with open(path, "w") as fh:
                fh.write(text)
            self.assertEqual(read_wires(path, self.f, self.pins), w)
        # a net is known by what it joins: its name and the order of its pins are the DEF's own business
        gate = next(g for g in self.f.clock_plan.gates if g.endswith("__R5_N2R_0"))
        leaf = gate.replace("N2R_0", "CB")
        renamed = text.replace(f"- clk_{gate} ( {gate} Y ) ( {leaf} A )", f"- n42 ( {leaf} A ) ( {gate} Y )")
        self.assertNotEqual(renamed, text)
        self.assertEqual(routed_tree(renamed, self.f, self.pins), w)

    def test_wires_that_are_not_the_fabrics_are_refused(self):
        text = wires_def(self.f, self.pins, self.wires)
        other = build_fabric(load_tile(NAND2H), 12, 12, margin_sites=20)
        with self.assertRaisesRegex(WiresError, rf"w\.def: not a DEF of {other.name}, whose die is {other.die_w} by"):
            routed_tree(text, other, pin_plan(other.die_w, other.die_h), "w.def")
        with self.assertRaisesRegex(WiresError, "the net clk of the clock tree of .* has no wires"):
            routed_tree(tree_def(self.f, self.pins), self.f, self.pins)
        cut = re.sub(r"- clk_T6Y6__R0_CB .*?;\n", "", text, flags=re.S)
        with self.assertRaisesRegex(WiresError, r"1 of the \d+ nets of the clock tree of .* are not in it as the "
                                                r"fabric has them, the first clk_T6Y6__R0_CB \(joining "):
            routed_tree(cut, self.f, self.pins)
        own = text.replace("NETS ", "VIAS 1 ;\n- M1M2_PR + RECT met1 ( 0 0 ) ( 1 1 ) ;\nEND VIAS\nNETS ", 1)
        with self.assertRaisesRegex(WiresError, "has the via M1M2_PR, which is the DEF's own"):
            routed_tree(own, self.f, self.pins)
        with self.assertRaisesRegex(WiresError, "x.def: not a DEF with a NETS section"):
            routed_tree(text.replace("NETS", "NOTS"), self.f, self.pins, "x.def")

    def test_a_design_has_the_fabrics_wires(self):
        clock = (self.spec, self.tree)
        plain = placed_def(self.f, self.pins, self.n, self.pl, clock, tie=True)
        text = placed_def(self.f, self.pins, self.n, self.pl, clock, tie=True, wires=self.wires)
        self.assertEqual(text.count("+ FIXED met1"), len(self.trunk))
        # nothing else of the DEF changes, and the netlist does not change at all
        self.assertEqual(re.sub(r"\n  \+ FIXED [^;]*?(?= ;)", "", text), plain)
        self.assertEqual(placed_verilog(self.f, self.pins, self.n, self.pl, clock, tie=True, wires=self.wires),
                         placed_verilog(self.f, self.pins, self.n, self.pl, clock, tie=True))
        nets, there = statements(text), statements(wires_def(self.f, self.pins, self.wires))
        for net in self.trunk:
            self.assertEqual(nets[net].split("+ FIXED ")[1], there[net].split("+ ROUTED ")[1])
        leaf = next(n for n in nets if n.endswith("__R5_CB"))
        self.assertIn("+ USE CLOCK", nets[leaf])
        self.assertNotIn("FIXED", nets[leaf])

    def test_a_design_without_a_clock_has_them_too(self):
        n = load_netlist(random_design(30))
        pl = constructive(self.f, self.pins, n)
        self.assertEqual(n.nets["clk"], [(None, "clk")])  # a clock port with nothing on it
        # and the same design with no clock port at all
        portless = replace(n, ports={p: d for p, d in n.ports.items() if p != "clk"},
                           nets={net: t for net, t in n.nets.items() if net != "clk"})
        for n, clock in ((n, None), (n, (self.spec, build_clock(self.lay, n, pl, self.spec))), (portless, None)):
            nets = design_nets(self.f, n, pl, clock, tie=True, wires=self.wires)
            for net, terms in self.trunk.items():
                self.assertEqual(nets[net], terms)
            where = {t: net for net, terms in nets.items() for t in terms}
            for g in self.f.clock_plan.gates:  # the tree is whole, and every gate of it shut
                self.assertRegex(where[g, "A"], r"^clk")
                self.assertRegex(where[g, "B"], r"^tie_lo_")
            text = placed_def(self.f, self.pins, n, pl, clock, tie=True, wires=self.wires)
            self.assertEqual(text.count("+ FIXED met1"), len(self.trunk))
            self.assertNotIn("- clk ( PIN clk ) ;", text)
            self.assertEqual(int(re.search(r"\nNETS (\d+) ;", text).group(1)), len(statements(text)))
            v = placed_verilog(self.f, self.pins, n, pl, clock, tie=True, wires=self.wires)
            self.assertIn(".A(clk)", v)
        # without the wires such a design has no tree
        self.assertNotIn("USE CLOCK ;", placed_def(self.f, self.pins, n, pl, tie=True).split("\nNETS ")[1])

    def test_a_clock_that_is_not_in_the_fabrics_tree_is_refused(self):
        msg = (r"sasic_top does not have the fabric's clock tree as it is routed: no net joins .* has to go "
               r"through the fabric's tree")
        with self.assertRaisesRegex(WiresError, msg):  # not in a tree yet
            placed_def(self.f, self.pins, self.n, self.pl, wires=self.wires)
        built = build_clock(self.lay, self.n, self.pl, self.spec, own=False)
        with self.assertRaisesRegex(WiresError, msg):
            placed_def(self.f, self.pins, self.n, self.pl, (self.spec, built), wires=self.wires)
        with self.assertRaisesRegex(WiresError, msg):
            placed_verilog(self.f, self.pins, self.n, self.pl, (self.spec, built), wires=self.wires)

    def test_the_picture_has_the_wires(self):
        clock = (self.spec, self.tree)
        lines = placement_svg(self.f, self.pins, self.n, self.pl, clock)
        svg = placement_svg(self.f, self.pins, self.n, self.pl, clock, wires=self.wires)
        self.assertEqual(lines.count("<path "), 0)
        running, still = (re.search(rf'<path class="{cls}" d="([^"]*)"', svg).group(1) for cls in ("ct", "cst"))
        self.assertEqual(running.count("M") + still.count("M"), 2 * len(self.trunk))
        self.assertGreater(running.count("M"), 0)
        # the straight lines left are the ones from a leaf buffer to a cell on the clock
        self.assertEqual(svg.count("<line "), 40)
        self.assertGreater(lines.count("<line "), 40 + len(self.trunk))
        # with no clock in the design the wires are all still
        n = load_netlist(random_design(30))
        pl = constructive(self.f, self.pins, n)
        svg = placement_svg(self.f, self.pins, n, pl, wires=self.wires)
        self.assertEqual((svg.count('<path class="cst"'), svg.count('<path class="ct"')), (1, 0))


if __name__ == "__main__":
    unittest.main()
