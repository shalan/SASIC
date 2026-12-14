import os
import re
import tempfile
import unittest
from dataclasses import replace

from sasic.clock import (ClockError, Tree, build_clock, clock_sinks, clock_spec, fixed_nets, fixed_use, layout,
                         read_tree, split_net, write_tree)
from sasic.defout import design_nets, placed_def, tree_def
from sasic.draw import placement_svg
from sasic.fabric import build_fabric
from sasic.netlist import load_netlist
from sasic.pins import plan as pin_plan
from sasic.place import constructive
from sasic.tile import load_tile
from sasic.treewires import Wires, WiresError, geometry, read_wires, routed_tree, shapes, unrouted, wires_def
from sasic.vlogout import placed_verilog, tree_verilog

from test_netlist import P, module, random_design, save
from test_tile import HERE, NAND2
from tiles import unwired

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
        cls.f = build_fabric(load_tile(unwired()), 12, 12)
        cls.pins = pin_plan(cls.f.die_w, cls.f.die_h)
        cls.lay = layout(cls.f, cls.pins)
        cls.n = load_netlist(random_design(100, flops=40))
        cls.pl = constructive(cls.f, cls.pins, cls.n)
        cls.spec = clock_spec(cls.pins)
        cls.tree = build_clock(cls.lay, cls.n, cls.pl, cls.spec)
        cls.trunk = fixed_nets(cls.f, "clk")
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
        other = fixed_nets(self.f, "clk", "ck", taken={f"ck_{gate}"})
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
        other = build_fabric(load_tile(unwired()), 12, 12, margin_sites=20)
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


def clocked(*flops, gates=()):
    """A small design: flip-flops f0.., each given as the net on its clock input (2 is the clock pin's, 3 the
    reset's, 4 an input's), and NAND gates g0.., each as the nets on its two inputs."""
    cells, bit = [], 10
    for k, ck in enumerate(flops):
        cells.append((f"f{k}", P + "dfbbp_1", {"CLK": [ck], "D": [4], "RESET_B": [3], "Q": [bit]}))
        bit += 1
    for k, (a, b) in enumerate(gates):
        cells.append((f"g{k}", P + "nand2_2", {"A": [a], "B": [b], "Y": [bit]}))
        bit += 1
    ports = [("clk", "input", [2]), ("rst_n", "input", [3]), ("in_0", "input", [4]), ("out_0", "output", [bit - 1])]
    return load_netlist(save({"modules": {"sasic_top": module(ports, cells)}}))


