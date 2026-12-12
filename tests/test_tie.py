import unittest

from sasic.clock import build_clock, clock_spec, layout, split_net
from sasic.fabric import build_fabric
from sasic.netlist import Netlist, load_netlist
from sasic.pins import plan
from sasic.place import constructive
from sasic.repair import apply, buffer_nets
from sasic.tie import TIE_FANOUT, TieError, far_constants, open_inputs, tie_nets
from sasic.tile import load_tile

from test_netlist import P, random_design
from test_tile import MIXED, NAND2

NAND, INV, BUF, FF, TIE, CLKBUF, AND = (P + n for n in ("nand2_2", "inv_2", "buf_2", "dfbbp_1", "conb_1", "clkbuf_4", "and2_1"))
# the inputs of one nand2 tile: 66 nand2 and the scan gate with two each, 19 inverters, 5 buffers, 2 clock
# buffers, 8 flip-flops with four each
PER_TILE = 66 * 2 + 2 + 19 + 5 + 2 + 8 * 4


class TieTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = build_fabric(load_tile(NAND2), 4, 4)
        cls.pins = plan(cls.f.die_w, cls.f.die_h)
        cls.n = load_netlist(random_design(100, flops=40))
        cls.pl = constructive(cls.f, cls.pins, cls.n)
        cls.nets = tie_nets(cls.f, cls.n, cls.pl, cls.n.nets)
        cls.types = cls.f.tile.celltypes
        cls.inst_of = {slot: inst for inst, slot in cls.pl.items()}

    def slot(self, cell):
        return self.f.cells[self.pl.get(cell, cell)]

    def test_open_inputs_are_what_no_net_is_on(self):
        todo = open_inputs(self.f, self.pl, self.n.nets)
        on_nets = sum(1 for terms in self.n.nets.values() for c, p in terms
                      if c is not None and p in self.types[self.n.cells[c]].inputs)
        self.assertEqual(len(todo), 16 * PER_TILE - on_nets)
        # the random design leaves every flip-flop's SET_B open, and nothing else of its own
        mine = sorted((name, pin, level) for name, pin, level in todo if name in self.inst_of)
        self.assertEqual(mine, sorted((self.pl[f"$g${k}"], "SET_B", "hi") for k in range(100, 140)))
        self.assertEqual(sorted(open_inputs(self.f, {}, {})), sorted(
            (c.name, pin, level) for c in self.f.cells.values() for pin, level in self.types[c.type].inputs.items()))

    def test_levels_come_from_the_tile(self):
        level = {(typ.rsplit("__", 1)[1], pin): lv for name, pin, lv in open_inputs(self.f, {}, {})
                 for typ in [self.f.cells[name].type]}
        self.assertEqual(level, {("nand2_2", "A"): "lo", ("nand2_2", "B"): "lo", ("inv_2", "A"): "lo",
                                 ("and2_1", "A"): "lo", ("and2_1", "B"): "lo", ("buf_2", "A"): "hi",
                                 ("clkbuf_4", "A"): "hi", ("dfbbp_1", "CLK"): "lo", ("dfbbp_1", "D"): "lo",
                                 ("dfbbp_1", "RESET_B"): "lo", ("dfbbp_1", "SET_B"): "hi"})

    def test_every_input_ends_up_on_exactly_one_net(self):
        self.assertEqual(open_inputs(self.f, self.pl, self.nets), [])
        seen = [(self.pl.get(c, c), p) for terms in self.nets.values() for c, p in terms if c is not None]
        self.assertEqual(len(seen), len(set(seen)))
        inputs = [(name, p) for name, c in self.f.cells.items() for p in self.types[c.type].inputs]
        self.assertEqual(sorted(x for x in seen if self.types[self.f.cells[x[0]].type].pins[x[1]] == "input"), sorted(inputs))
        # the design's nets are as they were, and in front
        self.assertEqual(list(self.nets)[:len(self.n.nets)], list(self.n.nets))
        self.assertEqual({k: self.nets[k] for k in self.n.nets}, self.n.nets)

    def test_a_tie_stays_in_its_tile_at_the_right_level_and_within_its_fanout(self):
        new = {k: v for k, v in self.nets.items() if k not in self.n.nets}
        self.assertEqual(sum(len(v) - 1 for v in new.values()), len(open_inputs(self.f, self.pl, self.n.nets)))
        for name, terms in new.items():
            (tie, out), loads = terms[0], terms[1:]
            t = self.f.cells[tie]
            level = self.types[t.type].pins[out]
            self.assertEqual((t.type, out, name), (TIE, {"hi": "HI", "lo": "LO"}[level], f"tie_{level}_{tie}"))
            self.assertLessEqual(len(loads), TIE_FANOUT)
            for cell, pin in loads:
                c = self.slot(cell)
                self.assertEqual(((c.tx, c.ty), self.types[c.type].inputs[pin]), ((t.tx, t.ty), level), (name, cell, pin))

    def test_a_cell_of_the_design_is_named_by_its_instance(self):
        tied = {(c, p) for k, v in self.nets.items() if k.startswith("tie_hi_") for c, p in v[1:]}
        self.assertTrue({(f"$g${k}", "SET_B") for k in range(100, 140)} <= tied)
        self.assertFalse({c for c, _ in tied} & set(self.pl.values()))

    def test_each_tie_cell_collects_the_inputs_around_it(self):
        # an empty tile: 177 inputs to hold low over 11 tie cells, 15 to hold high
        nets = tie_nets(self.f, Netlist("none", "none.json", {}, {}, {}), {}, {})
        lo = [v for k, v in nets.items() if k.startswith("tie_lo_T2Y1__")]
        hi = [v for k, v in nets.items() if k.startswith("tie_hi_T2Y1__")]
        self.assertEqual((sum(len(v) - 1 for v in lo), sum(len(v) - 1 for v in hi)), (177, 15))
        self.assertEqual(len(lo), 11)
        for terms in lo + hi:
            t = self.f.cells[terms[0][0]]
            rows = [abs(self.f.cells[c].lly - t.lly) // self.f.tile.site_h for c, _ in terms[1:]]
            self.assertLessEqual(max(rows), 2, terms[0])

    def test_clock_buffers_and_repeaters_in_use_are_not_tied(self):
        spec = clock_spec(self.pins, fanout=4)
        tree = build_clock(layout(self.f, self.pins), self.n, self.pl, spec)
        repair, _ = buffer_nets(self.f, self.pins, self.n, self.pl)
        before = split_net(self.f, self.n, spec, tree, nets=apply(self.n.nets, repair))
        used = {r for _, k, r in tree.nodes if k == "buf"} | set(repair.buffers(self.n))
        self.assertEqual({self.f.cells[c].type for c in used}, {CLKBUF, BUF})
        nets = tie_nets(self.f, self.n, self.pl, before)
        self.assertEqual(open_inputs(self.f, self.pl, nets), [])
        tied = {c for k, v in nets.items() if k not in before for c, _ in v[1:]}
        self.assertFalse(used & tied)
        self.assertEqual(sum(len(v) - 1 for k, v in nets.items() if k not in before),
                         len(open_inputs(self.f, self.pl, self.n.nets)) - len(used))

    def test_a_tile_with_no_tie_output_left_borrows_the_designs_constants(self):
        # eleven tie cells of the design fill tile 0,0, each holding one inverter low
        cells, nets, pl = {}, {}, {}
        ties = sorted(c.name for c in self.f.cells.values() if c.type == TIE and (c.tx, c.ty) == (0, 0))
        invs = sorted(c.name for c in self.f.cells.values() if c.type == INV and (c.tx, c.ty) == (0, 0))
        for k, tie in enumerate(ties):
            cells.update({f"t{k}": TIE, f"i{k}": INV})
            pl.update({f"t{k}": tie, f"i{k}": invs[k]})
            nets[f"zero{k}"] = [(f"t{k}", "LO"), (f"i{k}", "A")]
        n = Netlist("ties", "ties.json", cells, {}, nets)
        out = tie_nets(self.f, n, pl, nets)
        self.assertEqual(open_inputs(self.f, pl, out), [])
        self.assertFalse([k for k in out if k.startswith("tie_lo_T0Y0__")])
        hi = [k for k in out if k.startswith("tie_hi_T0Y0__")]
        self.assertEqual(sum(len(out[k]) - 1 for k in hi), 15)
        # the tile's other 166 low inputs went onto the design's eleven nets, none past the fanout
        self.assertEqual(sum(len(out[k]) - 2 for k in nets), 177 - 11)
        for k in nets:
            self.assertEqual(out[k][:2], nets[k])
            self.assertLessEqual(len(out[k]) - 1, TIE_FANOUT)
            self.assertEqual({(self.f.cells[pl.get(c, c)].tx, self.f.cells[pl.get(c, c)].ty) for c, _ in out[k]}, {(0, 0)})
        # and the high output of a tie cell the design uses is named by the design's instance
        for k in hi:
            self.assertRegex(k, r"^tie_hi_T0Y0__R\d+_CB1R$")
            self.assertEqual(pl[out[k][0][0]], k[len("tie_hi_"):])

    def test_a_constant_of_the_design_stays_in_its_tile(self):
        # one tie cell of the design holds inputs high all over the fabric, and a port
        cells = {"k": TIE, "near": INV, "far": INV, "gate": NAND, "ff": FF}
        pl = {"k": "T0Y0__R0_CB1R", "near": "T0Y0__R0_I2L", "far": "T2Y1__R0_I2L", "gate": "T3Y3__R0_N2L_0",
              "ff": "T3Y3__R0_DFR"}
        one = [("k", "HI"), ("near", "A"), ("far", "A"), ("gate", "B"), ("ff", "RESET_B"), (None, "out_0")]
        n = Netlist("one", "one.json", cells, {"out_0": "output"}, {"one": one})
        self.assertEqual(far_constants(self.f, pl, n.nets),
                         [("one", ("far", "A"), "hi"), ("one", ("gate", "B"), "hi"), ("one", ("ff", "RESET_B"), "hi")])
        out = tie_nets(self.f, n, pl, n.nets)
        self.assertEqual(open_inputs(self.f, pl, out), [])
        # the load in the tie cell's own tile and the port stay; that net then takes spare inputs of its tile
        self.assertEqual(out["one"][:3], [("k", "HI"), ("near", "A"), (None, "out_0")])
        self.assertTrue(all(self.f.cells[c].tx == self.f.cells[c].ty == 0 for c, _ in out["one"][3:]))
        # each of the others is held high by a tie cell of its own tile, whatever the tile would hold the pin at
        net_of = {term: k for k, v in out.items() for term in v[1:]}
        for inst, pin in (("far", "A"), ("gate", "B"), ("ff", "RESET_B")):
            net = net_of[inst, pin]
            tie = self.f.cells[out[net][0][0]]
            self.assertTrue(net.startswith("tie_hi_"), net)
            self.assertEqual((tie.tx, tie.ty), (self.f.cells[pl[inst]].tx, self.f.cells[pl[inst]].ty))
            self.assertEqual(out[net][0][1], "HI")
        # an inverter's and a nand's input is held low when nothing drives it, a flip-flop's reset too
        self.assertEqual((self.types[INV].inputs["A"], self.types[NAND].inputs["B"], self.types[FF].inputs["RESET_B"]),
                         ("lo", "lo", "lo"))
        # no tie net leaves its tile
        for k, v in out.items():
            self.assertEqual(len({(self.f.cells[pl.get(c, c)].tx, self.f.cells[pl.get(c, c)].ty) for c, _ in v if c}), 1, k)
        # nothing far: the nets are the ones tie-off gave before
        local = {"one": one[:2] + one[-1:]}
        self.assertEqual(far_constants(self.f, pl, local), [])

    def test_too_few_tie_cells(self):
        with self.assertRaisesRegex(TieError, r"^tile 0,0 of nand2_11x66_4x4 has 177 open inputs to hold lo, "
                                              r"more than its 11 tie cells can hold at 16 each$"):
            tie_nets(self.f, Netlist("none", "none.json", {}, {}, {}), {}, {}, fanout=16)

    def test_the_mixed_gate_tile(self):
        # eleven tie cells a tile, one at the right end of every row, hold every input of an empty fabric
        mixed = build_fabric(load_tile(MIXED), 2, 2)
        opened = open_inputs(mixed, {}, {})
        nets = tie_nets(mixed, Netlist("none", "none.json", {}, {}, {}), {}, {})
        self.assertEqual(open_inputs(mixed, {}, nets), [])
        self.assertEqual(sum(len(v) - 1 for v in nets.values()), len(opened))
        self.assertEqual({mixed.cells[v[0][0]].slot for v in nets.values()}, {f"R{r}_CB1R" for r in range(11)})
        for terms in nets.values():
            t = mixed.cells[terms[0][0]]
            self.assertLessEqual(len(terms) - 1, 32)
            self.assertEqual({(mixed.cells[c].tx, mixed.cells[c].ty) for c, _ in terms}, {(t.tx, t.ty)})
        # a nor is held high, a nand3 low
        level = {(mixed.cells[c].type, p): k[4:6] for k, v in nets.items() for c, p in v[1:]}
        self.assertEqual((level[P + "nor2_2", "A"], level[P + "nand3_2", "C"]), ("hi", "lo"))

    def test_tie_nets_never_take_a_name_the_design_uses(self):
        first = next(k for k in self.nets if k.startswith("tie_lo_"))
        nets = dict(self.n.nets)
        nets[first] = [("$g$0", "Y")]
        out = tie_nets(self.f, self.n, self.pl, nets)
        self.assertEqual(out[first], [("$g$0", "Y")])
        self.assertEqual(out[first + "_1"], self.nets[first])


if __name__ == "__main__":
    unittest.main()
