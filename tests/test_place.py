import json
import os
import tempfile
import unittest
from collections import Counter

from sasic import sa
from sasic.fabric import build_fabric
from sasic.netlist import Netlist, load_netlist
from sasic.pins import plan
from sasic.place import (PlacementError, anneal, capacity, check_fit, check_placement, clock_nets, constructive,
                         place, read_placement, tile_cap, wirelength, write_placement)
from sasic.tile import load_tile

from test_netlist import P, random_design
from test_tile import MIXED, NAND2


def small_problem(weights=None):
    """6 cells in two classes on a 4 by 2 grid of bins, 2 fixed pins, one net naming cell 0 twice"""
    xs0 = [10 + 100 * (i % 4) for i in range(8)]
    ys0 = [10 + 100 * (i // 4) for i in range(8)]
    xs1 = [60 + 100 * i for i in range(4)]
    return sa.Problem(
        n_cells=6, fixed_x=[0, 400], fixed_y=[100, 100],
        slot_x=[xs0, xs1], slot_y=[ys0, [150] * 4],
        slot_bin=[[(i % 4, i // 4) for i in range(8)], [(i, 1) for i in range(4)]],
        bins_x=4, bins_y=2,
        ctype=[0, 0, 0, 0, 1, 1], slot_of=[7, 0, 6, 1, 3, 0],
        nets=[[0, 1, 6], [2, 3, 0, 0], [4, 5, 7], [1, 4]],
        weights=weights)


def net_len(problem, slot_of, k):
    pts = []
    for o in problem.nets[k]:
        if o < problem.n_cells:
            t, s = problem.ctype[o], slot_of[o]
            pts.append((problem.slot_x[t][s], problem.slot_y[t][s]))
        else:
            pts.append((problem.fixed_x[o - problem.n_cells], problem.fixed_y[o - problem.n_cells]))
    return max(x for x, _ in pts) - min(x for x, _ in pts) + max(y for _, y in pts) - min(y for _, y in pts)


class EngineTest(unittest.TestCase):
    def test_every_cell_keeps_a_slot_of_its_own_class(self):
        p = small_problem()
        out = sa.run(p, seed=1, moves=3000, _check_every=100)
        self.assertEqual(len(set((p.ctype[c], out[c]) for c in range(6))), 6)
        self.assertLessEqual(sa.cost(p, out), sa.cost(p, p.slot_of))

    def test_allowed_keeps_limited_cells_on_their_slots(self):
        p = small_problem()
        # cells 0 and 2 may only use the top row of class 0, both start there
        top = [i >= 4 for i in range(8)]
        p.allowed = [top, None, top, None, None, None]
        for seed in range(5):
            out = sa.run(p, seed=seed, moves=3000, _check_every=500)
            self.assertTrue(top[out[0]] and top[out[2]])
            self.assertEqual(len(set((p.ctype[c], out[c]) for c in range(6))), 6)

    def test_unit_weights_equal_unweighted(self):
        a = sa.run(small_problem(), seed=2, moves=3_000)
        b = sa.run(small_problem([1.0] * 4), seed=2, moves=3_000)
        self.assertEqual(a, b)
        self.assertEqual(sa.cost(small_problem([1.0] * 4), a), sum(net_len(small_problem(), a, k) for k in range(4)))

    def test_weighted_incremental_matches_full(self):
        # _check_every asserts the running cost equals sa.cost, the full weighted recompute
        sa.run(small_problem([1.0, 5.0, 0.5, 2.0]), seed=4, moves=5_000, _check_every=50)

    def test_heavy_net_gets_shorter(self):
        light = sa.run(small_problem(), seed=5, moves=5_000)
        heavy = sa.run(small_problem([50.0, 1.0, 1.0, 1.0]), seed=5, moves=5_000)
        self.assertLess(net_len(small_problem(), heavy, 0), net_len(small_problem(), light, 0))

    def test_an_improvement_run_never_returns_worse(self):
        p = small_problem()
        best = sa.run(p, seed=1, moves=5_000)
        p.slot_of = best
        again = sa.run(p, seed=9, moves=200, improve=True, heat=5.0)
        self.assertLessEqual(sa.cost(p, again), sa.cost(p, best))


class PlaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = build_fabric(load_tile(NAND2), 3, 3)
        cls.pins = plan(cls.f.die_w, cls.f.die_h)
        cls.n = load_netlist(random_design(150, flops=12, inputs=6, outputs=6))
        cls.start = constructive(cls.f, cls.pins, cls.n)

    def test_constructive_is_legal_and_spread(self):
        self.assertEqual(check_placement(self.f, self.n, self.start), [])
        per_tile = Counter((self.f.cells[c].tx, self.f.cells[c].ty) for c in self.start.values())
        self.assertLessEqual(max(per_tile.values()), tile_cap(self.f, self.n))

    def test_annealing_shortens_and_stays_legal(self):
        before = dict(self.start)
        pl = anneal(self.f, self.pins, self.n, self.start, moves=60_000)
        self.assertEqual(self.start, before)
        self.assertEqual(check_placement(self.f, self.n, pl), [])
        self.assertLess(wirelength(self.f, self.pins, self.n, pl), 0.9 * wirelength(self.f, self.pins, self.n, before))
        per_tile = Counter((self.f.cells[c].tx, self.f.cells[c].ty) for c in pl.values())
        self.assertLessEqual(max(per_tile.values()), tile_cap(self.f, self.n))

    def test_a_move_budget_makes_it_repeatable(self):
        a = place(self.f, self.pins, self.n, seed=7, moves=20_000)
        self.assertEqual(a, place(self.f, self.pins, self.n, seed=7, moves=20_000))
        self.assertNotEqual(a, place(self.f, self.pins, self.n, seed=8, moves=20_000))
        # the placement this version makes; a change here is a change in what every user gets
        self.assertEqual(wirelength(self.f, self.pins, self.n, a), GOLDEN)

    def test_incremental_cost_matches_the_wirelength(self):
        seen = []
        # _check_every asserts the running cost equals wirelength() during the run
        anneal(self.f, self.pins, self.n, self.start, moves=20_000, _check_every=500,
               trace=lambda T, cost, R: seen.append((T, cost)))
        self.assertGreater(len(seen), 5)
        self.assertLess(seen[-1][0], seen[0][0])

    def test_no_moves_and_no_cells(self):
        self.assertEqual(anneal(self.f, self.pins, self.n, self.start, moves=0), self.start)
        empty = Netlist("e", "e.json", {}, {}, {})
        self.assertEqual(place(self.f, self.pins, empty), {})

    def test_seconds_stop_at_the_clock(self):
        pl = anneal(self.f, self.pins, self.n, self.start, seconds=0.3)
        self.assertEqual(check_placement(self.f, self.n, pl), [])
        self.assertLess(wirelength(self.f, self.pins, self.n, pl), wirelength(self.f, self.pins, self.n, self.start))

    def test_wirelength_by_hand(self):
        f, pins = self.f, {p.name: p for p in self.pins}
        a, b = "T0Y0__R0_N2L_0", "T2Y1__R1_N2R_3"
        ca, cb = f.cells[a], f.cells[b]
        ax, ay = ca.llx + ca.width // 2, ca.lly + f.tile.site_h // 2
        bx, by = cb.llx + cb.width // 2, cb.lly + f.tile.site_h // 2
        n = Netlist("two", "two.json", {"u": P + "nand2_2", "v": P + "nand2_2"},
                    {"in_0": "INPUT", "clk": "INPUT"},
                    {"in_0": [(None, "in_0"), ("u", "A"), ("u", "B")], "w": [("u", "Y"), ("v", "A")],
                     "clk": [(None, "clk"), ("u", "A"), ("v", "B")], "open": [("v", "Y")]})
        self.assertEqual(clock_nets(self.pins, n), {"clk"})
        pin = pins["in_0"]
        # in_0 to u (u counted once), u to v; the clock and the net that joins nothing else do not count
        self.assertEqual(wirelength(f, self.pins, n, {"u": a, "v": b}),
                         abs(pin.x - ax) + abs(pin.y - ay) + abs(ax - bx) + abs(ay - by))

    def test_capacity_and_fit(self):
        cap = dict((typ, (need, have)) for typ, need, have in capacity(self.f, self.n))
        self.assertEqual(cap[P + "dfbbp_1"], (12, 72))
        self.assertEqual(cap[P + "buf_2"], (6, 45))
        self.assertNotIn(P + "clkbuf_4", cap)
        check_fit(self.f, self.pins, self.n)
        two = build_fabric(load_tile(NAND2), 2, 1)
        with self.assertRaisesRegex(PlacementError, r"^sasic_top does not fit on nand2_11x66_2x1: it needs "
                                                    rf"46 {P}inv_2 \(the fabric has 38\)$"):
            constructive(two, self.pins, self.n)
        # the mixed tile keeps its clock buffers for the clock tree, a design cannot have them
        m = build_fabric(load_tile(MIXED), 3, 3)
        n = Netlist("d", "d.json", {"u": P + "clkbuf_4"}, {}, {})
        with self.assertRaisesRegex(PlacementError, rf"it needs 1 {P}clkbuf_4 \(the fabric has 0\)$"):
            check_fit(m, plan(m.die_w, m.die_h), n)

    def test_ports_have_to_be_fabric_pins(self):
        n = Netlist("d", "d.json", {}, {"data[0]": "INPUT"}, {})
        with self.assertRaisesRegex(PlacementError, r"^d has a port data\[0\], and the fabric has no such pin$"):
            check_fit(self.f, self.pins, n)
        n = Netlist("d", "d.json", {}, {"out_3": "INPUT"}, {})
        with self.assertRaisesRegex(PlacementError, "^d's port out_3 is an input, the fabric's pin out_3 an output$"):
            check_fit(self.f, self.pins, n)

    def test_check_placement_names_what_is_wrong(self):
        n = Netlist("d", "d.json", {"a": P + "nand2_2", "b": P + "nand2_2", "c": P + "inv_2", "d": P + "inv_2",
                                    "e": P + "inv_2", "f": P + "inv_2"}, {}, {})
        pl = {"a": "T0Y0__R0_N2L_0", "b": "T0Y0__R0_N2L_0", "c": "T0Y0__R0_N2L_1", "d": "T0Y0__R0_T0",
              "e": "T9Y9__R0_N2L_0", "x": "T0Y0__R0_N2L_2"}
        self.assertEqual(check_placement(self.f, n, pl), [
            "f is not placed",
            "a and b are both on T0Y0__R0_N2L_0",
            f"c is a {P}inv_2 and T0Y0__R0_N2L_1 a {P}nand2_2",
            "d is on T0Y0__R0_T0, which is a infra cell",
            "e is on T9Y9__R0_N2L_0, and the fabric has no such cell",
            "x is not a cell of d"])

    def test_placement_file(self):
        tile = load_tile(NAND2)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "p.json")
            write_placement(path, self.f, self.n, self.start)
            with open(path) as fh:
                doc = json.load(fh)
            self.assertEqual(doc["design"], "sasic_top")
            self.assertEqual(doc["fabric"], {"tile": "nand2_11x66", "cols": 3, "rows": 3,
                                             "margin_sites": 10, "margin_rows": 2})
            fabric, _, pl = read_placement(path, tile, self.n)
            self.assertEqual((fabric, pl), (self.f, self.start))

            with self.assertRaisesRegex(PlacementError, f"^{path}: made for the tile nand2_11x66, not fabric_11x66$"):
                read_placement(path, load_tile(MIXED), self.n)
            other = load_netlist(random_design(10))
            with self.assertRaisesRegex(PlacementError, f"^{path}: not a placement of sasic_top on nand2_11x66_3x3: "
                                                        r".*; .*; .*, and \d+ more$"):
                read_placement(path, tile, other)
            for text in ("cells: 3\n", '{"cells": {}}', "[1, 2]"):
                with open(path, "w") as fh:
                    fh.write(text)
                with self.assertRaisesRegex(PlacementError, f"^{path}: not a placement written by sasic place"):
                    read_placement(path, tile, self.n)


# wirelength of the 168-cell random design on the 3 by 3 nand2 fabric, seed 7, 20,000 moves
GOLDEN = 2246680

if __name__ == "__main__":
    unittest.main()
