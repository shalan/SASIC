"""The SiPath plugin: its steps run on SiPath's own scheduler here. The steps that call the sasic commands run
for real; the two that drive OpenROAD get SiPath's fake session, so what is checked of them is what they ask of
OpenROAD and what they do with canned answers. Skipped when SiPath is not installed."""
import os
import re
import tempfile
import unittest

from sasic.clock import layout, read_tree
from sasic.defout import placed_def, tree_def
from sasic.fabric import build_fabric
from sasic.netlist import load_netlist
from sasic.pins import plan
from sasic.place import read_placement, wirelength
from sasic.tile import load_tile
from sasic.treewires import read_wires, routed_tree, wires_def
from sasic.vlogout import identifier, placed_verilog, tree_verilog

from test_netlist import random_design
from test_tile import NAND2
from tiles import unwired
from test_treewires import fake_route

try:
    import sipath  # noqa: F401
except ImportError:
    sipath = None

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
STEPS = ("sasic_place", "sasic_clock", "sasic_repair", "sasic_hold", "sasic_load", "sasic_route", "sasic_tree")
SUPPLIES = {"VDD": "VPWR", "VSS": "VGND"}  # SiPath's two supplies, by the names the tiles give theirs
ROUTED = "Number of violations = 0\nTotal wire length = 5210 um\nTotal number of vias = 804"


def verilog_design(gates=60, flops=30, seed=0):
    """a random design as structural Verilog, which is what SiPath takes as a netlist"""
    n = load_netlist(random_design(gates, flops=flops, seed=seed))
    conn = {}
    for net, terms in n.nets.items():
        for inst, pin in terms:
            if inst is not None:
                conn.setdefault(inst, []).append(f".{pin}({identifier(net)})")
    lines = [f"module {n.name} ({', '.join(n.ports)});"]
    lines += [f"  {d.lower()} {port};" for port, d in n.ports.items()]
    lines += [f"  wire {identifier(net)};" for net in n.nets if net not in n.ports]
    lines += [f"  {typ} {identifier(inst)} ({', '.join(conn[inst])});" for inst, typ in n.cells.items()]
    path = os.path.join(tempfile.mkdtemp(), "design.v")
    with open(path, "w") as f:
        f.write("\n".join(lines + ["endmodule"]) + "\n")
    return path


