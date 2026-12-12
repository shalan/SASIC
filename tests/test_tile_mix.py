import importlib.util
import math
import os
import unittest

from sasic.netlist import Netlist
from sasic.standin import offers
from sasic.tile import load_tile

from test_tile import MIXED, NAND2, NAND2B, P

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("tile_mix", os.path.join(HERE, "..", "tools", "tile_mix.py"))
tile_mix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tile_mix)

NAND, INV, BUF, FF, TIE = (P + n for n in ("nand2_2", "inv_2", "buf_2", "dfbbp_1", "conb_1"))


class TilesNeededTest(unittest.TestCase):
    def test_the_type_that_runs_out_first(self):
        n, why = tile_mix.tiles_needed({"a": 30, "b": 10}, {"a": 10, "b": 10}, {})
        self.assertEqual((n, why), (3.0, ("a",)))

    def test_stand_ins_make_a_pool(self):
        # 60 inverters on 20 an own tile, with 80 NAND gates that can be inverters: 80 cells on 100 a tile
        have, can = {"inv": 20, "nand": 80}, {"inv": ["nand"]}
        self.assertEqual(tile_mix.tiles_needed({"inv": 60, "nand": 20}, have, can), (0.8, ("inv", "nand")))
        # the NAND gates alone can still be what runs out: no inverter stands in for them
        self.assertEqual(tile_mix.tiles_needed({"inv": 10, "nand": 160}, have, can), (2.0, ("nand",)))

    def test_a_type_the_tile_has_none_of(self):
        self.assertEqual(tile_mix.tiles_needed({"x": 1}, {"a": 10}, {})[0], math.inf)

    def test_the_shipped_tiles(self):
        t = load_tile(NAND2)
        self.assertEqual(tile_mix.supply(t), {NAND: 66, INV: 19, BUF: 5, FF: 8})       # no tie cells
        self.assertEqual(tile_mix.sites(t, tile_mix.supply(t)), 615)
        b = load_tile(NAND2B)
        self.assertEqual(tile_mix.sites(b, tile_mix.supply(b)), 618)
        self.assertEqual(tile_mix.sites(load_tile(MIXED), tile_mix.supply(load_tile(MIXED))), 619)
        # 933 inverters and 2096 NAND gates: 3029 cells on the 85 a tile has of the two
        n, why = tile_mix.tiles_needed({INV: 933, NAND: 2096, FF: 143}, tile_mix.supply(t), offers(t))
        self.assertAlmostEqual(n, 3029 / 85)
        self.assertEqual(set(why), {INV, NAND})


class DemandTest(unittest.TestCase):
    def netlist(self):
        cells = {"g": NAND, "i": INV, "b_out": BUF, "b_dead": BUF, "t": TIE, "f": FF}
        nets = {"a": [(None, "in_0"), ("g", "A"), ("g", "B")],
                "n": [("g", "Y"), ("i", "A"), ("b_dead", "A")],
                "m": [("i", "Y"), ("b_out", "A"), ("f", "D")],
                "o": [("b_out", "X"), (None, "out_0")],
                "dead": [("b_dead", "X")],
                "hi": [("t", "HI"), ("f", "SET_B"), ("f", "RESET_B")],
                "qn": [("f", "Q_N"), (None, "out_1")]}
        return Netlist("d", "d.json", cells, {"in_0": "INPUT", "out_0": "OUTPUT", "out_1": "OUTPUT"}, nets)

    def test_every_cell_but_the_tie_cells(self):
        self.assertEqual(tile_mix.demand(load_tile(NAND2), self.netlist()), {NAND: 1, INV: 1, BUF: 2, FF: 1})

    def test_live_leaves_out_a_buffer_nothing_reads(self):
        # the flip-flop stays: its Q is open and its Q_N is read
        self.assertEqual(tile_mix.demand(load_tile(NAND2), self.netlist(), live=True), {NAND: 1, INV: 1, BUF: 1, FF: 1})


class SearchTest(unittest.TestCase):
    def test_a_mix_within_the_same_sites_that_needs_no_more_tiles(self):
        t = load_tile(NAND2)
        have = tile_mix.supply(t)
        needs = [{NAND: 300, INV: 60, BUF: 10, FF: 100}, {NAND: 200, INV: 40, BUF: 5, FF: 60}]   # flip-flops run out
        best = tile_mix.search(t, needs)
        self.assertLessEqual(tile_mix.sites(t, best), tile_mix.sites(t, have))
        self.assertGreater(best[FF], have[FF])
        score = lambda s: sum(math.log(tile_mix.tiles_needed(n, s, offers(t))[0]) for n in needs)
        self.assertLess(score(best), score(have))
        self.assertTrue(all(n >= 1 for n in best.values()))


if __name__ == "__main__":
    unittest.main()
