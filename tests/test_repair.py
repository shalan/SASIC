import json
import os
import tempfile
import re
import unittest

from sasic.fabric import build_fabric
from sasic.netlist import Netlist, load_netlist
from sasic.pins import plan
from sasic.place import clock_nets, constructive
from sasic.repair import (MAX_FANOUT, Repair, RepairError, apply, buffer_nets, check_repair, driver, free_buffers,
                          read_repair, write_repair)
from sasic.tile import load_tile

from test_netlist import P, random_design
from test_tile import NAND2, write

NAND, INV, BUF, FF, TIE = (P + n for n in ("nand2_2", "inv_2", "buf_2", "dfbbp_1", "conb_1"))


def leaves(pieces, net, buffers):
    """the terms a repaired net reaches once every buffer on the way is looked through"""
    out = []
    for cell, pin in pieces[net][1:]:
        if cell in buffers:
            out += leaves(pieces, next(name for name, terms in pieces.items() if terms[0][0] == cell), buffers)
        else:
            out.append((cell, pin))
    return out


def fan(driver_type, out_pin, loads, port=None):
    """a design of one driver and ``loads`` inverters on its output, each inverter driving nothing"""
    cells = {f"u{k}": INV for k in range(loads)}
    terms = [(f"u{k}", "A") for k in range(loads)]
    if port:
        return Netlist("fan", "fan.json", cells, {port: "INPUT"}, {port: [(None, port)] + terms})
    cells["d"] = driver_type
    return Netlist("fan", "fan.json", cells, {}, {"wide": [("d", out_pin)] + terms})


class RepairTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = build_fabric(load_tile(NAND2), 4, 4)
        cls.pins = plan(cls.f.die_w, cls.f.die_h)
        cls.n = load_netlist(random_design(100, flops=40))
        cls.pl = constructive(cls.f, cls.pins, cls.n)
        cls.repair, cls.report = buffer_nets(cls.f, cls.pins, cls.n, cls.pl)

    def place(self, n, cols=4, rows=4):
        f = self.f if (cols, rows) == (4, 4) else build_fabric(load_tile(NAND2), cols, rows)
        pins = self.pins if f is self.f else plan(f.die_w, f.die_h)
        return f, pins, constructive(f, pins, n)

    def test_driver(self):
        self.assertEqual(driver(self.f, self.n, self.n.nets["rst_n"]), (None, "rst_n"))
        self.assertEqual(driver(self.f, self.n, [("$g$0", "A"), ("$g$1", "Y")]), ("$g$1", "Y"))
        self.assertEqual(driver(self.f, self.n, [("$g$100", "D"), ("$g$101", "Q_N")]), ("$g$101", "Q_N"))
        self.assertIsNone(driver(self.f, self.n, [("$g$0", "A"), (None, "out_0")]))
        # a buffer of a repair is known by its fabric cell
        self.assertEqual(driver(self.f, self.n, [("$g$0", "A"), ("T0Y0__R2_B2R", "X")]), ("T0Y0__R2_B2R", "X"))

    def test_free_buffers_are_the_ones_the_design_does_not_use(self):
        free = free_buffers(self.f, self.pl)
        self.assertEqual(len(free), 16 * 5 - 4)
        self.assertEqual({self.f.cells[c].type for c in free}, {BUF})
        self.assertFalse(set(free) & set(self.pl.values()))

    def test_the_reset_is_repeated_and_the_clock_is_not(self):
        # 40 flip-flops are on both; the clock is the clock tree's
        self.assertEqual(len(self.n.nets["clk"]), 41)
        self.assertEqual(clock_nets(self.pins, self.n), {"clk"})
        self.assertEqual([r[:2] for r in self.report], [("rst_n", 40)])
        self.assertEqual(list(self.repair.nets), ["rst_n"])
        # 40 loads at 16 a buffer: three buffers under the pin
        pieces = self.repair.nets["rst_n"]
        self.assertEqual(self.report[0][2], 3)
        self.assertEqual(list(pieces)[0], "rst_n")
        self.assertEqual(pieces["rst_n"][0], (None, "rst_n"))
        buffers = self.repair.buffers(self.n)
        self.assertEqual(pieces["rst_n"][1:], [(b, "A") for b in buffers])
        self.assertEqual(sorted(pieces), sorted(["rst_n"] + [f"rst_n_{b}" for b in buffers]))
        for b in buffers:
            self.assertEqual(pieces[f"rst_n_{b}"][0], (b, "X"))
            self.assertIn(b, free_buffers(self.f, self.pl))

    def test_every_net_is_within_the_limit_and_keeps_its_loads(self):
        for limit in (16, 12, 8):
            repair, report = buffer_nets(self.f, self.pins, self.n, self.pl, limit)
            self.assertTrue(all(isinstance(what, int) for _, _, what in report), report)
            self.assertEqual(check_repair(self.f, self.pins, self.n, self.pl, repair), [])
            buffers = set(repair.buffers(self.n))
            self.assertEqual(len(buffers), sum(what for _, _, what in report))
            nets = apply(self.n.nets, repair)
            for name, terms in nets.items():
                if name != "clk":
                    self.assertLessEqual(len(terms) - 1, limit, name)
            for net, pieces in repair.nets.items():
                drv = driver(self.f, self.n, self.n.nets[net])
                self.assertEqual(pieces[net][0], drv)
                self.assertEqual(sorted(leaves(pieces, net, buffers), key=repr),
                                 sorted((t for t in self.n.nets[net] if t != drv), key=repr))
            # the nets nothing was done to are the design's, in the design's order
            self.assertEqual([k for k in nets if k in self.n.nets], list(self.n.nets))
            self.assertEqual({k: v for k, v in nets.items() if k not in repair.nets and k in self.n.nets},
                             {k: v for k, v in self.n.nets.items() if k not in repair.nets})

    def test_repair_is_repeatable(self):
        again, report = buffer_nets(self.f, self.pins, self.n, self.pl)
        self.assertEqual((again, report), (self.repair, self.report))

    def test_a_buffer_sits_among_its_loads(self):
        # each buffer is nearer the middle of what it drives than the fabric is wide
        pieces = self.repair.nets["rst_n"]
        for b in self.repair.buffers(self.n):
            loads = [self.f.cells[self.pl[c]] for c, _ in pieces[f"rst_n_{b}"][1:]]
            mx = sum(c.llx for c in loads) / len(loads)
            my = sum(c.lly for c in loads) / len(loads)
            cell = self.f.cells[b]
            self.assertLess(abs(cell.llx - mx) + abs(cell.lly - my), self.f.die_w / 2)

    def test_a_weak_driver_gets_the_lower_limit(self):
        # a flip-flop drives 8 at most, an inverter the general 16
        for typ, pin, limit in ((FF, "Q", 8), (INV, "Y", 16)):
            n = fan(typ, pin, 12)
            f, pins, pl = self.place(n)
            repair, report = buffer_nets(f, pins, n, pl)
            if limit == 16:
                self.assertEqual((repair.nets, report), ({}, []))
                continue
            self.assertEqual(report, [("wide", 12, 2)])
            self.assertEqual([len(t) - 1 for t in repair.nets["wide"].values()], [2, 6, 6])
            self.assertEqual(check_repair(f, pins, n, pl, repair), [])

    def test_two_levels_of_buffers(self):
        n = fan(None, None, 40, port="in_0")
        f, pins, pl = self.place(n)
        repair, report = buffer_nets(f, pins, n, pl, 4)
        # 40 loads at 4 take two levels: three buffers under the pin, each driving four, each of those 3 or 4 loads
        self.assertEqual(report, [("in_0", 40, 15)])
        pieces = repair.nets["in_0"]
        buffers = set(repair.buffers(n))
        self.assertEqual(len(pieces["in_0"]) - 1, 3)
        for cell, _ in pieces["in_0"][1:]:
            under = next(t for t in pieces.values() if t[0][0] == cell)[1:]
            self.assertEqual((len(under), {c in buffers for c, _ in under}), (4, {True}))
        self.assertEqual(sorted(len(t) - 1 for t in pieces.values()), [3] * 9 + [4] * 7)
        self.assertEqual(check_repair(f, pins, n, pl, repair), [])

    def test_nets_are_left_and_reported_when_the_buffers_run_out(self):
        n = Netlist("two", "two.json", {f"u{k}": INV for k in range(16)}, {"in_0": "INPUT", "in_1": "INPUT"},
                    {"in_1": [(None, "in_1")] + [(f"u{k}", "A") for k in range(9, 16)],
                     "in_0": [(None, "in_0")] + [(f"u{k}", "A") for k in range(9)]})
        f, pins, pl = self.place(n, 1, 1)
        repair, report = buffer_nets(f, pins, n, pl, 3)
        # the wider net goes first and takes three of the tile's five buffers; the other needs three too
        self.assertEqual(report, [("in_0", 9, 3), ("in_1", 7, "it needs 3 buffers and 2 are free")])
        self.assertEqual(list(repair.nets), ["in_0"])
        self.assertEqual(check_repair(f, pins, n, pl, repair), [])

    def test_constants_and_undriven_nets_are_left(self):
        n = fan(TIE, "LO", 20)
        n.nets["loose"] = [(f"u{k}", "Y") for k in range(0)] + [(f"v{k}", "A") for k in range(18)]
        n.cells.update({f"v{k}": INV for k in range(18)})
        f, pins, pl = self.place(n)
        repair, report = buffer_nets(f, pins, n, pl)
        self.assertEqual(report, [("wide", 20, "it is a constant"), ("loose", 18, "nothing drives it")])
        self.assertEqual(repair.nets, {})

    def test_what_cannot_be_repaired_at_all(self):
        with self.assertRaisesRegex(RepairError, "^the fanout limit has to be at least 2, not 1$"):
            buffer_nets(self.f, self.pins, self.n, self.pl, 1)
        with open(NAND2) as fh:
            text = fh.read()
        # without the stand-in that names the inverter's pins, so that taking them away leaves a tile that loads
        text, n = re.subn(r",\n +stands_in: \{[^\n]*\} \}", " }", text)
        self.assertEqual(n, 1)
        for change, message in (
                ("buffer: true, ", r"small.yaml: no cell type is marked buffer: true"),
                ("pins: { A: input, Y: output }", rf"small.yaml: cell_definitions.{INV} needs pins")):
            self.assertEqual(text.count(change), 1)
            f = build_fabric(load_tile(write(text.replace(change, ""))), 4, 4)
            with self.assertRaisesRegex(RepairError, message):
                buffer_nets(f, self.pins, self.n, self.pl)

    def test_check_repair_names_what_is_wrong(self):
        check = lambda nets, limit=16: check_repair(self.f, self.pins, self.n, self.pl, Repair(limit, nets))
        pieces = self.repair.nets["rst_n"]
        b0, b1, _ = self.repair.buffers(self.n)
        swap = lambda old, new: {k: [new if t == old else t for t in v] for k, v in pieces.items()}
        self.assertEqual(check({"rst_n": pieces}), [])
        self.assertEqual(check({"reset": pieces}), ["reset is not a net of the design"])
        self.assertEqual(check({"clk": {"clk": self.n.nets["clk"]}}), ["clk is a clock net, which the clock tree buffers"])
        self.assertEqual(check({"rst_n": {k: v for k, v in pieces.items() if k != "rst_n"}}),
                         ["rst_n: none of its pieces keeps its name"])
        self.assertEqual(check({"rst_n": pieces}, 8)[0], f"rst_n_{b0} has {len(pieces[f'rst_n_{b0}']) - 1} loads, over the limit 8")
        last = pieces[f"rst_n_{b0}"][-1]
        dropped = {k: [t for t in v if t != last] for k, v in pieces.items()}
        self.assertEqual(check({"rst_n": dropped}), ["rst_n: its pieces do not join exactly what the net joins"])
        used = self.pl["$o$0"]
        self.assertEqual(check({"rst_n": swap((b0, "A"), (used, "A"))})[0],
                         f"rst_n: {used} is not a free buffer cell of the fabric")
        self.assertIn("rst_n: a buffer has its input or its output left open",
                      check({"rst_n": {k: [t for t in v if t != (b0, "A")] for k, v in pieces.items()}}))
        renamed = {("clk" if k == f"rst_n_{b0}" else k): v for k, v in pieces.items()}
        self.assertEqual(check({"rst_n": renamed}), ["rst_n: its piece clk has the name of another net or of a pin"])
        # two buffers that feed each other are cut off from the driver
        loop = dict(pieces)
        loop["rst_n"] = [t for t in pieces["rst_n"] if t not in ((b0, "A"), (b1, "A"))]
        loop[f"rst_n_{b0}"] = pieces[f"rst_n_{b0}"] + [(b1, "A")]
        loop[f"rst_n_{b1}"] = pieces[f"rst_n_{b1}"] + [(b0, "A")]
        self.assertEqual(check({"rst_n": loop}, 20), ["rst_n: not every piece is reached from its driver"])

    def test_repair_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.json")
            write_repair(path, self.n, self.repair)
            with open(path) as fh:
                doc = json.load(fh)
            self.assertEqual((doc["design"], doc["max_fanout"], list(doc["nets"])), ("sasic_top", MAX_FANOUT, ["rst_n"]))
            self.assertEqual(doc["nets"]["rst_n"]["rst_n"][0], [None, "rst_n"])
            self.assertEqual(read_repair(path, self.f, self.pins, self.n, self.pl), self.repair)

            # the design with one flip-flop fewer: the repair names a cell it does not have
            other = load_netlist(random_design(100, flops=39))
            with self.assertRaisesRegex(RepairError, f"^{path}: not a repair of sasic_top as placed: "
                                                     r"rst_n_\S+: \$g\$139 is not a free buffer cell of the fabric$"):
                read_repair(path, self.f, self.pins, other, constructive(self.f, self.pins, other))
            for text in ("nets: 3\n", '{"nets": {}}', '{"max_fanout": "16", "nets": {}}',
                         '{"max_fanout": 16, "nets": {"a": {"a": [["u", "A", "B"]]}}}', '{"max_fanout": 16, "nets": [1]}'):
                with open(path, "w") as fh:
                    fh.write(text)
                with self.assertRaisesRegex(RepairError, f"^{path}: not a repair written by sasic repair"):
                    read_repair(path, self.f, self.pins, self.n, self.pl)


if __name__ == "__main__":
    unittest.main()
