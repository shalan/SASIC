import json
import os
import re
import tempfile
import unittest

from sasic.clock import (ClockError, Tree, build_clock, check_tree, clock_sinks, clock_spec, drives, enables,
                         fixed_tree, fixed_use, is_fabric_tree, layout, metrics, read_tree, running, split_net,
                         write_tree)
from sasic.defout import clock_nets, design_nets, placed_def
from sasic.draw import placement_svg
from sasic.fabric import build_fabric
from sasic.fixedclock import PIN, plan
from sasic.netlist import load_netlist
from sasic.pins import plan as pin_plan
from sasic.place import constructive
from sasic.tile import ClockTree, Gate, TileError, load_tile
from sasic.vlogout import placed_verilog

from test_netlist import random_design
from test_tile import HERE, NAND2, write
from tiles import unwired

NAND2H = os.path.join(HERE, "..", "fabric", "nand2h_11x66.yaml")


def depths(p):
    """how many cells of the tree are before each tile's leaf buffer, the buffer included"""
    parent = {x: d for d, loads in p.drives.items() for x in loads}
    out = set()
    for leaf in p.leaf.values():
        n = 0
        while leaf != PIN:
            leaf, n = parent[leaf], n + 1
        out.add(n)
    return out


class TileTest(unittest.TestCase):
    def test_the_tile_with_a_clock_tree(self):
        t = load_tile(NAND2H)
        self.assertEqual(t.problems(), [])
        flops = ("R0_DFR", "R1_DFL", "R3_DFL", "R3_DFR", "R7_DFL", "R7_DFR", "R10_DFL", "R10_DFR")
        self.assertEqual(t.clock_tree, ClockTree("R0_CB", "R5_CB", Gate("R5_N2R_0", "A", "B", "Y"),
                                                 Gate("R0_N2L_0", "A", "B", "Y"), 8, tuple((c, "CLK") for c in flops)))
        self.assertEqual({s.name for s in t.slots if s.type.endswith("dfbbp_1")}, set(flops))
        # without loads the leaf buffers drive what each design has on the clock
        self.assertEqual(load_tile(unwired()).clock_tree,
                         ClockTree("R0_CB", "R5_CB", Gate("R5_N2R_0", "A", "B", "Y"), Gate("R0_N2L_0", "A", "B", "Y"), 8))
        # the cells and their places are those of the tile it is made from
        self.assertEqual(t.slots, load_tile(NAND2).slots)
        self.assertIsNone(load_tile(NAND2).clock_tree)
        self.assertIsNone(plan(load_tile(NAND2), 4, 4))
        self.assertIsNone(build_fabric(load_tile(NAND2), 4, 4).clock_plan)

    def test_a_malformed_section_names_the_file_and_the_key(self):
        with open(NAND2H) as f:
            text = f.read()
        cases = [
            ("  trunk: R0_CB\n", "", r"small\.yaml: clock_tree\.trunk is missing"),
            ("trunk: R0_CB", "trunk: R0_XX", r"clock_tree\.trunk names R0_XX, which is not a cell of the tile"),
            ("leaf: R5_CB", "leaf: R5_A1", r"clock_tree\.leaf needs a clock cell with one input and one output, and "
                                           r"R5_A1 is a sky130_fd_sc_hd__and2_1"),
            ("leaf: R5_CB", "leaf: R0_CB", r"clock_tree gives one cell two jobs \(R0_CB\)"),
            ("cell: R5_N2R_0, clock: A", "cell: R5_N2R_0, clock: C",
             r"clock_tree\.leaf_gate\.cell needs a logic cell with the two inputs C and B and one output, and "
             r"R5_N2R_0 is a sky130_fd_sc_hd__nand2_2"),
            ("cell: R0_N2L_0", "cell: R5_N2R_0", r"clock_tree gives one cell two jobs \(R5_N2R_0\)"),
            ("cell: R0_N2L_0", "cell: R0_CB", r"clock_tree\.block_gate\.cell needs a logic cell"),
            ("block_gate: { cell: R0_N2L_0, clock: A, enable: B }", "block_gate: R0_N2L_0",
             r"clock_tree\.block_gate must be a mapping"),
            ("  block: 8", "  block: 1", r"clock_tree\.block must be a whole number of at least 2, not 1"),
            ("  block: 8", "  block: eight", r"clock_tree\.block must be a whole number, not 'eight'"),
            ("loads: { sky130_fd_sc_hd__dfbbp_1: CLK }", "loads: sky130_fd_sc_hd__dfbbp_1",
             r"clock_tree\.loads must be a mapping of cell types to their clock inputs"),
            ("loads: { sky130_fd_sc_hd__dfbbp_1: CLK }", "loads: { sky130_fd_sc_hd__dfbbp_1: CK }",
             r"clock_tree\.loads\.sky130_fd_sc_hd__dfbbp_1 needs a logic cell type of the tile and one of its inputs, "
             r"not 'CK'"),
            ("loads: { sky130_fd_sc_hd__dfbbp_1: CLK }", "loads: { sky130_fd_sc_hd__dfbbp_1: Q }",
             r"clock_tree\.loads\.sky130_fd_sc_hd__dfbbp_1 needs a logic cell type of the tile and one of its inputs"),
            ("loads: { sky130_fd_sc_hd__dfbbp_1: CLK }", "loads: { sky130_fd_sc_hd__clkbuf_4: A }",
             r"clock_tree\.loads\.sky130_fd_sc_hd__clkbuf_4 needs a logic cell type of the tile"),
            ("loads: { sky130_fd_sc_hd__dfbbp_1: CLK }", "loads: { sky130_fd_sc_hd__dfrtp_1: CLK }",
             r"clock_tree\.loads\.sky130_fd_sc_hd__dfrtp_1 needs a logic cell type of the tile"),
        ]
        for old, new, message in cases:
            self.assertEqual(text.count(old), 1, old)
            with self.assertRaisesRegex(TileError, message):
                load_tile(write(text.replace(old, new)))


class PlanTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tile = load_tile(NAND2H)

    def test_32_by_32_is_an_h_tree_from_the_middle(self):
        p = plan(self.tile, 32, 32)
        self.assertEqual((len(p.buffers), len(p.gates), len(p.leaf), p.levels), (1377, 1040, 1024, 12))
        # the pin, two repeaters up the middle column, the root, and left and right of it
        self.assertEqual(p.drives[PIN], ["T16Y0__R0_CB"])
        self.assertEqual(p.drives["T16Y0__R0_CB"], ["T16Y8__R0_CB"])
        self.assertEqual(p.drives["T16Y8__R0_CB"], ["T16Y16__R0_CB"])
        self.assertEqual(p.drives["T16Y16__R0_CB"], ["T8Y16__R0_CB", "T24Y16__R0_CB"])
        self.assertEqual(p.drives["T8Y16__R0_CB"], ["T8Y8__R0_CB", "T8Y24__R0_CB"])
        # a gate in front of the buffer of each block of 8 by 8 tiles, and of each tile's leaf buffer
        self.assertEqual(p.drives["T4Y8__R0_CB"], ["T4Y4__R0_N2L_0", "T4Y12__R0_N2L_0"])
        self.assertEqual(p.drives["T4Y4__R0_N2L_0"], ["T4Y4__R0_CB"])
        self.assertEqual(p.drives["T1Y1__R0_CB"], [f"T{x}Y{y}__R5_N2R_0" for x in (0, 1) for y in (0, 1)])
        self.assertEqual(p.drives["T0Y0__R5_N2R_0"], ["T0Y0__R5_CB"])
        self.assertEqual(p.drives["T0Y0__R5_CB"], [])
        self.assertEqual(sum(1 for g in p.gates if g.endswith("R0_N2L_0")), 16)
        self.assertEqual(max(len(x) for x in p.drives.values()), 4)

    def test_every_size_gives_a_tree_with_all_tiles_as_deep(self):
        for cols, rows in [(c, r) for c in range(1, 21) for r in range(1, 21)] + [(40, 3), (3, 40), (33, 33), (1, 25)]:
            with self.subTest(cols=cols, rows=rows):
                p = plan(self.tile, cols, rows)
                driven = [x for loads in p.drives.values() for x in loads]
                self.assertEqual(len(driven), len(set(driven)))  # each cell is driven once
                self.assertEqual(sorted(driven + [PIN]), sorted(p.drives))  # and all of them from the pin
                self.assertEqual(depths(p), {p.levels})
                self.assertEqual(sorted(p.leaf), [(x, y) for x in range(cols) for y in range(rows)])
                self.assertEqual({p.leaf[x, y] for x in range(cols) for y in range(rows)},
                                 {f"T{x}Y{y}__R5_CB" for x in range(cols) for y in range(rows)})
                # two gates on the way to every tile: the clock arrives the way round it left the pin
                parent = {x: d for d, loads in p.drives.items() for x in loads}
                for leaf in p.leaf.values():
                    n, at = 0, leaf
                    while at != PIN:
                        at = parent[at]
                        n += at in p.gates
                    self.assertEqual(n, 2)
                self.assertLessEqual(max(len(x) for x in p.drives.values()), 9)

    def test_a_small_fabric_has_one_block(self):
        p = plan(self.tile, 4, 4)
        self.assertEqual(p.drives[PIN], ["T2Y2__R0_N2L_0"])
        self.assertEqual(p.drives["T2Y2__R0_N2L_0"], ["T2Y2__R0_CB"])
        self.assertEqual(p.drives["T2Y2__R0_CB"], ["T1Y1__R0_CB", "T1Y3__R0_CB", "T3Y1__R0_CB", "T3Y3__R0_CB"])
        self.assertEqual((len(p.buffers), len(p.gates), p.levels), (21, 17, 5))
        # three tiles a side are not halved: one buffer for all nine
        p = plan(self.tile, 3, 3)
        self.assertEqual(p.drives["T1Y1__R0_N2L_0"], ["T1Y1__R0_CB"])
        self.assertEqual(len(p.drives["T1Y1__R0_CB"]), 9)
        # a buffer meant for a tile whose trunk buffer is taken goes on the nearest free one: on 7 by 7 the
        # root has the middle tile, and the buffer of the four tiles around T3Y3 is one tile to the left
        p = plan(self.tile, 7, 7)
        self.assertEqual(p.drives["T3Y3__R0_N2L_0"], ["T3Y3__R0_CB"])
        self.assertEqual(p.drives["T2Y3__R0_CB"], [f"T{x}Y{y}__R5_N2R_0" for x in (2, 3) for y in (2, 3)])

    def test_a_strip_too_long_for_its_buffers_is_refused(self):
        with self.assertRaisesRegex(TileError, r"a fabric of 1 by 26 tiles has too few trunk buffers for its clock tree"):
            plan(self.tile, 1, 26)

    def test_the_gates_are_the_trees_in_the_fabric(self):
        f = build_fabric(self.tile, 4, 4)
        self.assertEqual({c for c, x in f.cells.items() if x.role == "clock"},
                         set(f.clock_plan.gates) | {c for c in f.cells if c.endswith(("__R0_CB", "__R5_CB"))})
        plain = build_fabric(load_tile(NAND2), 4, 4)
        self.assertEqual(plain.count()["logic"] - f.count()["logic"], 17)
        self.assertEqual({c: (x.type, x.llx, x.lly, x.orient) for c, x in f.cells.items()},
                         {c: (x.type, x.llx, x.lly, x.orient) for c, x in plain.cells.items()})


