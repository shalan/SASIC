import json
import os
import tempfile
import unittest

from sasic.defout import design_nets, placed_def
from sasic.fabric import build_fabric
from sasic.hold import MAX_PAD, Hold, HoldError, check_hold, pad_hold, pad_nets, read_hold, read_slacks, write_hold
from sasic.netlist import load_netlist
from sasic.pins import plan
from sasic.place import centre, clock_nets, constructive
from sasic.repair import buffer_nets, driver, free_buffers
from sasic.tie import open_inputs
from sasic.tile import load_tile

from test_netlist import P, random_design
from test_tile import NAND2


def write(d, name, text):
    path = os.path.join(d, name)
    with open(path, "w") as f:
        f.write(text)
    return path

BUF, FF = P + "buf_2", P + "dfbbp_1"


class HoldTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = build_fabric(load_tile(NAND2), 4, 4)
        cls.pins = plan(cls.f.die_w, cls.f.die_h)
        cls.n = load_netlist(random_design(100, flops=40))
        cls.pl = constructive(cls.f, cls.pins, cls.n)
        cls.repair, _ = buffer_nets(cls.f, cls.pins, cls.n, cls.pl)
        clocks = clock_nets(cls.pins, cls.n)
        # the data inputs of the design's flip-flops, as a timer names them
        cls.ends = [(inst, "D") for inst, typ in cls.n.cells.items() if typ == FF
                    for net, terms in cls.n.nets.items() if (inst, "D") in terms and net not in clocks
                    and driver(cls.f, cls.n, terms)]
        cls.net_of = {t: name for name, terms in cls.n.nets.items() for t in terms}

    def pad(self, slacks, **kw):
        return pad_hold(self.f, self.pins, self.n, self.pl, slacks, self.repair, **kw)

    def test_read_slacks(self):
        with tempfile.TemporaryDirectory() as d:
            log = write(d, "sta.log", "[INFO] something\n@@ hold_wns -0.089\n@@ hold_violation a/D -0.0887\n"
                                      "@@ hold_violation b/D -0.01\n@@ hold_violation a/D -0.2\n")
            self.assertEqual(read_slacks(log), {"a/D": -0.2, "b/D": -0.01})
            plain = write(d, "slacks.txt", "# endpoint slack\na/D -0.05\n\nb/D 0.3\na/D -0.01\n")
            self.assertEqual(read_slacks(plain), {"a/D": -0.05, "b/D": 0.3})
            self.assertEqual(read_slacks(write(d, "none.txt", "")), {})
            for text in ("a/D\n", "a/D soon\n", "a/D -0.1 ns\n"):
                with self.assertRaisesRegex(HoldError, "expected an endpoint and its hold slack in ns, not "):
                    read_slacks(write(d, "bad.txt", text))

    def test_buffers_cover_the_slack(self):
        (a, _), (b, _), (c, _), (d, _) = self.ends[:4]
        hold, report = self.pad({f"{a}/D": -0.05, f"{b}/D": -0.25, f"{c}/D": 0.02, f"{d}/D": -5.0})
        # one buffer a 0.1 ns, rounded up; the worst first; an endpoint that passes is left alone
        self.assertEqual(report, [(f"{d}/D", -5.0, MAX_PAD), (f"{b}/D", -0.25, 3), (f"{a}/D", -0.05, 1)])
        self.assertEqual(list(hold.pads), [(d, "D"), (b, "D"), (a, "D")])
        self.assertEqual([len(v) for v in hold.pads.values()], [MAX_PAD, 3, 1])
        self.assertEqual(check_hold(self.f, self.pins, self.n, self.pl, hold, self.repair), [])
        # free buffer cells, none a repair's, none twice
        used = hold.buffers()
        self.assertEqual(len(set(used)), len(used))
        self.assertTrue(set(used) <= set(free_buffers(self.f, self.pl)) - set(self.repair.buffers(self.n)))
        self.assertTrue(all(self.f.cells[x].type == BUF for x in used))
        # the worst endpoint chose first, so its nearest buffer is the nearest free one, and it is the last on
        # the signal's way
        x, y = centre(self.f, self.f.cells[self.pl[d]])
        free = set(free_buffers(self.f, self.pl)) - set(self.repair.buffers(self.n))
        dist = lambda name: sum(abs(p - q) for p, q in zip(centre(self.f, self.f.cells[name]), (x, y)))
        self.assertEqual(dist(hold.pads[d, "D"][-1]), min(map(dist, free)))
        self.assertEqual([dist(v) for v in hold.pads[d, "D"]], sorted((dist(v) for v in hold.pads[d, "D"]), reverse=True))

    def test_margin_and_delay(self):
        (a, _), (b, _) = self.ends[:2]
        slacks = {f"{a}/D": 0.03, f"{b}/D": -0.1}
        hold, report = self.pad(slacks, margin=0.1)
        self.assertEqual(report, [(f"{b}/D", -0.1, 2), (f"{a}/D", 0.03, 1)])
        hold, report = self.pad(slacks, per_buffer=0.05, most=1)
        self.assertEqual(report, [(f"{b}/D", -0.1, 1)])
        self.assertEqual(self.pad(slacks, per_buffer=0.05)[1], [(f"{b}/D", -0.1, 2)])
        for kw in ({"per_buffer": 0}, {"most": 0}):
            with self.assertRaisesRegex(HoldError, "a buffer's delay has to be above 0 ns"):
                self.pad(slacks, **kw)

    def test_a_second_pass_adds_to_the_first(self):
        (a, _), (b, _), (c, _) = self.ends[:3]
        first, _ = self.pad({f"{a}/D": -0.15, f"{b}/D": -0.05})
        again, report = self.pad({f"{a}/D": -0.02, f"{c}/D": -0.1}, base=first)
        self.assertEqual(report, [(f"{c}/D", -0.1, 1), (f"{a}/D", -0.02, 1)])
        # what the first pass gave stays, last on the signal's way
        self.assertEqual(again.pads[b, "D"], first.pads[b, "D"])
        self.assertEqual(again.pads[a, "D"][1:], first.pads[a, "D"])
        self.assertEqual(len(again.pads[a, "D"]), 3)
        self.assertEqual(len(set(again.buffers())), len(again.buffers()))
        self.assertEqual(check_hold(self.f, self.pins, self.n, self.pl, again, self.repair), [])
        self.assertEqual(len(first.pads[a, "D"]), 2)
        # an endpoint with the most buffers gets no more
        full, _ = self.pad({f"{a}/D": -5.0})
        more, report = self.pad({f"{a}/D": -1.0}, base=full)
        self.assertEqual(report, [(f"{a}/D", -1.0, f"it has {MAX_PAD} buffers in front of it already")])
        self.assertEqual(more, full)

    def test_endpoints_that_are_left(self):
        (a, _) = self.ends[0]
        clock = next(iter(clock_nets(self.pins, self.n)))
        ck = next((c, p) for c, p in self.n.nets[clock] if c is not None)
        bare = a.replace("$", "")
        hold, report = self.pad({"nobody/D": -0.1, "out_0": -0.1, f"{a}/Q": -0.1, f"{a}/SET_B": -0.1,
                                 f"{ck[0]}/{ck[1]}": -0.3, f"{bare}/D": -0.2})
        why = {end: w for end, _, w in report}
        self.assertEqual(why["nobody/D"], "it is not a pin of a cell of the design")
        self.assertEqual(why["out_0"], "it is not a pin of a cell of the design")
        self.assertEqual(why[f"{a}/Q"], "it is not an input")
        self.assertEqual(why[f"{a}/SET_B"], "nothing drives it")
        self.assertEqual(why[f"{ck[0]}/{ck[1]}"], "it is on the clock")
        self.assertEqual(why.get(f"{bare}/D", "it is not a pin of a cell of the design"),
                         "it is not a pin of a cell of the design")
        self.assertEqual(hold.pads, {})

    def test_names_as_openroad_writes_them(self):
        # Yosys escapes; OpenROAD drops the backslashes
        n = load_netlist(random_design(20, flops=4))
        cells = {inst.replace("$g$", "\\cpu.$g$"): typ for inst, typ in n.cells.items()}
        nets = {k: [(c.replace("$g$", "\\cpu.$g$") if c else c, p) for c, p in v] for k, v in n.nets.items()}
        n2 = type(n)(n.name, n.path, cells, n.ports, nets)
        pl = constructive(self.f, self.pins, n2)
        ff = next(i for i, t in cells.items() if t == FF and driver(self.f, n2, next(v for v in nets.values() if (i, "D") in v)))
        hold, report = pad_hold(self.f, self.pins, n2, pl, {ff.replace("\\", "") + "/D": -0.05})
        self.assertEqual(list(hold.pads), [(ff, "D")])

    def test_when_buffers_run_out(self):
        f = build_fabric(load_tile(NAND2), 1, 1)
        pins = plan(f.die_w, f.die_h)
        n = load_netlist(random_design(10, flops=4))
        pl = constructive(f, pins, n)
        ends = [inst for inst, typ in n.cells.items() if typ == FF]
        free = len(free_buffers(f, pl))
        self.assertEqual(free, 1)
        hold, report = pad_hold(f, pins, n, pl, {f"{ends[0]}/D": -0.4, f"{ends[1]}/D": -0.3})
        # the worst gets what there is, which is less than it needs
        self.assertEqual([r[2] for r in report], [1, "no buffer is free"])

    def test_nets(self):
        (a, _), (b, _) = self.ends[:2]
        hold, _ = self.pad({f"{a}/D": -0.25, f"{b}/D": -0.05})
        before = design_nets(self.f, self.n, self.pl, repair=self.repair)
        after = pad_nets(self.f, before, hold)
        chain = hold.pads[a, "D"]
        src = next(k for k, v in before.items() if (a, "D") in v)
        # the endpoint left its net and the first buffer took its place
        self.assertEqual(after[src], [(chain[0], "A") if t == (a, "D") else t for t in before[src]])
        self.assertEqual(after[f"{src}_{chain[0]}"], [(chain[0], "X"), (chain[1], "A")])
        self.assertEqual(after[f"{src}_{chain[1]}"], [(chain[1], "X"), (chain[2], "A")])
        self.assertEqual(after[f"{src}_{chain[2]}"], [(chain[2], "X"), (a, "D")])
        # the chain's nets come right after the net they pad, and nothing else moved
        names = list(after)
        k = names.index(src)
        self.assertEqual(names[k + 1:k + 4], [f"{src}_{c}" for c in chain])
        self.assertEqual([x for x in names if x in before], list(before))
        self.assertEqual(len(after), len(before) + 4)
        # every term is on one net still, and every net has one driver
        terms = [t for v in after.values() for t in v]
        self.assertEqual(len(terms), len(set(terms)))
        self.assertEqual(len(terms), sum(map(len, before.values())) + 2 * 4)
        # with nothing to pad the nets are the same
        self.assertEqual(pad_nets(self.f, before, Hold(0.1, {})), before)

    def test_def(self):
        (a, _) = self.ends[0]
        hold, _ = self.pad({f"{a}/D": -0.15})
        text = placed_def(self.f, self.pins, self.n, self.pl, repair=self.repair, tie=True, hold=hold)
        chain = hold.pads[a, "D"]
        src = self.net_of[a, "D"]
        self.assertIn(f"- {src}_{chain[1]} ( {chain[1]} X ) ( {a} D ) ;", text)
        self.assertIn(f"- {src}_{chain[0]} ( {chain[0]} X ) ( {chain[1]} A ) ;", text)
        # the buffers' inputs are no longer open, so tie-off leaves them be
        nets = design_nets(self.f, self.n, self.pl, repair=self.repair, tie=True, hold=hold)
        self.assertEqual(open_inputs(self.f, self.pl, nets), [])
        tied = {t for k, v in nets.items() if k.startswith("tie_") for t in v[1:]}
        self.assertFalse({(c, "A") for c in chain} & tied)

    def test_file(self):
        (a, _), (b, _) = self.ends[:2]
        hold, _ = self.pad({f"{a}/D": -0.25, f"{b}/D": -0.05})
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hold.json")
            write_hold(path, self.n, hold)
            read = lambda p=path: read_hold(p, self.f, self.pins, self.n, self.pl, self.repair)
            self.assertEqual(read(), hold)
            with open(path) as fh:
                doc = json.load(fh)
            self.assertEqual(doc["pads"][0], {"cell": b if hold.pads and list(hold.pads)[0] == (b, "D") else a,
                                              "pin": "D", "buffers": list(hold.pads.values())[0]})

            def broken(change, message):
                bad = json.loads(json.dumps(doc))
                change(bad)
                p = write(d, "bad.json", json.dumps(bad))
                with self.assertRaisesRegex(HoldError, message):
                    read(p)

            broken(lambda x: x.update(design="other"), "made for other, not for sasic_top")
            broken(lambda x: x.pop("pads"), "not a padding written by sasic hold")
            broken(lambda x: x["pads"].append(x["pads"][0]), "an endpoint is padded twice")
            broken(lambda x: x["pads"][0].update(pin="Q"), "/Q is not an input of a cell of the design")
            broken(lambda x: x["pads"][0].update(pin="SET_B"), "/SET_B: nothing drives it")
            broken(lambda x: x["pads"][0].update(buffers=[]), "has no buffer in front of it")
            broken(lambda x: x["pads"][1].update(buffers=x["pads"][0]["buffers"][:1]), "already pads another endpoint")
            broken(lambda x: x["pads"][0].update(buffers=["T0Y0__R0_I2L"]), "T0Y0__R0_I2L is not a free buffer cell")
            taken = self.repair.buffers(self.n)
            if taken:
                broken(lambda x: x["pads"][0].update(buffers=taken[:1]), f"{taken[0]} is not a free buffer cell")
            with self.assertRaisesRegex(HoldError, "not JSON"):
                read(write(d, "bad.json", "{"))


if __name__ == "__main__":
    unittest.main()
