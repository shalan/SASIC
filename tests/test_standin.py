import json
import os
import re
import tempfile
import unittest

from sasic.clock import build_clock, clock_spec, layout
from sasic.defout import design_nets, placed_def
from sasic.fabric import build_fabric
from sasic.netlist import Netlist
from sasic.pins import plan
from sasic.place import PlacementError, check_placement, constructive, fit, read_placement, write_placement
from sasic.standin import StandInError, choose, offers, spread, summary, with_stand_ins
from sasic.tie import open_inputs
from sasic.tile import TileError, load_tile

from test_tile import MIXED, NAND2, NAND2B, P, SMALL, write

NAND, NAND3, NOR, INV, BUF, FF, TIE = (P + n for n in ("nand2_2", "nand3_2", "nor2_2", "inv_2", "buf_2", "dfbbp_1", "conb_1"))


def chain(n, extra_cells=None, extra_nets=None):
    """in_0 through n inverters u00, u01, ... to out_0"""
    cells = {f"u{k:02}": INV for k in range(n)}
    nets = {"in_0": [(None, "in_0"), ("u00", "A")]}
    for k in range(n - 1):
        nets[f"n{k}"] = [(f"u{k:02}", "Y"), (f"u{k + 1:02}", "A")]
    nets["out_0"] = [(f"u{n - 1:02}", "Y"), (None, "out_0")]
    cells.update(extra_cells or {})
    nets.update(extra_nets or {})
    return Netlist("chain", "chain.json", cells, {"in_0": "INPUT", "out_0": "OUTPUT"}, nets)


class SpreadTest(unittest.TestCase):
    def test_nothing_moves_when_the_design_fits(self):
        self.assertEqual(spread({"inv": 20, "nand": 80}, {"inv": 20, "nand": 80}, {"inv": ["nand"]}), {})

    def test_a_short_type_gives_until_it_is_no_fuller_than_the_taker(self):
        # 21 inverters on 20: one would do, but both end up six tenths full
        self.assertEqual(spread({"inv": 30, "nand": 30}, {"inv": 20, "nand": 80}, {"inv": ["nand"]}), {("inv", "nand"): 18})
        self.assertEqual(spread({"inv": 21, "nand": 3}, {"inv": 20, "nand": 80}, {"inv": ["nand"]}), {("inv", "nand"): 16})

    def test_only_what_the_tile_allows(self):
        self.assertEqual(spread({"inv": 30, "nand": 30}, {"inv": 20, "nand": 80}, {"nand": ["inv"]}), {})
        self.assertEqual(spread({"inv": 30}, {"inv": 20, "nand": 80}, {}), {})

    def test_a_design_too_big_is_spread_all_the_same(self):
        # 105 cells on 100: both types end up over, which is for the caller to see
        self.assertEqual(spread({"inv": 30, "nand": 75}, {"inv": 20, "nand": 80}, {"inv": ["nand"]}), {("inv", "nand"): 9})

    def test_a_type_the_fabric_has_none_of(self):
        self.assertEqual(spread({"inv": 5}, {"nand": 10}, {"inv": ["nand"]}), {("inv", "nand"): 5})

    def test_the_emptier_of_two_stand_ins_takes_first(self):
        moved = spread({"inv": 40, "nand": 40, "nor": 0}, {"inv": 20, "nand": 50, "nor": 50}, {"inv": ["nand", "nor"]})
        left = {"inv": 40 - sum(moved.values()), "nand": 40 + moved.get(("inv", "nand"), 0), "nor": moved[("inv", "nor")]}
        self.assertTrue(all(left[t] <= have for t, have in {"inv": 20, "nand": 50, "nor": 50}.items()))
        self.assertGreater(moved[("inv", "nor")], moved.get(("inv", "nand"), 0))

    def test_a_taker_that_fills_up_gives_its_own_cells_on(self):
        need, have = {"inv": 30, "nand": 28, "nand3": 0}, {"inv": 10, "nand": 30, "nand3": 40}
        moved = spread(need, have, {"inv": ["nand"], "nand": ["nand3"]})
        self.assertGreater(moved[("nand", "nand3")], 0)
        after = dict(need)
        for (t, s), n in moved.items():
            after[t] -= n
            after[s] += n
        self.assertTrue(all(after[t] <= have[t] for t in after))
        # only cells the design came with as nand gates go on a nand3
        self.assertLessEqual(moved[("nand", "nand3")], need["nand"])