class FlowTest(unittest.TestCase):
    """A design on the tree whose leaf buffers drive what the design has on the clock."""

    @classmethod
    def setUpClass(cls):
        cls.f = build_fabric(load_tile(unwired()), 12, 12)
        cls.pins = pin_plan(cls.f.die_w, cls.f.die_h)
        cls.lay = layout(cls.f, cls.pins)
        cls.n = load_netlist(random_design(100, flops=40))
        cls.pl = constructive(cls.f, cls.pins, cls.n)
        cls.spec = clock_spec(cls.pins)
        cls.tree = build_clock(cls.lay, cls.n, cls.pl, cls.spec)
        cls.sinks = clock_sinks(cls.n, cls.spec)
        cls.tiles = {(cls.f.cells[cls.pl[s]].tx, cls.f.cells[cls.pl[s]].ty) for s in cls.sinks}

    def test_no_cell_of_the_design_is_on_the_tree(self):
        tree_cells = set(self.f.clock_plan.drives)
        self.assertFalse(set(self.pl.values()) & tree_cells)

    def test_the_tree_is_the_fabrics_with_the_design_under_its_leaves(self):
        self.assertEqual(check_tree(self.lay, self.n, self.pl, self.spec, self.tree), [])
        self.assertEqual(self.tree, fixed_tree(self.f, self.n, self.pl, self.spec))
        table = drives(self.tree, self.spec)
        p = self.f.clock_plan
        self.assertEqual(table["clk"], p.drives[PIN])
        for cell, loads in p.drives.items():
            if cell != PIN and cell not in p.leaf.values():
                self.assertEqual(table.get(cell, []), loads)
        for s in self.sinks:
            at = self.f.cells[self.pl[s]]
            self.assertIn(s, table[p.leaf[at.tx, at.ty]])
        self.assertEqual(sum(len(table.get(leaf, [])) for leaf in p.leaf.values()), len(self.sinks))
        m = metrics(self.lay, self.pl, self.spec, self.tree)
        self.assertEqual((m["buffers"], m["depth"]), (len(p.drives) - 1, p.levels))

    def test_the_clock_runs_where_the_design_is(self):
        p = self.f.clock_plan
        self.assertTrue(0 < len(self.tiles) < 144)
        en = enables(self.f, self.tree)
        self.assertEqual(set(en), {(g, "B") for g in p.gates})
        on = {g for (g, _), level in en.items() if level == "hi"}
        self.assertEqual({g for g in on if g.endswith("R5_N2R_0")}, {f"T{x}Y{y}__R5_N2R_0" for x, y in self.tiles})
        # a block gate lets the clock through when a tile under it does
        parent = {x: d for d, loads in p.drives.items() for x in loads}
        blocks = set()
        for x, y in self.tiles:
            at = p.leaf[x, y]
            while not at.endswith("R0_N2L_0"):
                at = parent[at]
            blocks.add(at)
        self.assertEqual({g for g in on if g.endswith("R0_N2L_0")}, blocks)
        self.assertEqual(on, running(self.tree) & set(p.gates))
        use = fixed_use(self.f, self.tree)
        self.assertEqual((use["tiles"], use["tiles_on"], use["blocks"], use["blocks_on"]),
                         (144, len(self.tiles), 4, len(blocks)))
        self.assertEqual((use["buffers"], use["gates"], use["levels"]), (len(p.buffers), 148, p.levels))
        self.assertEqual(enables(build_fabric(load_tile(NAND2), 2, 2), self.tree), {})

    def test_a_design_without_a_clock(self):
        n = load_netlist(random_design(30))
        pl = constructive(self.f, self.pins, n)
        tree = build_clock(self.lay, n, pl, self.spec)
        self.assertEqual(tree, Tree([("r", "root", None)], []))
        self.assertEqual(check_tree(self.lay, n, pl, self.spec, tree), [])
        self.assertEqual(set(enables(self.f, tree).values()), {"lo"})
        nets = design_nets(self.f, n, pl, (self.spec, tree), tie=True)
        where = {t: net for net, terms in nets.items() for t in terms}
        for g in self.f.clock_plan.gates:  # nothing is on the clock, and no gate input is left open
            self.assertRegex(where[g, "A"], r"^tie_lo_")
            self.assertRegex(where[g, "B"], r"^tie_lo_")

    def test_the_nets(self):
        p = self.f.clock_plan
        nets = split_net(self.f, self.n, self.spec, self.tree)
        cut = {name: terms for name, terms in nets.items() if name not in self.n.nets or name == "clk"}
        self.assertEqual(cut["clk"], [(None, "clk"), ("T6Y0__R0_CB", "A")])
        self.assertEqual(cut["clk_T6Y6__R0_CB"][0], ("T6Y6__R0_CB", "X"))
        gate = next(g for g in p.gates if g.endswith("R0_N2L_0"))
        self.assertEqual(cut[f"clk_{gate}"], [(gate, "Y"), (gate.replace("N2L_0", "CB"), "A")])
        # a leaf buffer with nothing of the design in its tile drives no net
        idle = next(leaf for (x, y), leaf in p.leaf.items() if (x, y) not in self.tiles)
        self.assertNotIn(f"clk_{idle}", cut)
        self.assertEqual(len(cut), 1 + len(p.drives) - 1 - (144 - len(self.tiles)))
        on_clock = {t for name in cut for t in cut[name][1:] if t[0] in self.sinks}
        self.assertEqual({s for s, _ in on_clock}, set(self.sinks))

    def test_the_enables_are_on_tie_cells_of_their_tiles(self):
        nets = design_nets(self.f, self.n, self.pl, (self.spec, self.tree), tie=True)
        where = {t: net for net, terms in nets.items() for t in terms}
        en = enables(self.f, self.tree)
        self.assertEqual({level for level in en.values()}, {"hi", "lo"})
        for (gate, pin), level in en.items():
            net = where[gate, pin]
            tile = gate.split("__")[0]
            self.assertRegex(net, rf"^tie_{level}_{tile}__R\d+_CB1R$")
            self.assertEqual(nets[net][0], (net[len(f"tie_{level}_"):], level.upper()))
            self.assertRegex(where[gate, "A"], r"^clk")
        # without the tree the gates are cells like any other, and their inputs are held low
        plain = design_nets(self.f, self.n, self.pl, None, tie=True)
        where = {t: net for net, terms in plain.items() for t in terms}
        self.assertTrue(all(where[g, "B"].startswith("tie_lo_") for g, _ in en))

    def test_the_def_marks_the_trees_nets_and_the_netlist_has_them(self):
        clock = (self.spec, self.tree)
        text = placed_def(self.f, self.pins, self.n, self.pl, clock, tie=True)
        marked = set(re.findall(r"^- (\S+) .* \+ USE CLOCK ;$", text, re.M))
        nets = design_nets(self.f, self.n, self.pl, clock, tie=True)
        self.assertEqual(marked, clock_nets(self.f, nets, clock))
        self.assertEqual(marked, {n for n in nets if n == "clk" or n.startswith("clk_T")})
        self.assertIn("- clk ( PIN clk ) ( T6Y0__R0_CB A ) + USE CLOCK ;", text)
        v = placed_verilog(self.f, self.pins, self.n, self.pl, clock, tie=True)
        # a block with nothing of the design in it, and one with some of it
        self.assertIn("sky130_fd_sc_hd__nand2_2 T3Y3__R0_N2L_0 (.A(clk_T3Y6__R0_CB), .Y(clk_T3Y3__R0_N2L_0), "
                      ".B(tie_lo_T3Y3__R0_CB1R));", v)
        self.assertIn("sky130_fd_sc_hd__nand2_2 T3Y9__R0_N2L_0 (.A(clk_T3Y6__R0_CB), .Y(clk_T3Y9__R0_N2L_0), "
                      ".B(tie_hi_T3Y9__R0_CB1R));", v)
        # a tree built for the design marks nothing: its DEF is what it was
        f = build_fabric(load_tile(NAND2), 4, 4)
        pins = pin_plan(f.die_w, f.die_h)
        pl = constructive(f, pins, self.n)
        spec = clock_spec(pins, fanout=4)
        text = placed_def(f, pins, self.n, pl, (spec, build_clock(layout(f, pins), self.n, pl, spec)))
        self.assertNotIn("USE CLOCK ;", text.split("NETS", 1)[1])

    def test_a_tree_file_is_read_back_and_a_changed_one_refused(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "clock.json")
            write_tree(path, self.n, self.spec, self.tree)
            spec, tree = read_tree(path, self.lay, self.n, self.pl, self.pins)
            self.assertEqual(drives(tree, spec), drives(self.tree, self.spec))
            self.assertEqual(enables(self.f, tree), enables(self.f, self.tree))
            with open(path) as fh:
                text = fh.read()
            # a flip-flop moved under the leaf buffer of another tile
            s = self.sinks[0]
            at = self.f.cells[self.pl[s]]
            other = next(leaf for (x, y), leaf in self.f.clock_plan.leaf.items() if (x, y) not in self.tiles)
            doc = json.loads(text)
            doc["drives"][self.f.clock_plan.leaf[at.tx, at.ty]].remove(s)
            doc["drives"].setdefault(other, []).append(s)
            with open(path, "w") as fh:
                json.dump(doc, fh)
            with self.assertRaisesRegex(ClockError, r"it is not the clock tree of nand2h_11x66_12x12 with every "
                                                    r"cell on the clock under the leaf buffer of its tile"):
                read_tree(path, self.lay, self.n, self.pl, self.pins)

    def test_a_tree_built_for_the_design_instead(self):
        self.assertEqual(build_clock(self.lay, self.n, self.pl, self.spec, own=True), self.tree)
        built = build_clock(self.lay, self.n, self.pl, self.spec, own=False)
        self.assertTrue(is_fabric_tree(self.f, self.tree))
        self.assertFalse(is_fabric_tree(self.f, built))
        self.assertEqual(check_tree(self.lay, self.n, self.pl, self.spec, built), [])
        # it is the tree the tile without a clock tree gets for this placement: clock buffers only, no gate
        plain = build_fabric(load_tile(NAND2), 12, 12)
        self.assertEqual(built, build_clock(layout(plain, self.pins), self.n, self.pl, self.spec))
        cells = {ref for _, kind, ref in built.nodes if kind == "buf"}
        self.assertTrue(cells and all(c.endswith(("__R0_CB", "__R5_CB")) for c in cells))
        self.assertEqual(set(enables(self.f, built).values()), {"lo"})
        clock = (self.spec, built)
        nets = design_nets(self.f, self.n, self.pl, clock, tie=True)
        where = {t: net for net, terms in nets.items() for t in terms}
        for g in self.f.clock_plan.gates:  # the gates are left alone, their inputs held low
            self.assertRegex(where[g, "A"], r"^tie_lo_")
            self.assertRegex(where[g, "B"], r"^tie_lo_")
        # and so are the nets, to the last one: nothing is marked, nothing goes through a gate
        text = placed_def(self.f, self.pins, self.n, self.pl, clock, tie=True)
        self.assertNotIn("USE CLOCK ;", text)
        self.assertEqual(text.split("\nNETS ", 1)[1],
                         placed_def(plain, self.pins, self.n, self.pl, clock, tie=True).split("\nNETS ", 1)[1])
        svg = placement_svg(self.f, self.pins, self.n, self.pl, clock)
        self.assertIn(f"clock buffers ({len(cells):,}) and the clock tree", svg)
        self.assertNotIn("held still", svg)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "clock.json")
            write_tree(path, self.n, self.spec, built)
            spec, back = read_tree(path, self.lay, self.n, self.pl, self.pins)
            self.assertEqual(drives(back, spec), drives(built, self.spec))
            self.assertFalse(is_fabric_tree(self.f, back))
        # a built tree that is sent through a gate is neither
        gate = next(iter(self.f.clock_plan.gates))
        buf = next(i for i, kind, _ in built.nodes if kind == "buf")
        bent = Tree([(i, kind, gate if i == buf else ref) for i, kind, ref in built.nodes], built.edges)
        self.assertRegex(check_tree(self.lay, self.n, self.pl, self.spec, bent)[0], r"^it is not the clock tree of ")
        # a fabric without a tree of its own cannot be asked for it
        with self.assertRaisesRegex(ClockError, r"nand2_11x66\.yaml describes no clock tree of its own \(clock_tree\)"):
            build_clock(layout(plain, self.pins), self.n, self.pl, self.spec, own=True)

    def test_the_picture_tells_the_running_part_from_the_rest(self):
        svg = placement_svg(self.f, self.pins, self.n, self.pl, (self.spec, self.tree))
        on = running(self.tree)
        total = len(self.f.clock_plan.drives) - 1
        self.assertEqual(svg.count(", held still</title>"), total - len(on))
        self.assertIn(f"the fabric's clock tree where the clock runs ({len(on):,} buffers and gates)", svg)
        self.assertIn(f"the rest of it, held still ({total - len(on):,})", svg)
        self.assertIn("clock gate</title>", svg)


if __name__ == "__main__":
    unittest.main()