@unittest.skipIf(sipath is None, "SiPath is not installed (pip install -e '.[sipath]')")
class PluginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import sasic.sipath_plugin as plugin
        from sipath import designfile, params, registry, scores
        from sipath.design import Design
        from sipath.pdk import load as load_pdk
        from sipath.scheduler import Flow, MissingPrerequisite, StepFailed
        from sipath.tools.openroad.session import FakeSession, Result
        cls.plugin, cls.designfile, cls.params, cls.registry, cls.scores = plugin, designfile, params, registry, scores
        cls.Design, cls.Flow, cls.load_pdk = Design, Flow, staticmethod(load_pdk)
        cls.MissingPrerequisite, cls.StepFailed = MissingPrerequisite, StepFailed

        class Session(FakeSession):
            """the fake session, with a canned answer also as the command's printed output; and the reports a
            command is asked for are written, as OpenROAD writes them: SiPath takes a routing or an antenna check
            whose report is not there afterwards for one that failed to write it"""

            def run(self, script, check=True, timeout=None):
                r = super().run(script, check=check, timeout=timeout)
                for report in re.findall(r"-(?:output_drc|report_file) \{?([^\s{}]+)", script):
                    with open(report, "w"):
                        pass
                return Result(r.rc, r.value, r.value)
        cls.Session = Session

    def design(self, netlist=None, supply_names=SUPPLIES, **ext):
        settings = dict({"tile": NAND2, "cols": 3, "rows": 3}, **ext)
        return self.Design("d", "sasic_top", netlist or verilog_design(), "x.sdc", "macro", is_core=True,
                           core_utilization=0.5, supply_names=dict(supply_names), extensions={"sasic": settings})

    def flow(self, d, td, answers=None):
        """a flow whose OpenROAD sessions answer from ``answers`` (the first key found in a script wins)"""
        self.sessions = []
        base = {"isFixed": "0", "getSWires": "5997 0", "find_timing_paths": "", "::flow_timing_prep": "placement",
                "::flow_metrics": "insts 1305 wns 3.2 tns 0 whs 0.1 hpwl_um 4000 std_util 1.0",
                "getRows]": "33", "< 2} continue": "0", "detailed_route": ROUTED, "check_antennas": "Found 0 net violations"}

        def factory(w):
            self.sessions.append(self.Session(w, responses=dict(answers or {}, **{k: v for k, v in base.items()
                                                                                  if k not in (answers or {})})))
            return self.sessions[-1]
        return self.Flow(d, self.load_pdk("sky130hd", platforms="/p"), td, factory, validate_inputs=False)

    def step(self, f, name, parent=None, variants=None, fn=None, **kw):
        return f.step(name, self.registry.STEPS[fn or name], parent=parent, variants=variants, **kw).selected

    # --------------------------------------------------------------------------------------------
    def test_what_it_registers(self):
        steps = self.registry.STEPS
        for name in STEPS:
            self.assertIn(name, steps)
        self.assertEqual({n for n in STEPS if getattr(steps[n], "tool", False)},
                         {"sasic_place", "sasic_clock", "sasic_repair", "sasic_hold", "sasic_tree"})
        self.assertEqual((steps["sasic_tree"].requires, steps["sasic_tree"].provides), (set(), {"sasic_placed"}))
        self.assertEqual((steps["sasic_place"].requires, steps["sasic_place"].provides), ({"netlist"}, {"sasic_placed"}))
        self.assertEqual(steps["sasic_load"].provides, {"floorplan", "placed", "sasic_timed"})
        self.assertEqual(steps["sasic_hold"].requires, {"sasic_placed", "sasic_timed"})
        self.assertEqual((steps["sasic_route"].requires, steps["sasic_route"].provides), ({"placed"}, {"routed"}))
        # every step's own score is a registered one
        for name in STEPS:
            score = getattr(steps[name], "default_score", None)
            self.assertTrue(score is None or score in self.scores.SCORES, name)
        self.assertEqual(set(self.params.DECLARED["sasic_place"]), {"seed", "effort", "seconds"})
        # the OpenROAD steps also take SiPath's threads, the tool steps do not
        self.assertEqual(set(self.params.DECLARED["sasic_route"]),
                         {"adjustment", "min_layer_adjustment", "detailed", "iters", "max_drc", "max_antenna", "threads"})
        self.assertEqual(self.params.DECLARED["sasic_route"]["adjustment"].default, 0.2)
        self.assertIsNone(self.params.DECLARED["sasic_route"]["min_layer_adjustment"].default)
        self.assertEqual(set(self.registry.EXTENSIONS["sasic"]),
                         {"tile", "cols", "rows", "margin_sites", "margin_rows", "rings", "tie", "power",
                          "tree_wires"})
        self.assertTrue(self.registry.EXTENSIONS["sasic"]["tile"].required)
        with self.assertRaisesRegex(ValueError, "sasic_route.min_layer_adjustment"):
            self.params.check("sasic_route", {"min_layer_adjustment": 1.5})
        with self.assertRaisesRegex(ValueError, "sasic_place"):
            self.params.check("sasic_place", {"sed": 2})

    def test_the_scores(self):
        s = self.scores.SCORES
        self.assertGreater(s["sasic_wirelength"]({"sasic_wirelength_mm": 10}), s["sasic_wirelength"]({"sasic_wirelength_mm": 11}))
        self.assertIsNone(s["sasic_wirelength"]({}))
        self.assertGreater(s["sasic_skew"]({"sasic_clock_skew_um": 5, "sasic_clock_wire_mm": 9}),
                           s["sasic_skew"]({"sasic_clock_skew_um": 6, "sasic_clock_wire_mm": 1}))
        self.assertGreater(s["sasic_left"]({"sasic_left": 0, "sasic_buffers": 9}), s["sasic_left"]({"sasic_left": 1}))
        self.assertGreater(s["sasic_violations"]({"drc": 0, "wns": -1.0}), s["sasic_violations"]({"drc": 3, "wns": 2.0}))
        self.assertGreater(s["sasic_violations"]({"wns": 1.0}), s["sasic_violations"]({"wns": 0.5}))

    def test_the_fanout_limits_default_to_the_pdks(self):
        """With no limit given, sasic_clock and sasic_repair take the PDK's max_fanout, which SiPath's timing check
        counts every driver's loads against, and never more than the commands' own 16."""
        import json
        d = self.design()

        def pdk_with(limit):
            def load(*args, **kw):
                pdk = type(self).load_pdk(*args, **kw)
                pdk.constraints = {"max_fanout": limit} if limit else {}
                return pdk
            return load
        for pdks, given, want in ((None, None, 16), (10, None, 10), (30, None, 16), (10, 4, 4), (None, 12, 12)):
            with tempfile.TemporaryDirectory() as td:
                self.load_pdk = pdk_with(pdks)  # the flow's PDK, with this limit or with none
                f = self.flow(d, td)
                placed = self.step(f, "sasic_place", variants=[{"effort": 0}])
                clock = self.step(f, "sasic_clock", placed, [{"fanout": given}] if given else None)
                repair = self.step(f, "sasic_repair", clock, [{"max_fanout": given}] if given else None)
                with open(clock.outputs["sasic"]["clock"]) as fh:
                    tree = json.load(fh)
                with open(repair.outputs["sasic"]["repair"]) as fh:
                    doc = json.load(fh)
                self.assertEqual((tree["fanout"], doc["max_fanout"]), (want, want), (pdks, given))
                # an output pin is 8 loads to the step, as SiPath loads a macro's outputs, and what the flow says
                self.assertEqual(doc["pin_load"], 8)
                lighter = self.step(f, "sasic_repair_light", clock, [{"pin_load": 1}], fn="sasic_repair")
                with open(lighter.outputs["sasic"]["repair"]) as fh:
                    self.assertEqual(json.load(fh)["pin_load"], 1)
                # 30 flip-flops: the leaf buffers the limit asks for at least
                self.assertGreaterEqual(clock.metrics["sasic_clock_buffers"], -(-30 // want), (pdks, given))
        self.assertIsNone(self.params.DECLARED["sasic_clock"]["fanout"].default)
        self.assertIsNone(self.params.DECLARED["sasic_repair"]["max_fanout"].default)
        self.assertEqual(self.params.DECLARED["sasic_repair"]["pin_load"].default, 8)

    def test_a_design_file(self):
        with tempfile.TemporaryDirectory() as td:
            for name, text in (("d.v", "module sasic_top (); endmodule\n"), ("d.sdc", "")):
                with open(os.path.join(td, name), "w") as f:
                    f.write(text)
            head = ("name: d\ntop: sasic_top\npdk: sky130hd\nmode: macro\nis_core: true\ncore_utilization: 0.5\n"
                    "netlist: d.v\nsdc: d.sdc\nplugins: [sasic.sipath_plugin]\n")
            flow = ("flow:\n- step: sasic_place\n  variants: [{seed: 1}, {seed: 2}]\n- step: sasic_clock\n"
                    "- step: sasic_repair\n- step: sasic_load\n- step: sasic_hold\n- step: sasic_load_padded\n"
                    "  fn: sasic_load\n- step: sasic_route\n  variants: [{}, {min_layer_adjustment: 0.3}]\n")

            def load(text):
                path = os.path.join(td, "d.yaml")
                with open(path, "w") as f:
                    f.write(text)
                return self.designfile.load(path)

            d, steps = load(head + f"extensions:\n  sasic: {{tile: {NAND2}, cols: 3, rows: 3, rings: true}}\n" + flow)
            self.assertEqual(d.extensions["sasic"], {"tile": NAND2, "cols": 3, "rows": 3, "rings": True})
            self.assertEqual(self.designfile.flow_problems(d, steps), [])
            self.assertEqual([name for name, *_ in self.designfile.resolve_steps(steps)],
                             ["sasic_place", "sasic_clock", "sasic_repair", "sasic_load", "sasic_hold",
                              "sasic_load_padded", "sasic_route"])
            # a flow that leaves a step out is refused before anything runs
            problems = self.designfile.flow_problems(d, [{"step": "sasic_clock"}])
            self.assertRegex(problems[0], "step sasic_clock needs sasic_placed")
            problems = self.designfile.flow_problems(d, [{"step": "sasic_place"}, {"step": "sasic_hold"}])
            self.assertRegex(problems[0], "step sasic_hold needs sasic_timed")
            problems = self.designfile.flow_problems(d, [{"step": "sasic_place"}, {"step": "sasic_route"}])
            self.assertRegex(problems[0], "step sasic_route needs placed")
            # the settings are checked like the design file's own keys
            with self.assertRaisesRegex(ValueError, "extensions.sasic"):
                load(head + "extensions:\n  sasic: {cols: 3}\n" + flow)
            with self.assertRaisesRegex(ValueError, "extensions.sasic"):
                load(head + f"extensions:\n  sasic: {{tile: {NAND2}, columns: 3}}\n" + flow)

    def test_the_example_design_file(self):
        import yaml
        path = os.path.join(ROOT, "examples", "sipath", "arith.yaml")
        with open(path) as f:
            doc = yaml.safe_load(f)
        self.assertTrue(os.path.isfile(os.path.join(ROOT, doc["extensions"]["sasic"]["tile"])))
        self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(path), doc["sdc"])))
        d, steps = self.designfile.load(path)
        self.assertEqual((d.top, d.is_core, d.plugins), ("sasic_top", True, ["sasic.sipath_plugin"]))
        self.assertEqual(self.designfile.flow_problems(d, steps), [])
        # after the route, SiPath's own steps: its extraction and its checks take the routed fabric as it is
        names = [name for name, *_ in self.designfile.resolve_steps(steps)]
        self.assertEqual(names[names.index("sasic_route") + 1:], ["extract", "drc", "lvs", "antenna", "timing"])
        # the examples name SiPath's supplies as their tiles do: a step refuses a design file that does not
        for example in ("arith.yaml", "tree.yaml"):
            d, _ = self.designfile.load(os.path.join(ROOT, "examples", "sipath", example))
            grid = load_tile(os.path.join(ROOT, d.extensions["sasic"]["tile"])).power
            self.assertEqual((d.net("VDD"), d.net("VSS")), (grid.power_net, grid.ground_net), example)

    def test_the_sasic_commands_as_steps(self):
        d = self.design()
        tile = load_tile(NAND2)
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(d, td)
            run = f.step("sasic_place", self.registry.STEPS["sasic_place"],
                         variants=[{"seed": 1, "effort": 20}, {"seed": 2, "effort": 20}])
            placed = run.selected
            self.assertEqual((placed.kind, self.sessions), ("tool", []))  # no OpenROAD process
            self.assertEqual(run.score_name, "sasic_wirelength")
            self.assertEqual(placed.metrics["sasic_wirelength_mm"],
                             min(a.metrics["sasic_wirelength_mm"] for a in run.attempts))
            self.assertLessEqual(placed.metrics["sasic_wirelength_mm"], placed.metrics["sasic_wirelength_start_mm"])
            state = placed.outputs["sasic"]
            self.assertEqual(set(state), {"netlist", "placement", "def", "verilog", "supplies"})
            self.assertEqual(state["supplies"], [["VPWR", "POWER"], ["VGND", "GROUND"]])
            self.assertEqual((state["netlist"], placed.checkpoint), (d.netlist, state["verilog"]))
            self.assertTrue(all(p.startswith(placed.dir) for k, p in state.items() if k not in ("netlist", "supplies")))
            # what it wrote is what the commands write: the placement, and the DEF and netlist with ties
            n = load_netlist(d.netlist, "sasic_top")
            fab, n, pl = read_placement(state["placement"], tile, n)
            pins = plan(fab.die_w, fab.die_h)
            self.assertEqual((fab.cols, fab.rows, len(pl)), (3, 3, 94))
            self.assertEqual(placed.metrics["sasic_wirelength_mm"], round(wirelength(fab, pins, n, pl) / 1e6, 3))
            with open(state["def"]) as fh:
                self.assertEqual(fh.read(), placed_def(fab, pins, n, pl, tie=True))
            with open(state["verilog"]) as fh:
                self.assertEqual(fh.read(), placed_verilog(fab, pins, n, pl, tie=True))
            self.assertEqual((placed.metrics["sasic_fabric_cells"], placed.metrics["sasic_design_cells"]), (1305, 94))
            self.assertGreater(placed.metrics["sasic_tied_inputs"], 1000)

            clock = self.step(f, "sasic_clock", placed, [{"fanout": 4}])
            self.assertEqual((clock.metrics["sasic_clock_sinks"], clock.metrics["sasic_clock_levels"]), (30, 2))
            self.assertGreater(clock.metrics["sasic_clock_buffers"], 7)
            self.assertEqual(set(clock.outputs["sasic"]), {"netlist", "placement", "clock", "def", "verilog", "supplies"})
            self.assertEqual(clock.outputs["sasic"]["placement"], state["placement"])
            self.assertIn("clock_tree", clock.capabilities)
            with open(clock.outputs["sasic"]["verilog"]) as fh:
                self.assertIn(" clk_T", fh.read())  # the nets of the tree's buffers

            repair = self.step(f, "sasic_repair", clock, [{"max_fanout": 8}])
            m = repair.metrics
            self.assertGreaterEqual(m["sasic_over_fanout"], 1)
            self.assertEqual((m["sasic_repeated"], m["sasic_left"]), (m["sasic_over_fanout"] - m["sasic_constants"], 0))
            self.assertGreater(m["sasic_buffers"], 0)
            self.assertEqual(set(repair.outputs["sasic"]), {"netlist", "placement", "clock", "repair", "def", "verilog", "supplies"})
            # the DEF has the clock tree and the repair both
            fab, n, pl = read_placement(state["placement"], tile, load_netlist(d.netlist, "sasic_top"))
            from sasic.clock import layout, read_tree
            from sasic.repair import read_repair
            tree = read_tree(repair.outputs["sasic"]["clock"], layout(fab, pins), n, pl, pins)
            rep = read_repair(repair.outputs["sasic"]["repair"], fab, pins, n, pl)
            with open(repair.outputs["sasic"]["def"]) as fh:
                self.assertEqual(fh.read(), placed_def(fab, pins, n, pl, tree, rep, tie=True))

    def test_a_fabric_with_a_clock_tree_of_its_own(self):
        d = self.design(tile=unwired())
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(d, td)
            placed = self.step(f, "sasic_place", variants=[{"seed": 1, "effort": 20}])
            clock = self.step(f, "sasic_clock", placed)
            m = clock.metrics
            self.assertEqual((m["sasic_clock_sinks"], m["sasic_clock_buffers"], m["sasic_clock_gates"],
                              m["sasic_clock_levels"], m["sasic_clock_blocks_on"]), (30, 10, 10, 4, 1))
            self.assertTrue(1 <= m["sasic_clock_tiles_on"] <= 9)
            self.assertLessEqual(m["sasic_clock_buffers_on"], 10)
            with open(clock.outputs["sasic"]["def"]) as fh:
                text = fh.read()
            # the tree's nets are clock nets, and each tile's gate is on a tie cell: high where the clock runs
            self.assertEqual(text.count(" + USE CLOCK ;"), 1 + 20 - (9 - m["sasic_clock_tiles_on"]))
            high = len(re.findall(r"- tie_hi_T\dY\d__R5_CB1R [^;]*__R5_N2R_0 B ", text))
            self.assertEqual(high, m["sasic_clock_tiles_on"])
            # the tree is a choice of the step: the fabric's by default here, or one built for the design
            same = self.step(f, "sasic_clock_fabric", placed, [{"tree": "fabric"}], fn="sasic_clock")
            self.assertEqual(same.metrics["sasic_clock_gates"], 10)
            built = self.step(f, "sasic_clock_built", placed, [{"tree": "built", "fanout": 4}], fn="sasic_clock")
            self.assertNotIn("sasic_clock_gates", built.metrics)
            self.assertEqual((built.metrics["sasic_clock_sinks"], built.metrics["sasic_clock_levels"]), (30, 2))
            with open(built.outputs["sasic"]["def"]) as fh:
                self.assertNotIn(" + USE CLOCK ;", fh.read())
        self.assertEqual(self.params.DECLARED["sasic_clock"]["tree"].choices, ("fabric", "built"))
        with self.assertRaisesRegex(ValueError, "sasic_clock.tree"):
            self.params.check("sasic_clock", {"tree": "h"})
        # a fabric without a tree of its own cannot be asked for it
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(self.design(), td)
            placed = self.step(f, "sasic_place", variants=[{"effort": 0}])
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_clock", placed, [{"tree": "fabric"}])
            self.assertRegex(f.attempts[-1].error, "describes no clock tree of its own")

    def routing(self, edit=None):
        """Sessions that also write a DEF when asked to: the DEF ``source`` names, with a wire on every net that
        has none (test_treewires.fake_route), which is what a session would write after routing. ``edit`` changes
        the text written."""
        test = self

        class Routing(type(self).Session):  # the plain fake session, whatever a call before this left
            source = None

            def run(self, script, check=True, timeout=None):
                m = re.search(r"write_def \{(.+?)\}", script)
                if m:
                    with open(Routing.source) as fh:
                        text = fake_route(fh.read())
                    if edit:
                        text = edit(text)
                    with open(m.group(1), "w") as fh:
                        fh.write(text)
                return super().run(script, check=check, timeout=timeout)
        test.Session = Routing
        return Routing

    def test_the_clock_tree_is_routed_once(self):
        tile = unwired()
        fab = build_fabric(load_tile(tile), 3, 3)
        pins = plan(fab.die_w, fab.die_h)
        with tempfile.TemporaryDirectory() as td:
            # the fabric's own flow: nothing on it but the tree, and the tree's wires are what it leaves
            sessions = self.routing()
            f = self.flow(self.design(tile=tile), os.path.join(td, "tree"))
            bare = self.step(f, "sasic_tree")
            self.assertEqual((bare.kind, bare.metrics["sasic_tree_nets"], bare.metrics["sasic_clock_gates"]),
                             ("tool", 12, 10))
            with open(bare.outputs["sasic"]["def"]) as fh:
                self.assertEqual(fh.read(), tree_def(fab, pins, "sasic_top"))
            with open(bare.outputs["sasic"]["verilog"]) as fh:
                self.assertEqual(fh.read(), tree_verilog(fab, pins, "sasic_top"))
            sessions.source = bare.outputs["sasic"]["def"]
            route = self.step(f, "sasic_route", self.step(f, "sasic_load", bare))
            self.assertEqual((route.metrics["sasic_tree_nets"], route.metrics["sasic_tree_wire_mm"],
                              route.metrics["sasic_tree_vias"], route.metrics["sasic_tree_nets_kept"]),
                             (12, 0.018, 12, 0))
            kept = route.outputs["sasic_tree_wires"]
            wires = read_wires(kept, fab, pins)
            with open(kept) as fh:
                self.assertEqual(fh.read(), wires_def(fab, pins, routed_tree(fake_route(tree_def(fab, pins, "sasic_top")),
                                                                             fab, pins)))
            f.close()

            # a design on that fabric has the wires from the clock tree on, and its own nets are routed around them
            d = self.design(tile=tile, tree_wires=kept)
            sessions = self.routing()
            f = self.flow(d, os.path.join(td, "design"))
            placed = self.step(f, "sasic_place", variants=[{"seed": 1, "effort": 20}])
            self.assertNotIn("tree_nets", placed.outputs["sasic"])
            with open(placed.outputs["sasic"]["def"]) as fh:
                self.assertNotIn("+ FIXED met", fh.read())
            clock = self.step(f, "sasic_clock", placed)
            nets = clock.outputs["sasic"]["tree_nets"]
            self.assertEqual((len(nets), clock.metrics["sasic_tree_nets"]), (12, 12))
            with open(clock.outputs["sasic"]["def"]) as fh:
                text = fh.read()
            self.assertEqual(text.count("+ FIXED met1"), 12)
            n = load_netlist(d.netlist)
            _, n, pl = read_placement(placed.outputs["sasic"]["placement"], load_tile(tile), n)
            tree = read_tree(clock.outputs["sasic"]["clock"], layout(fab, pins), n, pl, pins)
            self.assertEqual(text, placed_def(fab, pins, n, pl, tree, tie=True, wires=wires))
            # a tree built for the design would leave the fabric's wires out
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_clock_built", placed, [{"tree": "built"}], fn="sasic_clock")
            self.assertRegex(f.attempts[-1].error, r"extensions\.sasic\.tree_wires: sasic_top does not have the "
                                                   r"fabric's clock tree as it is routed")

            # the load checks that the wires came in, on those nets and no others
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_load", clock)
            self.assertRegex(f.attempts[-1].error, "the wires of the fabric's clock tree did not come in with .*: "
                                                   "12 nets have them there, 0 of those here, and 0 other nets")
            answers = {"getWire] ne": "\n".join(nets)}
            f = self.flow_again(f, d, os.path.join(td, "design"), answers)
            load = self.step(f, "sasic_load_wired", clock, fn="sasic_load")
            sessions.source = clock.outputs["sasic"]["def"]
            route = self.step(f, "sasic_route", load)
            self.assertEqual((route.metrics["sasic_tree_nets_kept"], route.metrics["drc"]), (12, 0))
            self.assertNotIn("sasic_tree_wires", route.outputs)
            asked = "\n".join(self.sessions[-1].scripts)
            # the routers have the wires as the nets' own, fixed: nothing is made of them before, and the routed
            # design is read back and held against the fabric's file before anything else is checked
            glob, detail, back, check = (asked.index(w) for w in (
                "global_route ", "detailed_route ", "tree_after.def", "check_antennas"))
            self.assertTrue(glob < detail < back < check)
            for never in ("dbSWire_create", "setSpecial", "clearSpecial", "newPath"):
                self.assertNotIn(never, asked)

            # a wire of the tree that is not as it was after routing fails the route
            self.routing(lambda t: t.replace("+ FIXED met1 ( 1000 2000 )", "+ FIXED met1 ( 1000 2500 )"))
            f = self.flow_again(f, d, os.path.join(td, "design"), answers)
            self.Session.source = clock.outputs["sasic"]["def"]
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_route_moved", load, fn="sasic_route")
            self.assertRegex(f.attempts[-1].error, "1 nets of the fabric's clock tree do not have the fabric's wires "
                                                   "after routing, the first the one joining .*the pin clk")

            # without the clock tree the fabric loaded has no wires, and the route says what is missing
            f = self.flow_again(f, d, os.path.join(td, "design"))
            early = self.step(f, "sasic_load_early", placed, fn="sasic_load")
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_route_early", early, fn="sasic_route")
            self.assertRegex(f.attempts[-1].error, "the fabric loaded does not have its wires: put sasic_clock before")
        del self.Session

    def test_flip_flops_wired_to_the_fabrics_tree(self):
        tile = NAND2.replace("nand2_11x66", "nand2h_11x66")  # as it is: the leaf buffers drive every flip-flop
        fab = build_fabric(load_tile(tile), 3, 3)
        pins = plan(fab.die_w, fab.die_h)
        with tempfile.TemporaryDirectory() as td:
            sessions = self.routing()
            f = self.flow(self.design(tile=tile), os.path.join(td, "tree"))
            bare = self.step(f, "sasic_tree")
            # a net for each leaf buffer too, to the eight flip-flops of its tile
            self.assertEqual((bare.metrics["sasic_tree_nets"], bare.metrics["sasic_clock_wired"]), (12 + 9, 72))
            sessions.source = bare.outputs["sasic"]["def"]
            route = self.step(f, "sasic_route", self.step(f, "sasic_load", bare))
            self.assertEqual(route.metrics["sasic_tree_nets"], 21)
            kept = route.outputs["sasic_tree_wires"]
            wires = read_wires(kept, fab, pins)
            f.close()

            d = self.design(tile=tile, tree_wires=kept)
            sessions = self.routing()
            f = self.flow(d, os.path.join(td, "design"))
            placed = self.step(f, "sasic_place", variants=[{"seed": 1, "effort": 20}])
            clock = self.step(f, "sasic_clock", placed)
            m = clock.metrics
            self.assertEqual((m["sasic_clock_wired"], m["sasic_clock_wired_on"], m["sasic_clock_wired_used"]),
                             (72, 8 * m["sasic_clock_tiles_on"], 30))
            nets = clock.outputs["sasic"]["tree_nets"]
            self.assertEqual(len(nets), 21)
            with open(clock.outputs["sasic"]["def"]) as fh:
                text = fh.read()
            self.assertEqual((text.count("+ FIXED met1"), text.count(" + USE CLOCK ;")), (21, 0))
            n = load_netlist(d.netlist)
            _, n, pl = read_placement(placed.outputs["sasic"]["placement"], load_tile(tile), n)
            tree = read_tree(clock.outputs["sasic"]["clock"], layout(fab, pins), n, pl, pins)
            self.assertEqual(text, placed_def(fab, pins, n, pl, tree, tie=True, wires=wires))
            # no tree is built for a design on this fabric
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_clock_built", placed, [{"tree": "built"}], fn="sasic_clock")
            self.assertRegex(f.attempts[-1].error, r"sasic_clock: \S+nand2h_11x66\.yaml wires the clock inputs of its "
                                                   r"flip-flops to its own clock tree")
            # the routed design has the design's names on the flip-flops, and the wires are still found on them
            answers = {"getWire] ne": "\n".join(nets)}
            f = self.flow_again(f, d, os.path.join(td, "design"), answers)
            load = self.step(f, "sasic_load_wired", clock, fn="sasic_load")
            sessions.source = clock.outputs["sasic"]["def"]
            route = self.step(f, "sasic_route", load)
            self.assertEqual((route.metrics["sasic_tree_nets_kept"], route.metrics["drc"]), (21, 0))
            self.routing(lambda t: t.replace("+ FIXED met1 ( 20000 2000 )", "+ FIXED met1 ( 20000 2500 )"))
            f = self.flow_again(f, d, os.path.join(td, "design"), answers)
            self.Session.source = clock.outputs["sasic"]["def"]
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_route_moved", load, fn="sasic_route")
            self.assertRegex(f.attempts[-1].error, r"1 nets of the fabric's clock tree do not have the fabric's wires "
                                                   r"after routing, the first the one joining T\dY\d__")
            f.close()
        del self.Session

    def test_wires_that_are_not_the_fabrics_stop_the_first_step(self):
        tile = unwired()
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(self.design(tile=tile, tree_wires=os.path.join(td, "none.def")), td)
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_place", variants=[{"effort": 0}])
            self.assertRegex(f.attempts[-1].error, r"extensions\.sasic\.tree_wires: no file .*none\.def")
            fab = build_fabric(load_tile(tile), 4, 4)
            pins = plan(fab.die_w, fab.die_h)
            other = os.path.join(td, "other.def")
            with open(other, "w") as fh:
                fh.write(wires_def(fab, pins, routed_tree(fake_route(tree_def(fab, pins)), fab, pins)))
            f = self.flow(self.design(tile=tile, tree_wires=other), os.path.join(td, "b"))
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_place", variants=[{"effort": 0}])
            self.assertRegex(f.attempts[-1].error, r"extensions\.sasic\.tree_wires: .*other\.def: not a DEF of "
                                                   r"nand2h_11x66_3x3")
            # and a fabric with no tree of its own has none to route
            f = self.flow(self.design(), os.path.join(td, "c"))
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_tree")
            self.assertRegex(f.attempts[-1].error, "sasic_tree: .* describes no clock tree of its own")

    def test_tie_and_power_are_the_design_files(self):
        d = self.design(tie=False, power=False)
        with tempfile.TemporaryDirectory() as td:
            placed = self.step(self.flow(d, td), "sasic_place", variants=[{"effort": 0}])
            self.assertNotIn("sasic_tied_inputs", placed.metrics)
            with open(placed.outputs["sasic"]["def"]) as fh:
                text = fh.read()
            self.assertNotIn("SPECIALNETS", text)
            self.assertNotIn("conb_1 LO", text)
            self.assertEqual(placed.outputs["sasic"]["supplies"], [])
            # with no grid in the DEF the load makes no supply net and looks for no grid
            f = self.flow_again(self.flow(d, td), d, td, {"getSWires": "0 2610"})
            load = self.step(f, "sasic_load", placed)
            self.assertNotIn("dbNet_create", "\n".join(self.sessions[-1].scripts))
            self.assertNotIn("sasic_power_shapes", load.metrics)

    def test_load_hold_and_route(self):
        d = self.design()
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(d, td)
            placed = self.step(f, "sasic_place", variants=[{"effort": 10}])
            clock = self.step(f, "sasic_clock", placed)
            # the load after the clock tree: two endpoints fail hold, one of them reported twice
            failing = "\\$g$60/D -0.1200\n\\$g$61/D -0.0300\n\\$g$60/D -0.0500"
            f = self.flow_again(f, d, td, {"find_timing_paths": failing})
            load = self.step(f, "sasic_load", clock)
            asked = "\n".join(self.sessions[-1].scripts)
            state = clock.outputs["sasic"]
            # the netlist read is the clock step's: SiPath reads a copy of it, made for the load
            self.assertRegex(asked, rf"read_verilog \S*{re.escape(os.path.basename(state['verilog']))}\n")
            self.assertIn("link_design sasic_top", asked)
            self.assertIn(f"read_def -floorplan_initialize {state['def']}", asked)
            # the supply nets are made, special and each with its pin, before the DEF is read: OpenROAD skips
            # what a DEF read onto a netlist names and the netlist does not have
            self.assertIn("foreach {__name __type} {{VPWR} POWER {VGND} GROUND} {", asked)
            self.assertLess(asked.index("odb::dbNet_create"), asked.index("read_def -floorplan_initialize"))
            self.assertLess(asked.index("odb::dbBTerm_create"), asked.index("read_def -floorplan_initialize"))
            self.assertEqual(load.metrics["sasic_power_shapes"], 5997)
            self.assertIn("::flow_set_flag flow_post_cts\nset_propagated_clock [all_clocks]", asked)
            self.assertIn("find_timing_paths -path_delay min -slack_max 0 ", asked)
            self.assertEqual(load.metrics["sasic_hold_violations"], 2)
            self.assertEqual(load.metrics["wns"], 3.2)
            with open(load.outputs["sasic_hold_slacks"]) as fh:
                self.assertEqual(fh.read().splitlines()[1:], ["\\$g$60/D -0.1200", "\\$g$61/D -0.0300"])
            self.assertTrue({"floorplan", "placed", "clock_tree", "sasic_timed"} <= set(load.capabilities))

            hold = self.step(f, "sasic_hold", load)
            self.assertEqual((hold.kind, hold.metrics["sasic_hold_endpoints"], hold.metrics["sasic_padded"],
                              hold.metrics["sasic_buffers"], hold.metrics["sasic_left"]), ("tool", 2, 2, 3, 0))
            self.assertIn("hold", hold.outputs["sasic"])
            with open(hold.outputs["sasic"]["verilog"]) as fh:
                padded = load_netlist_text(fh.read())
            with open(state["verilog"]) as fh:
                before = load_netlist_text(fh.read())
            # three more buffers are in use: each drives a net with a load on it now
            used = lambda n: sum(1 for terms in n.nets.values() if len(terms) > 1
                                 for i, pin in terms if pin == "X" and n.cells.get(i, "").endswith("__buf_2"))
            self.assertEqual(used(padded) - used(before), 3)

            # the padded fabric is loaded again under another name, and routed two ways
            f = self.flow_again(f, d, td)
            again = self.step(f, "sasic_load_padded", hold, fn="sasic_load")
            self.assertIn(f"read_def -floorplan_initialize {hold.outputs['sasic']['def']}", "\n".join(self.sessions[-1].scripts))
            self.assertEqual(again.metrics["sasic_hold_violations"], 0)
            run = f.step("sasic_route", self.registry.STEPS["sasic_route"], parent=again,
                         variants=[{}, {"min_layer_adjustment": 0.3}])
            self.assertEqual(run.score_name, "sasic_violations")
            by = {tuple(sorted(a.params.items())): a for a in run.attempts}
            plain, less = by[()], by[(("min_layer_adjustment", 0.3),)]
            self.assertEqual(plain.outputs["sasic_layer_adjustments"], {ly: 0.2 for ly in ("met1", "met2", "met3", "met4", "met5")})
            self.assertEqual(less.outputs["sasic_layer_adjustments"]["met1"], 0.3)
            asked = "\n".join(self.sessions[[s.workdir for s in self.sessions].index(less.dir)].scripts)
            self.assertIn("set_routing_layers -signal met1-met5", asked)
            self.assertIn("set_global_routing_layer_adjustment met1 0.3\nset_global_routing_layer_adjustment met2 0.2", asked)
            self.assertIn("global_route ", asked)
            self.assertIn("detailed_route -droute_end_iter 64 ", asked)
            for word in ("repair_timing", "repair_design", "repair_antennas", "detailed_placement", "filler_placement"):
                self.assertNotIn(f"\n{word}", asked)  # nothing that adds or moves a cell is run
            self.assertEqual((less.metrics["drc"], less.metrics["wirelength_um"], less.metrics["vias"],
                              less.metrics["antenna_violations"], less.metrics["unrouted_nets"]), (0, 5210, 804, 0, 0))
            self.assertIn("routed", run.selected.capabilities)

    def flow_again(self, f, d, td, answers=None):
        """the same run with other canned answers: the flow is closed and picked up again, as a resume does"""
        f.close()
        self.sessions = []
        g = self.flow(d, td, answers)
        g.close()
        g = self.Flow(d, self.load_pdk("sky130hd", platforms="/p"), td, g.session_factory, validate_inputs=False,
                      resume=True)
        return g

    def test_a_route_that_leaves_violations_fails(self):
        d = self.design()
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(d, td, {"detailed_route": ROUTED.replace("= 0", "= 7")})
            placed = self.step(f, "sasic_place", variants=[{"effort": 0}])
            load = self.step(f, "sasic_load", placed)
            self.assertNotIn("flow_post_cts\nset_propagated_clock", "\n".join(self.sessions[-1].scripts))  # no tree
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_route", load)
            self.assertRegex(f.attempts[-1].error, "7 violations after detailed routing")
            # with the limit raised it is a result, and global routing alone has nothing to count
            ok = self.step(f, "sasic_route_loose", load, [{"max_drc": 10}], fn="sasic_route")
            self.assertEqual(ok.metrics["drc"], 7)
            quick = self.step(f, "sasic_route_global", load, [{"detailed": False}], fn="sasic_route")
            self.assertEqual(quick.metrics["routed"], "global")
            self.assertNotIn("drc", quick.metrics)

    def test_the_design_files_layer_adjustments_stay(self):
        d = self.design()
        d.layer_adjustments = {"met2": 0.45, "met9": 0.1}
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(d, td)
            load = self.step(f, "sasic_load", self.step(f, "sasic_place", variants=[{"effort": 0}]))
            route = self.step(f, "sasic_route", load, [{"adjustment": 0.25, "min_layer_adjustment": 0.3}])
            self.assertEqual(route.outputs["sasic_layer_adjustments"],
                             {"met1": 0.3, "met2": 0.45, "met3": 0.25, "met4": 0.25, "met5": 0.25})
            self.assertIn("set_global_routing_layer_adjustment met2 0.45\n", "\n".join(self.sessions[-1].scripts) + "\n")

    def test_steps_out_of_place_say_so(self):
        d = self.design()
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(d, td)
            with self.assertRaisesRegex(self.MissingPrerequisite, "sasic_clock needs sasic_placed"):
                self.step(f, "sasic_clock")
            placed = self.step(f, "sasic_place", variants=[{"effort": 0}])
            load = self.step(f, "sasic_load", placed)
            # a route straight after a tool step has a netlist and no placement
            hold = self.step(f, "sasic_hold", load)
            f2 = self.flow_again(f, d, td, {"getRows]": "0"})
            with self.assertRaises(self.StepFailed):
                self.step(f2, "sasic_route", hold)
            self.assertRegex(f2.attempts[-1].error, "put sasic_load right before it")
            # a load whose power grid did not come in: no metal, or cells whose supply pins are on no net
            for answer, said in (("0 0", "0 shapes, 0 supply pins"), ("5997 12", "5997 shapes, 12 supply pins")):
                f2 = self.flow_again(f2, d, td, {"getSWires": answer})
                with self.assertRaises(self.StepFailed):
                    self.step(f2, "sasic_load_no_grid", hold, fn="sasic_load")
                self.assertRegex(f2.attempts[-1].error, "power grid of .* did not come in whole: " + said)
            # a load whose cells did not all come out fixed
            f3 = self.flow_again(f2, d, td, {"isFixed": "12"})
            with self.assertRaises(self.StepFailed):
                self.step(f3, "sasic_load_again", hold, fn="sasic_load")
            self.assertRegex(f3.attempts[-1].error, "12 cells are not fixed")

    def test_a_design_file_without_a_fabric(self):
        d = self.Design("d", "sasic_top", verilog_design(), "x.sdc", "macro", is_core=True, core_utilization=0.5)
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(d, td)
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_place")
            self.assertRegex(f.attempts[-1].error, "extensions.sasic.tile")
        d = self.design(tile="no/such/tile.yaml")
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(d, td)
            with self.assertRaises(self.StepFailed):
                self.step(f, "sasic_place")
            self.assertRegex(f.attempts[-1].error, "no file .*no/such/tile.yaml")

    def test_the_design_file_names_the_fabrics_supplies(self):
        """SiPath's steps after routing look the supplies up by the design file's names: a design file that
        does not call them what the fabric does is refused by the first step, with the line to add"""
        said = r"supply nets are VPWR and VGND .*design file's are {} and {}: .*supply_names: \{{VDD: VPWR, VSS: VGND\}}"
        for names, have in (({}, ("VDD", "VSS")), ({"VDD": "VPWR"}, ("VPWR", "VSS")),
                            ({"VDD": "vccd1", "VSS": "vssd1"}, ("vccd1", "vssd1"))):
            d = self.design(supply_names=names)
            with tempfile.TemporaryDirectory() as td:
                f = self.flow(d, td)
                for step in ("sasic_place", "sasic_tree"):
                    with self.assertRaises(self.StepFailed):
                        self.step(f, step)
                    self.assertRegex(f.attempts[-1].error, said.format(*have), (step, names))
        # a fabric written without its power grid has no supply net to name
        d = self.design(supply_names={}, power=False)
        with tempfile.TemporaryDirectory() as td:
            placed = self.step(self.flow(d, td), "sasic_place", variants=[{"effort": 0}])
            self.assertEqual(placed.outputs["sasic"]["supplies"], [])


def load_netlist_text(text):
    path = os.path.join(tempfile.mkdtemp(), "n.v")
    with open(path, "w") as f:
        f.write(text)
    return load_netlist(path)


if __name__ == "__main__":
    unittest.main()