class TileTest(unittest.TestCase):
    def test_the_tiles_say_what_stands_in_for_what(self):
        self.assertEqual(offers(load_tile(NAND2)), {INV: [NAND]})
        self.assertEqual(offers(load_tile(MIXED)), {INV: [NAND, NAND3, NOR], NAND: [NAND3]})
        t = load_tile(MIXED).celltypes
        self.assertEqual(t[NAND].stands_in, {INV: {"A": "A", "B": "hi", "Y": "Y"}})
        self.assertEqual(t[NOR].stands_in, {INV: {"A": "A", "B": "lo", "Y": "Y"}})
        self.assertEqual(t[NAND3].stands_in[NAND], {"A": "A", "B": "B", "C": "hi", "Y": "Y"})
        self.assertEqual(t[INV].stands_in, {})

    def test_a_stand_in_has_to_be_wired_completely(self):
        g2 = "g2:  { width_sites: 2 }"
        g3 = "g3:  { width_sites: 3 }"
        gate = "g3:  { width_sites: 3, pins: { P: input, Q: input, Z: output, ZN: output }, stands_in: { g2: %s } }"
        for inv, how, message in (
                ("pins: { A: input, Y: output }", "{ P: A, Q: hi }", r"g3.stands_in.g2: no pin stands for g2's output Y$"),
                ("pins: { A: input, Y: output }", "{ P: A, Z: Y }", r"g3.stands_in.g2 leaves the input Q out: give it a pin of g2, or hi or lo$"),
                ("pins: { A: input, Y: output }", "{ P: A, Q: Y, Z: Y }", r"g3.stands_in.g2.Q: Y is not an input of g2, nor hi or lo$"),
                ("pins: { A: input, Y: output }", "{ P: A, Q: lo, Z: hi }", r"g3.stands_in.g2.Z: hi is not an output of g2$"),
                ("pins: { A: input, Y: output }", "{ P: A, Q: lo, Z: Y, ZN: Y }", r"g3.stands_in.g2: more than one output stands for g2's Y$"),
                ("pins: { A: input, Y: output }", "{ P: A, Q: lo, Z: Y, B: lo }", r"g3.stands_in.g2 names B, which is not a pin of g3$"),
                ("pins: { A: input, B: input, Y: output }", "{ P: A, Q: lo, Z: Y }", r"g3.stands_in.g2: no pin stands for g2's input B$"),
                ("role: infra, pins: { A: input, Y: output }", "{ P: A, Q: lo, Z: Y }", r"g3.stands_in.g2: both have to be logic cells with input and output pins only$"),
                ("pins: { HI: hi }", "{ P: lo, Q: lo, Z: HI }", r"g3.stands_in.g2: both have to be logic cells with input and output pins only$")):
            text = SMALL.replace(g2, g2[:-1] + ", " + inv + " }").replace(g3, gate % how)
            with self.assertRaisesRegex(TileError, "small.yaml: cell_definitions." + message, msg=how):
                load_tile(write(text))
        for how, message in (("{ g9: { P: A } }", r"g3.stands_in.g9: g9 is not another cell type in cell_definitions$"),
                             ("{ g3: { P: A } }", r"g3.stands_in.g3: g3 is not another cell type in cell_definitions$"),
                             ("[g2]", r"g3.stands_in must map a cell type to this cell's pins, not \['g2'\]$"),
                             ("{ g2: A }", r"g3.stands_in must map a cell type to this cell's pins, not")):
            text = SMALL.replace(g3, "g3:  { width_sites: 3, pins: { P: input, Z: output }, stands_in: %s }" % how)
            with self.assertRaisesRegex(TileError, "small.yaml: cell_definitions." + message, msg=how):
                load_tile(write(text))

    def test_an_input_can_take_two_pins_and_an_output_can_be_left(self):
        text = SMALL.replace("g2:  { width_sites: 2 }", "g2:  { width_sites: 2, pins: { A: input, Y: output } }").replace(
            "g3:  { width_sites: 3 }", "g3:  { width_sites: 3, pins: { P: input, Q: input, Z: output, ZN: output }, "
                                       "stands_in: { g2: { P: A, Q: A, Z: Y } } }")
        tile = load_tile(write(text))
        n = Netlist("d", "d.json", {"a": "g2", "b": "g2"}, {}, {"x": [("a", "Y"), ("b", "A")]})
        out = with_stand_ins(tile, n, {"b": "g3"})
        self.assertEqual(out.cells, {"a": "g2", "b": "g3"})
        self.assertEqual(out.nets, {"x": [("a", "Y"), ("b", "P"), ("b", "Q")]})
        out = with_stand_ins(tile, n, {"a": "g3"})
        self.assertEqual(out.nets, {"x": [("a", "Z"), ("b", "A")]})


class StandInTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tile = load_tile(NAND2)
        cls.f = build_fabric(cls.tile, 1, 1)          # 19 inverters, 66 nand gates
        cls.pins = plan(cls.f.die_w, cls.f.die_h)
        cls.n = chain(30)
        cls.chosen = choose(cls.f, cls.n)
        cls.out = with_stand_ins(cls.tile, cls.n, cls.chosen)

    def test_the_first_by_name_are_moved(self):
        # 30 inverters on 19: 23 move, leaving 7 of 19 inverters and 23 of 66 nand gates in use
        self.assertEqual(self.chosen, {f"u{k:02}": NAND for k in range(23)})
        self.assertEqual(summary(self.n, self.chosen), [(23, INV, NAND)])
        self.assertEqual(choose(self.f, chain(19)), {})
        self.assertEqual(len(choose(self.f, chain(90))), 69)      # 21 on 19 and 69 on 66: still too many
        self.assertIs(with_stand_ins(self.tile, self.n, {}), self.n)

    def test_the_design_with_its_stand_ins(self):
        n, out = self.n, self.out
        self.assertEqual(out.cells, {**{f"u{k:02}": NAND if k < 23 else INV for k in range(30)}, "stand_in_tie": TIE})
        self.assertEqual((out.name, out.ports), (n.name, n.ports))
        # the design's own nets are as they were: a stand-in has its signal on the same pins
        self.assertEqual({net: terms for net, terms in out.nets.items() if net in n.nets}, n.nets)
        self.assertEqual(list(out.nets), list(n.nets) + ["stand_in_hi"])
        self.assertEqual(out.nets["stand_in_hi"], [("stand_in_tie", "HI")] + [(f"u{k:02}", "B") for k in range(23)])
        self.assertEqual(n.cells["u00"], INV)             # the design given is left as it is

    def test_a_constant_net_the_design_has_is_used(self):
        n = chain(30, {"one": TIE, "g": NAND}, {"hi": [("one", "HI"), ("g", "A")]})
        out = with_stand_ins(self.tile, n, choose(self.f, n))
        self.assertEqual(set(out.cells) - set(n.cells), set())
        self.assertEqual(out.nets["hi"][:2], [("one", "HI"), ("g", "A")])
        self.assertEqual(len(out.nets["hi"]), 2 + sum(1 for t in out.cells.values() if t == NAND) - 1)
        self.assertNotIn("stand_in_hi", out.nets)

    def test_a_tie_cell_the_design_has_is_used(self):
        n = chain(30, {"zero": TIE, "g": NAND, "stand_in_hi": BUF}, {"lo": [("zero", "LO"), ("g", "A")]})
        out = with_stand_ins(self.tile, n, choose(self.f, n))
        self.assertEqual(set(out.cells), set(n.cells))
        self.assertEqual(out.nets["stand_in_hi"][0], ("zero", "HI"))

    def test_names_made_up_are_new(self):
        n = chain(30, {"stand_in_tie": BUF}, {"stand_in_hi": [("stand_in_tie", "X")]})
        out = with_stand_ins(self.tile, n, choose(self.f, n))
        self.assertEqual(out.cells["stand_in_tie_1"], TIE)
        self.assertEqual(out.nets["stand_in_hi_1"][0], ("stand_in_tie_1", "HI"))
        self.assertEqual(out.nets["stand_in_hi"], [("stand_in_tie", "X")])

    def test_what_the_tile_does_not_allow(self):
        with self.assertRaisesRegex(StandInError, "^nope is not a cell of chain$"):
            with_stand_ins(self.tile, self.n, {"nope": NAND})
        with self.assertRaisesRegex(StandInError, f"^u00 is a {INV}, which {BUF} does not stand in for in nand2_11x66$"):
            with_stand_ins(self.tile, self.n, {"u00": BUF})
        with self.assertRaisesRegex(StandInError, f"^u00 is a {INV}, which nand9 does not stand in for in nand2_11x66$"):
            with_stand_ins(self.tile, self.n, {"u00": "nand9"})

    def test_fit_places_and_the_placement_remembers(self):
        placed, chosen = fit(self.f, self.pins, self.n)
        self.assertEqual((placed, chosen), (self.out, self.chosen))
        pl = constructive(self.f, self.pins, placed)
        self.assertEqual(check_placement(self.f, placed, pl), [])
        self.assertTrue(all(self.f.cells[pl[inst]].type == NAND for inst in chosen))
        with self.assertRaisesRegex(PlacementError, "^chain does not fit on nand2_11x66_1x1: it needs 30 .*inv_2 "
                                                    r"\(the fabric has 19\)$"):
            constructive(self.f, self.pins, self.n)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "p.json")
            write_placement(path, self.f, placed, pl, chosen)
            with open(path) as fh:
                doc = json.load(fh)
            self.assertEqual(doc["stand_ins"], chosen)
            # the design is read as it came from synthesis, and comes back as it was placed
            fabric, again, pl2 = read_placement(path, self.tile, self.n)
            self.assertEqual((fabric, again, pl2), (self.f, placed, pl))
            doc["stand_ins"]["u29"] = BUF
            with open(path, "w") as fh:
                json.dump(doc, fh)
            with self.assertRaisesRegex(PlacementError, f"^{path}: u29 is a {INV}, which {BUF} does not stand in for"):
                read_placement(path, self.tile, self.n)
            del doc["stand_ins"]
            with open(path, "w") as fh:
                json.dump(doc, fh)
            with self.assertRaisesRegex(PlacementError, f"^{path}: not a placement of chain on nand2_11x66_1x1: "):
                read_placement(path, self.tile, self.n)
            # a placement without stand-ins has no such key
            small, none = fit(self.f, self.pins, chain(5))
            write_placement(path, self.f, small, constructive(self.f, self.pins, small), none)
            with open(path) as fh:
                self.assertNotIn("stand_ins", json.load(fh))

    def test_a_design_too_big_even_so(self):
        with self.assertRaisesRegex(PlacementError, r"^chain does not fit on nand2_11x66_1x1: it needs 90 .*inv_2 "
                                                    r"\(the fabric has 19\); the cells that can stand in have no room "
                                                    "for the rest either$"):
            fit(self.f, self.pins, chain(90))
        # the inverters would fit with stand-ins, so only the flip-flops are named
        n = chain(30, {f"f{k}": FF for k in range(9)})
        with self.assertRaisesRegex(PlacementError, r"^chain does not fit on nand2_11x66_1x1: it needs 9 \S+dfbbp_1 "
                                                    r"\(the fabric has 8\)$"):
            fit(self.f, self.pins, n)

    def test_ports_are_checked_first(self):
        n = chain(30)
        n = Netlist(n.name, n.path, n.cells, {**n.ports, "nope": "INPUT"}, n.nets)
        with self.assertRaisesRegex(PlacementError, "^chain has a port nope, and the fabric has no such pin$"):
            fit(self.f, self.pins, n)

    def test_the_def_has_the_stand_in_and_tie_holds_its_input(self):
        f = build_fabric(self.tile, 2, 1)
        pins = plan(f.die_w, f.die_h)
        placed, chosen = fit(f, pins, chain(50))
        self.assertEqual(len(chosen), 38)             # 12 of the 38 inverters and 38 of the 132 nand gates in use
        pl = constructive(f, pins, placed)
        text = placed_def(f, pins, placed, pl, tie=True)
        for inst in ("u00", "u37"):
            self.assertIn(f"- {inst} {NAND} + FIXED", text)
        self.assertIn(f"- u38 {INV} + FIXED", text)
        nets = design_nets(f, placed, pl, tie=True)
        self.assertEqual(open_inputs(f, pl, nets), [])
        # every stand-in's B is held high by a tie cell of its own tile
        types = f.tile.celltypes
        for net, terms in nets.items():
            for inst, pin in terms:
                if inst in chosen and pin == "B":
                    tie, tie_pin = terms[0]
                    slot = f.cells[pl.get(tie, tie)]
                    self.assertEqual(types[slot.type].pins[tie_pin], "hi", net)
                    self.assertEqual((slot.tx, slot.ty), (f.cells[pl[inst]].tx, f.cells[pl[inst]].ty), net)
        held = sorted(inst for terms in nets.values() for inst, pin in terms if inst in chosen and pin == "B")
        self.assertEqual(held, sorted(chosen))


