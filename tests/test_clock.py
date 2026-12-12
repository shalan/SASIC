import json
import os
import tempfile
import unittest

from sasic.clock import (ClockError, ClockSpec, Tree, buffer_pins, build_clock, check_tree, clock_sinks, clock_spec,
                         drives, layout, metrics, missed, read_tree, split_net, write_tree)
from sasic.fabric import build_fabric
from sasic.hungarian import assign
from sasic.netlist import Netlist, load_netlist
from sasic.pins import plan
from sasic.place import constructive
from sasic.tile import TileError, load_tile

from test_netlist import P, random_design
from test_tile import NAND2, SMALL, write


class HungarianTest(unittest.TestCase):
    def test_smallest_total(self):
        self.assertEqual(assign([[4, 1, 3], [2, 0, 5], [3, 2, 2]]), [1, 0, 2])
        self.assertEqual(assign([[9, 1, 9, 9], [1, 9, 9, 9]]), [1, 0])
        self.assertEqual(assign([]), [])
        with self.assertRaisesRegex(ValueError, "2 rows but only 1 columns"):
            assign([[1], [2]])


class ClockTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = build_fabric(load_tile(NAND2), 4, 4)
        cls.pins = plan(cls.f.die_w, cls.f.die_h)
        cls.lay = layout(cls.f, cls.pins)
        cls.n = load_netlist(random_design(100, flops=40))
        cls.pl = constructive(cls.f, cls.pins, cls.n)
        cls.spec = clock_spec(cls.pins, fanout=4)
        cls.tree = build_clock(cls.lay, cls.n, cls.pl, cls.spec)

    def test_the_spec_is_for_the_fabrics_clock_pin(self):
        self.assertEqual(self.spec, ClockSpec("clk", 4, 0, None, None))
        self.assertEqual(clock_spec(self.pins).fanout, 16)
        with self.assertRaisesRegex(ClockError, "the fanout has to be at least 2, not 1"):
            clock_spec(self.pins, fanout=1)
        with self.assertRaisesRegex(ClockError, "the fabric has 0 clock pins"):
            clock_spec([p for p in self.pins if p.name != "clk"])

    def test_sinks_are_the_cells_on_the_clock_net(self):
        self.assertEqual(clock_sinks(self.n, self.spec), sorted(f"$g${k}" for k in range(100, 140)))
        self.assertEqual(clock_sinks(Netlist("d", "d.json", {}, {}, {}), self.spec), [])

    def test_the_tree_is_legal(self):
        self.assertEqual(check_tree(self.lay, self.n, self.pl, self.spec, self.tree), [])
        table = drives(self.tree, self.spec)
        self.assertLessEqual(max(len(v) for v in table.values()), 4)
        loads = [x for v in table.values() for x in v]
        self.assertEqual(sorted(x for x in loads if x not in table), clock_sinks(self.n, self.spec))
        self.assertEqual(sorted(x for x in loads if x in table), sorted(set(table) - {"clk"}))
        for cell in set(table) - {"clk"}:
            self.assertEqual(self.f.cells[cell].role, "clock")
        m = metrics(self.lay, self.pl, self.spec, self.tree)
        # 40 sinks at 4 a buffer take two levels of buffers
        self.assertEqual((m["depth"], m["buffers"]), (2, len(table) - 1))

    def test_building_is_repeatable(self):
        again = build_clock(self.lay, self.n, self.pl, self.spec)
        self.assertEqual((again.nodes, again.edges), (self.tree.nodes, self.tree.edges))
        # the tree this version builds; a change here is a change in what every user gets
        m = metrics(self.lay, self.pl, self.spec, self.tree)
        self.assertEqual((m["wire"], m["skew"], m["latency"]), GOLDEN)

    def test_metrics_by_hand(self):
        a, b, buf = "T0Y0__R3_DFL", "T3Y3__R7_DFR", "T1Y1__R0_CB"
        n = Netlist("two", "two.json", {"u": P + "dfbbp_1", "v": P + "dfbbp_1"}, {"clk": "INPUT"},
                    {"clk": [(None, "clk"), ("u", "CLK"), ("v", "CLK")]})
        tree = Tree([("r", "root", None), ("b0", "buf", buf), ("s0", "sink", "u"), ("s1", "sink", "v")],
                    [("r", "b0"), ("b0", "s0"), ("b0", "s1")])
        spec = clock_spec(self.pins, fanout=4, bufdelay=5000)
        pl = {"u": a, "v": b}
        self.assertEqual(check_tree(self.lay, n, pl, spec, tree), [])
        at = lambda name: (self.lay.cells[name].x, self.lay.cells[name].y)
        d = lambda p, q: abs(p[0] - q[0]) + abs(p[1] - q[1])
        pin = (self.lay.pins["clk"].x, self.lay.pins["clk"].y)
        to_buf, to_a, to_b = d(pin, at(buf)), d(at(buf), at(a)), d(at(buf), at(b))
        self.assertEqual(metrics(self.lay, pl, spec, tree),
                         {"wire": to_buf + to_a + to_b, "skew": abs(to_a - to_b),
                          "latency": to_buf + 5000 + max(to_a, to_b), "depth": 1, "buffers": 1})

    def test_a_limit_on_skew_is_worked_towards_and_reported(self):
        free = metrics(self.lay, self.pl, self.spec, self.tree)
        tight = clock_spec(self.pins, fanout=4, max_skew=free["skew"] // 2)
        tree = build_clock(self.lay, self.n, self.pl, tight)
        self.assertEqual(check_tree(self.lay, self.n, self.pl, tight, tree), [])
        m = metrics(self.lay, self.pl, tight, tree)
        self.assertLess(m["skew"], free["skew"])
        self.assertEqual(missed(tight, m), [] if m["skew"] <= tight.max_skew else
                         [f"skew {m['skew']} is over the limit {tight.max_skew}"])
        impossible = clock_spec(self.pins, fanout=4, max_skew=0, max_latency=1000)
        m = metrics(self.lay, self.pl, impossible, build_clock(self.lay, self.n, self.pl, impossible))
        self.assertEqual(missed(impossible, m), [f"skew {m['skew']} is over the limit 0",
                                                 f"latency {m['latency']} is over the limit 1000"])

    def test_a_design_without_a_clock(self):
        n = load_netlist(random_design(20))
        pl = constructive(self.f, self.pins, n)
        tree = build_clock(self.lay, n, pl, self.spec)
        self.assertEqual((tree.nodes, tree.edges), ([("r", "root", None)], []))
        self.assertEqual(check_tree(self.lay, n, pl, self.spec, tree), [])
        self.assertEqual(split_net(self.f, n, self.spec, tree), n.nets)

    def test_too_few_clock_cells(self):
        with self.assertRaisesRegex(ClockError, r"^the tree needs \d+ buffers and the fabric has 32 clock cells$"):
            build_clock(self.lay, self.n, self.pl, clock_spec(self.pins, fanout=2))

    def test_check_tree_names_what_is_wrong(self):
        nodes, edges = list(self.tree.nodes), list(self.tree.edges)
        check = lambda nodes, edges: check_tree(self.lay, self.n, self.pl, self.spec, Tree(nodes, edges))
        buf = next(i for i, (_, k, _) in enumerate(nodes) if k == "buf")
        bid, _, cell = nodes[buf]
        other = next(r for _, k, r in nodes[buf + 1:] if k == "buf")
        swapped = lambda ref: nodes[:buf] + [(bid, "buf", ref)] + nodes[buf + 1:]
        self.assertEqual(check(swapped("T0Y0__R0_N2L_0"), edges), ["T0Y0__R0_N2L_0 is not a clock cell of the fabric"])
        self.assertEqual(check(swapped(other), edges), [f"two buffers on {other}"])
        sink = next(i for i, k, _ in nodes if k == "sink")
        ref = next(r for i, _, r in nodes if i == sink)
        self.assertEqual(check([x for x in nodes if x[0] != sink], [e for e in edges if e[1] != sink]),
                         ["the sinks are not exactly the cells on the net of clk"])
        self.assertEqual(check(nodes, edges + [("r", sink)]), [f"{ref} has two drivers"])
        # straight from the pin: one buffer fewer before this sink than before the others
        self.assertEqual(check(nodes, [("r", c) if c == sink else (p, c) for p, c in edges]),
                         ["sinks are reached through different numbers of buffers: [0, 2]"])
        loose = clock_spec(self.pins, fanout=3)
        self.assertRegex(check_tree(self.lay, self.n, self.pl, loose, self.tree)[0], r" drives 4, over the fanout 3$")

    def test_the_clock_net_is_cut_at_every_buffer(self):
        nets = split_net(self.f, self.n, self.spec, self.tree)
        table = drives(self.tree, self.spec)
        self.assertEqual(list(nets)[0], "clk")
        self.assertEqual(nets["clk"], [(None, "clk")] + [(b, "A") for b in table["clk"]])
        for buf in set(table) - {"clk"}:
            self.assertEqual(nets[f"clk_{buf}"], [(buf, "X")] + [(x, "A" if x in table else "CLK") for x in table[buf]])
        self.assertEqual(len(nets), len(self.n.nets) + len(table) - 1)
        # every pin that was on the clock is on exactly one of the cut nets, and the other nets are as they were
        cut = [t for name, terms in nets.items() if name not in self.n.nets or name == "clk" for t in terms]
        self.assertEqual(sorted(t for t in cut if t[1] == "CLK"), sorted(t for t in self.n.nets["clk"] if t[0]))
        self.assertEqual({k: v for k, v in nets.items() if k in self.n.nets and k != "clk"},
                         {k: v for k, v in self.n.nets.items() if k != "clk"})

    def test_a_cut_net_never_takes_a_name_the_design_uses(self):
        buf = drives(self.tree, self.spec)["clk"][0]
        nets = dict(self.n.nets)
        nets[f"clk_{buf}"] = [("$g$0", "Y")]
        n = Netlist(self.n.name, self.n.path, self.n.cells, self.n.ports, nets)
        cut = split_net(self.f, n, self.spec, self.tree)
        self.assertEqual(cut[f"clk_{buf}"], [("$g$0", "Y")])
        self.assertEqual(cut[f"clk_{buf}_1"][0], (buf, "X"))

    def test_the_tile_names_the_buffers_pins(self):
        self.assertEqual(buffer_pins(self.f), {P + "clkbuf_4": ("A", "X")})
        small = build_fabric(load_tile(write(SMALL)))
        with self.assertRaisesRegex(ClockError, "the clock cell ck needs one input and one output pin"):
            buffer_pins(small)
        with_pins = load_tile(write(SMALL.replace("role: clock }", "role: clock, pins: { I: input, Z: output } }")))
        self.assertEqual(buffer_pins(build_fabric(with_pins)), {"ck": ("I", "Z")})
        bad = write(SMALL.replace("role: clock }", "role: clock, pins: { I: in } }"))
        with self.assertRaisesRegex(TileError, r"cell_definitions.ck.pins must map each pin to input, output, hi or lo"):
            load_tile(bad)

    def test_tree_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.json")
            write_tree(path, self.n, self.spec, self.tree)
            with open(path) as fh:
                doc = json.load(fh)
            self.assertEqual((doc["design"], doc["pin"], doc["fanout"]), ("sasic_top", "clk", 4))
            self.assertEqual(doc["drives"], drives(self.tree, self.spec))
            spec, tree = read_tree(path, self.lay, self.n, self.pl, self.pins)
            self.assertEqual(spec, self.spec)
            self.assertEqual(drives(tree, spec), drives(self.tree, self.spec))
            self.assertEqual(metrics(self.lay, self.pl, spec, tree), metrics(self.lay, self.pl, self.spec, self.tree))

            other = load_netlist(random_design(100, flops=39))
            with self.assertRaisesRegex(ClockError, f"^{path}: not a clock tree of sasic_top as placed: "
                                                    "the sinks are not exactly the cells on the net of clk$"):
                read_tree(path, self.lay, other, constructive(self.f, self.pins, other), self.pins)
            doc["pin"] = "clock"
            with open(path, "w") as fh:
                json.dump(doc, fh)
            with self.assertRaisesRegex(ClockError, f"^{path}: made for the pin clock, and the fabric's clock pin is clk"):
                read_tree(path, self.lay, self.n, self.pl, self.pins)
            for text in ("drives: 3\n", '{"drives": {}}', '{"pin": "clk", "fanout": 4, "drives": [1]}'):
                with open(path, "w") as fh:
                    fh.write(text)
                with self.assertRaisesRegex(ClockError, f"^{path}: not a clock tree written by sasic clock"):
                    read_tree(path, self.lay, self.n, self.pl, self.pins)


# wire, skew and latency of the tree for the 140-cell random design's 40 flip-flops on the 4 by 4 nand2 fabric
GOLDEN = (1634170, 61060, 193890)

if __name__ == "__main__":
    unittest.main()