class WiredTest(unittest.TestCase):
    """The tile as it is: the clock input of every flip-flop is on its tile's leaf buffer, in every design."""

    @classmethod
    def setUpClass(cls):
        cls.f = build_fabric(load_tile(NAND2H), 6, 6)
        cls.plan = cls.f.clock_plan
        cls.pins = pin_plan(cls.f.die_w, cls.f.die_h)
        cls.lay = layout(cls.f, cls.pins)
        cls.n = load_netlist(random_design(60, flops=20))
        cls.pl = constructive(cls.f, cls.pins, cls.n)
        cls.spec = clock_spec(cls.pins)
        cls.tree = build_clock(cls.lay, cls.n, cls.pl, cls.spec)
        cls.fixed = fixed_nets(cls.f, "clk")
        cls.wires = routed_tree(fake_route(tree_def(cls.f, cls.pins)), cls.f, cls.pins)
        cls.name_of = {slot: inst for inst, slot in cls.pl.items()}

    def test_the_tree_ends_at_the_flip_flops(self):
        p = self.plan
        self.assertEqual(len(p.loads), 36)
        self.assertEqual(len(p.wired), 8 * 36)
        for (x, y), leaf in p.leaf.items():
            loads = p.loads[leaf]
            self.assertEqual(len(loads), 8)
            for cell, pin in loads:
                c = self.f.cells[cell]
                self.assertEqual((c.tx, c.ty, c.type, pin), (x, y, "sky130_fd_sc_hd__dfbbp_1", "CLK"))
            self.assertEqual(self.fixed[f"clk_{leaf}"], [(leaf, "X")] + loads)
        # every buffer and every gate has its net now: nothing of the tree is left to a design
        self.assertEqual(len(self.fixed), 1 + len(p.buffers) + len(p.gates))
        self.assertEqual(set(self.wires.routes), {frozenset(t) for t in self.fixed.values()})
        # and the fabric a router is given has no clock input tied
        text = tree_def(self.f, self.pins)
        self.assertEqual(text.count(" CLK )"), 8 * 36)
        ties = [st for net, st in statements(text).items() if net.startswith("tie_")]
        self.assertTrue(ties)
        self.assertFalse(any(" CLK )" in st for st in ties))

    def test_a_design_on_it(self):
        clock = (self.spec, self.tree)
        nets = design_nets(self.f, self.n, self.pl, clock, tie=True)
        on = {(self.f.cells[self.pl[s]].tx, self.f.cells[self.pl[s]].ty) for s in clock_sinks(self.n, self.spec)}
        for (x, y), leaf in self.plan.leaf.items():
            # the eight flip-flops of the tile, under the design's names where it uses them
            self.assertEqual(nets[f"clk_{leaf}"],
                             [(leaf, "X")] + [(self.name_of.get(c, c), pin) for c, pin in self.plan.loads[leaf]])
        where = {t: net for net, terms in nets.items() for t in terms}
        for gate in self.plan.gates:
            c = self.f.cells[gate]
            if c.slot == "R5_N2R_0":
                self.assertRegex(where[gate, "B"], "^tie_hi_" if (c.tx, c.ty) in on else "^tie_lo_")
        use = fixed_use(self.f, self.tree)
        self.assertEqual((use["wired"], use["wired_on"], use["wired_used"]), (288, 8 * len(on), 20))
        self.assertLess(use["wired_used"], use["wired_on"])
        # the tree file names the design's cells alone, and is read back
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "clock.json")
            write_tree(path, self.n, self.spec, self.tree)
            spec, back = read_tree(path, self.lay, self.n, self.pl, self.pins)
            self.assertEqual(design_nets(self.f, self.n, self.pl, (spec, back), tie=True), nets)
        # the netlist says the same
        v = placed_verilog(self.f, self.pins, self.n, self.pl, clock, tie=True)
        leaf = self.plan.leaf[0, 0]
        self.assertEqual(v.count(f".CLK(clk_{leaf})"), 8)

    def test_a_design_has_the_fabrics_wires_to_its_flip_flops(self):
        clock = (self.spec, self.tree)
        plain = placed_def(self.f, self.pins, self.n, self.pl, clock, tie=True)
        text = placed_def(self.f, self.pins, self.n, self.pl, clock, tie=True, wires=self.wires)
        self.assertEqual(text.count("+ FIXED met1"), len(self.fixed))
        self.assertEqual(re.sub(r"\n  \+ FIXED [^;]*?(?= ;)", "", text), plain)
        # no net of the clock is left to a router
        self.assertEqual(text.count("+ USE CLOCK ;"), 0)
        self.assertEqual(plain.count("+ USE CLOCK ;"), len(self.fixed))
        # a routed design names its own cells on the leaf buffers' nets, and they are found by where they are
        routed = fake_route(text)
        self.assertIn("$g$", "".join(st for net, st in statements(routed).items() if net.endswith("__R5_CB")))
        back = routed_tree(routed, self.f, self.pins)
        self.assertEqual(self.wires.moved(back), [])
        self.assertEqual(back.routes, self.wires.routes)
        moved = routed.replace("+ FIXED met1 ( 5000 2000 )", "+ FIXED met1 ( 5000 2100 )")
        self.assertEqual(len(self.wires.moved(routed_tree(moved, self.f, self.pins))), 1)
        # a DEF whose cells are elsewhere does not have the tree
        cell = self.pl[next(s for s in clock_sinks(self.n, self.spec))]
        c = self.f.cells[cell]
        off = routed.replace(f"+ FIXED ( {c.llx} {c.lly} )", f"+ FIXED ( {c.llx + 460} {c.lly} )")
        with self.assertRaisesRegex(WiresError, r"1 of the \d+ nets of the clock tree of nand2h_11x66_6x6 are not in it"):
            routed_tree(off, self.f, self.pins)

    def test_a_design_without_a_clock_has_the_tree_whole(self):
        n = load_netlist(random_design(30))
        pl = constructive(self.f, self.pins, n)
        tree = build_clock(self.lay, n, pl, self.spec)
        self.assertEqual(tree.edges, [])
        for wires in (None, self.wires):
            nets = design_nets(self.f, n, pl, (self.spec, tree), tie=True, wires=wires)
            for net, terms in self.fixed.items():
                self.assertEqual(nets[net], terms)
            where = {t: net for net, terms in nets.items() for t in terms}
            for g in self.plan.gates:
                self.assertRegex(where[g, "B"], r"^tie_lo_")
            text = placed_def(self.f, self.pins, n, pl, (self.spec, tree), tie=True, wires=wires)
            self.assertEqual(sum("+ USE CLOCK" in st for st in statements(text).values()), len(self.fixed))
            self.assertEqual(int(re.search(r"\nNETS (\d+) ;", text).group(1)), len(statements(text)))

    def test_a_flip_flop_clocked_another_way_is_refused(self):
        def place(n):
            return n, constructive(self.f, self.pins, n)
        # by a gate's output, and by an input
        for n, pl in (place(clocked(2, 10 + 2, gates=[(4, 3)])), place(clocked(4, 2))):
            msg = (r"sasic_top cannot go on nand2h_11x66_6x6: f[01] has its clock input CLK on the net \S+, and on "
                   r"this fabric it is wired to the clock tree: every flip-flop is clocked by clk")
            with self.assertRaisesRegex(ClockError, msg):
                build_clock(self.lay, n, pl, self.spec)
            for kwargs in ({"wires": self.wires}, {"clock": (self.spec, Tree([("r", "root", None)], []))}):
                with self.assertRaisesRegex(ClockError, msg):
                    placed_def(self.f, self.pins, n, pl, tie=True, **kwargs)
        # the clock as data
        n, pl = place(clocked(2, gates=[(2, 4)]))
        with self.assertRaisesRegex(ClockError, r"g0 has its input A on the clock clk, and the fabric's clock tree "
                                                r"ends at the clock inputs of its flip-flops"):
            build_clock(self.lay, n, pl, self.spec)
        # and no tree is built for a design here
        with self.assertRaisesRegex(ClockError, r"nand2h_11x66\.yaml wires the clock inputs of its flip-flops to its "
                                                r"own clock tree \(clock_tree\.loads\): no other tree can be built"):
            build_clock(self.lay, self.n, self.pl, self.spec, own=False)
        # the same designs are fine on the tile without the wiring
        f = build_fabric(load_tile(unwired()), 6, 6)
        n, pl = clocked(2, 10 + 2, gates=[(4, 3), (2, 4)]), None
        pl = constructive(f, self.pins, n)
        tree = build_clock(layout(f, self.pins), n, pl, self.spec)
        self.assertEqual(sorted(ref for _, kind, ref in tree.nodes if kind == "sink"), ["f0", "g1"])

    def test_the_picture_has_no_straight_lines_left(self):
        clock = (self.spec, self.tree)
        svg = placement_svg(self.f, self.pins, self.n, self.pl, clock, wires=self.wires)
        self.assertEqual(svg.count("<line "), 0)
        running, still = (re.search(rf'<path class="{cls}" d="([^"]*)"', svg).group(1) for cls in ("ct", "cst"))
        self.assertEqual(running.count("M") + still.count("M"), 2 * len(self.fixed))
        self.assertGreater(placement_svg(self.f, self.pins, self.n, self.pl, clock).count("<line "), len(self.fixed))


if __name__ == "__main__":
    unittest.main()