class MixedTest(unittest.TestCase):
    def test_each_cell_goes_on_what_the_mixed_tile_allows(self):
        tile = load_tile(MIXED)
        f = build_fabric(tile, 1, 1)                  # 13 inverters, 51 nand2, 21 nor2, 10 nand3
        n = chain(40, {f"g{k}": NAND for k in range(50)}, {})
        chosen = choose(f, n)
        out = with_stand_ins(tile, n, chosen)
        have = {t: sum(1 for c in f.cells.values() if c.type == t) for t in (INV, NAND, NOR, NAND3)}
        need = {t: sum(1 for x in out.cells.values() if x == t) for t in have}
        self.assertTrue(all(need[t] <= have[t] for t in have), (need, have))
        self.assertGreater(need[NOR], 0)
        for inst, typ in chosen.items():
            self.assertIn(n.cells[inst], tile.celltypes[typ].stands_in)
        # a nor gate standing in for an inverter has its other input held low, a nand gate's high
        lo = {inst for inst, pin in out.nets.get("stand_in_lo", []) if inst in chosen}
        self.assertEqual(lo, {inst for inst, typ in chosen.items() if typ == NOR})
        hi = {inst for inst, pin in out.nets["stand_in_hi"] if inst in chosen}
        self.assertEqual(hi, {inst for inst, typ in chosen.items() if typ != NOR})
        self.assertEqual(out.cells["stand_in_tie"], TIE)
        self.assertEqual([t for t in out.cells.values()].count(TIE), 1)


class RebalancedTileTest(unittest.TestCase):
    def test_a_design_on_the_rebalanced_tile(self):
        tile = load_tile(NAND2B)
        f = build_fabric(tile, 1, 1)                  # 25 inverters, 67 nand2, 9 flip-flops with a reset only
        pins = plan(f.die_w, f.die_h)
        dff = P + "dfrtp_1"
        n = chain(40, {f"f{k}": dff for k in range(3)},
                  {"clk": [(None, "clk")] + [(f"f{k}", "CLK") for k in range(3)],
                   "rst_n": [(None, "rst_n")] + [(f"f{k}", "RESET_B") for k in range(3)],
                   **{f"q{k}": [(f"f{k}", "Q")] for k in range(3)}})
        for k in range(3):
            n.nets[f"n{k}"].append((f"f{k}", "D"))
        n = Netlist(n.name, n.path, n.cells, {**n.ports, "clk": "INPUT", "rst_n": "INPUT"}, n.nets)
        placed, chosen = fit(f, pins, n)
        self.assertEqual(len(chosen), 29)             # 11 of 25 inverters and 29 of 67 nand gates in use
        pl = constructive(f, pins, placed)
        lay = layout(f, pins)
        spec = clock_spec(pins)
        tree = build_clock(lay, placed, pl, spec)
        text = placed_def(f, pins, placed, pl, clock=(spec, tree), tie=True)
        self.assertEqual(len(re.findall(rf"^- f\d {dff} \+ FIXED", text, re.M)), 3)
        self.assertEqual(open_inputs(f, pl, design_nets(f, placed, pl, (spec, tree), tie=True)), [])


if __name__ == "__main__":
    unittest.main()
