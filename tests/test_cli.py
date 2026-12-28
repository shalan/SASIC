import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from sasic.clock import build_clock, clock_spec, drives, layout, read_tree
from sasic.defout import _instance, design_nets, fabric_def, placed_def, tree_def
from sasic.draw import placement_svg
from sasic.fabric import build_fabric
from sasic.hold import read_hold
from sasic.netlist import Netlist, load_netlist
from sasic.pins import plan
from sasic.place import PlacementError, constructive, read_placement, wirelength
from sasic.repair import buffer_nets, driver, read_repair
from sasic.tie import far_constants, open_inputs
from sasic.tile import load_tile
from sasic.treewires import read_wires, wires_def
from sasic.vlogout import tree_verilog

from test_netlist import P, module, random_design, save
from test_tile import NAND2, SMALL, write
from tiles import unwired
from test_treewires import fake_route

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
# what a DEF's summary line says of the power grid on a fabric with the default margin
GRID = ", power grid on met1, met4 and met5 without rings (the margin is under 16 sites and 3 rows)"


def sasic(*args):
    p = subprocess.run([sys.executable, "-m", "sasic", *args], capture_output=True, text=True, cwd=ROOT)
    return p.returncode, p.stdout, p.stderr


class DefTest(unittest.TestCase):
    def test_the_def_of_a_small_fabric(self):
        f = build_fabric(load_tile(NAND2), 2, 3)
        text = fabric_def(f, plan(f.die_w, f.die_h))
        lines = text.splitlines()
        self.assertEqual(lines[:6], ["VERSION 5.8 ;", 'DIVIDERCHAR "/" ;', 'BUSBITCHARS "[]" ;',
                                     "DESIGN nand2_11x66_2x3 ;", "UNITS DISTANCE MICRONS 1000 ;",
                                     f"DIEAREA ( 0 0 ) ( {f.die_w} {f.die_h} ) ;"])
        rows = [l for l in lines if l.startswith("ROW ")]
        self.assertEqual(len(rows), 33)
        self.assertEqual(rows[0], "ROW ROW_0 unithd 4600 5440 N DO 132 BY 1 STEP 460 0 ;")
        # rows 10 and 11 meet at the first tile boundary and face opposite ways
        self.assertEqual([r.split()[5] for r in rows[9:13]], ["FS", "N", "FS", "N"])
        self.assertIn("COMPONENTS 870 ;", lines)
        self.assertIn("- T0Y0__R0_T0 sky130_fd_sc_hd__tapvpwrvgnd_1 + FIXED ( 4600 5440 ) N ;", lines)
        self.assertIn("- T0Y1__R0_T0 sky130_fd_sc_hd__tapvpwrvgnd_1 + FIXED ( 4600 35360 ) FS ;", lines)
        comps = re.findall(r"^- (\S+) (\S+) \+ FIXED \( (\d+) (\d+) \) (N|FS) ;$", text, re.M)
        self.assertEqual({c[0]: (c[1], int(c[2]), int(c[3]), c[4]) for c in comps},
                         {c.name: (c.type, c.llx, c.lly, c.orient) for c in f.cells.values()})
        # the 122 signal pins and the two supply pins of the power grid
        self.assertIn("PINS 124 ;", lines)
        i = lines.index("- clk + NET clk + DIRECTION INPUT + USE CLOCK")
        self.assertRegex(lines[i + 1], r"^  \+ LAYER met2 \( -140 0 \) \( 140 600 \) \+ FIXED \( \d+ 0 \) N ;$")
        self.assertEqual(len(re.findall(r"^- \S+ \+ NET ", text, re.M)), 124)
        self.assertEqual(lines[-2:], ["END SPECIALNETS", "END DESIGN"])
        bare = fabric_def(f, plan(f.die_w, f.die_h), power=False).splitlines()
        self.assertIn("PINS 122 ;", bare)
        self.assertEqual(bare[-2:], ["END PINS", "END DESIGN"])

    def test_the_def_of_a_placed_design(self):
        f = build_fabric(load_tile(NAND2), 3, 3)
        pins = plan(f.die_w, f.die_h)
        n = load_netlist(random_design(40, flops=3))
        pl = constructive(f, pins, n)
        text = placed_def(f, pins, n, pl)
        lines = text.splitlines()
        self.assertEqual(lines[3], "DESIGN sasic_top ;")
        # the fabric as it was, with the design's names on the cells it uses
        bare = fabric_def(f, pins).splitlines()
        self.assertEqual(lines[:3] + lines[4:len(bare) - 1], bare[:3] + [
            re.sub(r"^- (\S+) ", lambda m: f"- {slot_inst.get(m.group(1), m.group(1))} ", line)
            for slot_inst in [{slot: inst for inst, slot in pl.items()}] for line in bare[4:-1]])
        c = f.cells[pl["$g$40"]]
        self.assertIn(f"- $g$40 {P}dfbbp_1 + FIXED ( {c.llx} {c.lly} ) {c.orient} ;", lines)
        # the design's nets, then one for every pin it has no port for
        nets = lines[lines.index(f"NETS {len(n.nets) + 122 - len(n.ports)} ;") + 1:-2]
        self.assertEqual(lines[-2:], ["END NETS", "END DESIGN"])
        self.assertEqual(nets[0], "- clk ( PIN clk ) ( $g$40 CLK ) ( $g$41 CLK ) ( $g$42 CLK ) ;")
        self.assertIn("- in_39 ( PIN in_39 ) ;", nets)
        self.assertNotIn("- in_0 ( PIN in_0 ) ;", nets)
        terms = sum(len(t) for t in n.nets.values())
        self.assertEqual(sum(line.count("( ") for line in nets), terms + 122 - len(n.ports))

    def test_the_def_with_a_clock_tree(self):
        f = build_fabric(load_tile(NAND2), 3, 3)
        pins = plan(f.die_w, f.die_h)
        n = load_netlist(random_design(40, flops=20))
        pl = constructive(f, pins, n)
        spec = clock_spec(pins, fanout=4)
        tree = build_clock(layout(f, pins), n, pl, spec)
        table = drives(tree, spec)
        plain = placed_def(f, pins, n, pl).splitlines()
        lines = placed_def(f, pins, n, pl, (spec, tree)).splitlines()
        # only the nets differ: the clock net is cut at every buffer
        first = plain.index(f"NETS {len(n.nets) + 122 - len(n.ports)} ;")
        self.assertEqual(lines[:first], plain[:first])
        self.assertEqual(lines[first], f"NETS {len(n.nets) + 122 - len(n.ports) + len(table) - 1} ;")
        self.assertEqual(lines[first + 1], "- clk ( PIN clk ) " + " ".join(f"( {b} A )" for b in table["clk"]) + " ;")
        buf = table["clk"][0]
        self.assertEqual(lines[first + 2], f"- clk_{buf} ( {buf} X ) "
                         + " ".join(f"( {x} {'A' if x in table else 'CLK'} )" for x in table[buf]) + " ;")
        self.assertEqual([l for l in lines[first + 1:] if not l.startswith("- clk")],
                         [l for l in plain[first + 1:] if not l.startswith("- clk")])
        self.assertEqual(sum(l.count(" CLK )") for l in lines), 20)

    def test_the_def_with_a_repair_and_ties(self):
        f = build_fabric(load_tile(NAND2), 3, 3)
        pins = plan(f.die_w, f.die_h)
        n = load_netlist(random_design(40, flops=20))
        pl = constructive(f, pins, n)
        spec = clock_spec(pins, fanout=4)
        clock = (spec, build_clock(layout(f, pins), n, pl, spec))
        repair, _ = buffer_nets(f, pins, n, pl)
        self.assertEqual(list(repair.nets), ["rst_n"])
        plain = placed_def(f, pins, n, pl).splitlines()
        first = plain.index(f"NETS {len(n.nets) + 122 - len(n.ports)} ;")
        spare = 122 - len(n.ports)

        # a repair alone: the reset in pieces where it was, everything else as it is
        lines = placed_def(f, pins, n, pl, repair=repair).splitlines()
        self.assertEqual(lines[:first], plain[:first])
        self.assertEqual(lines[first], f"NETS {len(n.nets) + spare + len(repair.buffers(n))} ;")
        at = next(i for i, l in enumerate(plain) if l.startswith("- rst_n ( PIN rst_n )"))
        bufs = repair.buffers(n)
        self.assertEqual(lines[at], "- rst_n ( PIN rst_n ) " + " ".join(f"( {b} A )" for b in bufs) + " ;")
        self.assertTrue(lines[at + 1].startswith(f"- rst_n_{bufs[0]} ( {bufs[0]} X ) ( $g$"))
        self.assertEqual(lines[first + 1:at] + lines[at + 1 + len(bufs):], plain[first + 1:at] + plain[at + 1:])
        self.assertEqual(sum(l.count(" RESET_B )") for l in lines), 20)

        # everything: the nets are design_nets', the design's first and the ties last, and nothing is left open
        nets = design_nets(f, n, pl, clock, repair, tie=True)
        self.assertEqual(open_inputs(f, pl, nets), [])
        lines = placed_def(f, pins, n, pl, clock, repair, tie=True).splitlines()
        self.assertEqual(lines[:first], plain[:first])
        self.assertEqual(lines[first], f"NETS {len(nets) + spare} ;")
        body = lines[first + 1:-2]
        self.assertEqual([l.split()[1] for l in body], list(nets) + [l.split()[1] for l in plain[-2 - spare:-2]])
        ties = [l for l in body if l.startswith("- tie_")]
        self.assertEqual(len(ties), sum(1 for k in nets if k.startswith("tie_")))
        self.assertRegex(ties[0], r"^- tie_hi_(T\d+Y\d+__R\d+_CB1R) \( \1 HI \) \( ")
        # every input of every cell of the fabric is on a net, once
        on = sum(l.count(" A )") + l.count(" B )") + sum(l.count(f" {p} )") for p in ("D", "CLK", "SET_B", "RESET_B"))
                 for l in body)
        self.assertEqual(on, 9 * (66 * 2 + 2 + 19 + 5 + 2 + 8 * 4))

    def test_names_def_would_read_as_something_else(self):
        f = build_fabric(load_tile(NAND2), 3, 3)
        pins = plan(f.die_w, f.die_h)
        n = Netlist("d", "d.json", {"g[1].u/v": P + "inv_2", "$flat\\A.x": P + "inv_2"}, {"in_0": "INPUT"},
                    {"in_0": [(None, "in_0"), ("g[1].u/v", "A")], "bus[3]": [("g[1].u/v", "Y"), ("$flat\\A.x", "A")],
                     "g[1].w": [("$flat\\A.x", "Y")]})
        lines = placed_def(f, pins, n, constructive(f, pins, n)).splitlines()
        self.assertIn("- in_0 ( PIN in_0 ) ( g\\[1\\].u\\/v A ) ;", lines)
        self.assertIn("- bus[3] ( g\\[1\\].u\\/v Y ) ( $flat\\A.x A ) ;", lines)
        self.assertIn("- g\\[1\\].w ( $flat\\A.x Y ) ;", lines)
        self.assertEqual(sum(l.startswith("- g\\[1\\].u\\/v sky130") for l in lines), 1)

    def test_names_that_clash_with_the_fabrics(self):
        f = build_fabric(load_tile(NAND2), 3, 3)
        pins = plan(f.die_w, f.die_h)
        n = Netlist("d", "d.json", {"T0Y0__R0_N2L_0": P + "inv_2"}, {}, {})
        with self.assertRaisesRegex(PlacementError, "^d has a cell named T0Y0__R0_N2L_0, which is also a cell of the"):
            placed_def(f, pins, n, constructive(f, pins, n))
        n = Netlist("d", "d.json", {"u": P + "inv_2"}, {}, {"in_7": [("u", "Y")]})
        with self.assertRaisesRegex(PlacementError, "^d has a net named in_7 that is not on its port in_7, and the"):
            placed_def(f, pins, n, constructive(f, pins, n))


def _mixed(d):
    """a placement of the ten-gate random design on a 2 x 2 fabric of the mixed-gate tile"""
    path = os.path.join(d, "mixed.json")
    rc, _, err = sasic("place", "fabric/fabric_11x66.yaml", random_design(10), "--cols", "2", "--rows", "2",
                       "--effort", "0", "-o", path)
    assert rc == 0, err
    return path


class CliTest(unittest.TestCase):
    def test_check(self):
        rc, out, err = sasic("check", "fabric/nand2_11x66.yaml")
        self.assertEqual((rc, err), (0, ""))
        self.assertRegex(out, r"^nand2_11x66: 66 sites x 11 rows, 145 cells \(.*66 sky130_fd_sc_hd__nand2_2.*\), "
                              r"power grid on met1, met4 and met5, rings with a margin of 16 sites and 3 rows\n$")
        bad = write(SMALL.replace('origin_sites: { x: 1, y: 0 } }', 'origin_sites: { x: 2, y: 0 } }'))
        rc, out, err = sasic("check", bad)
        self.assertEqual((rc, out), (1, ""))
        self.assertEqual(err.splitlines(), [f"{bad}: row 0: sites 1-1 are empty",
                                            f"{bad}: row 0: A_P_0 (sites 4-5) overlaps A_G (sites 2-4)"])

    def test_fabric(self):
        with tempfile.TemporaryDirectory() as d:
            out_def = os.path.join(d, "f.def")
            rc, out, err = sasic("fabric", "fabric/nand2_11x66.yaml", "--cols", "10", "--rows", "10", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(out, "nand2_11x66_10x10: 10 x 10 tiles, die 312.800 x 310.080 um, 14500 cells "
                                  f"(200 clock, 3400 infra, 10900 logic), 110 rows, 122 pins{GRID} -> {out_def}\n")
            f = build_fabric(load_tile(NAND2), 10, 10)
            with open(out_def) as fh:
                self.assertEqual(fh.read(), fabric_def(f, plan(f.die_w, f.die_h)))
            # the size the description gives, a name and a margin of one's own
            rc, out, err = sasic("fabric", write(SMALL), "--name", "tiny", "--margin-sites", "40", "--margin-rows", "20",
                                 "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertTrue(out.startswith("tiny: 3 x 2 tiles, die 52.000 x 88.000 um, 42 cells "))

    def test_place_then_def(self):
        design = random_design(60, flops=5)
        with tempfile.TemporaryDirectory() as d:
            placement, out_def = os.path.join(d, "p.json"), os.path.join(d, "p.def")
            size = ("--cols", "3", "--rows", "3")
            rc, out, err = sasic("place", "fabric/nand2_11x66.yaml", design, *size, "--effort", "100", "-o", placement)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"^sasic_top on nand2_11x66_3x3: 69 cells placed, wirelength \d+\.\d\d mm "
                                  r"\(\d+\.\d\d mm before annealing\), 6900 moves, \d+\.\d s -> " + re.escape(placement))
            tile, n = load_tile(NAND2), load_netlist(design)
            f, _, pl = read_placement(placement, tile, n)
            pins = plan(f.die_w, f.die_h)
            self.assertEqual(f"{wirelength(f, pins, n, pl) / 1e6:.2f}", re.search(r"wirelength (\S+) mm", out).group(1))
            self.assertLess(wirelength(f, pins, n, pl), wirelength(f, pins, n, constructive(f, pins, n)))

            # the same again is the same placement, another seed another one
            again = os.path.join(d, "again.json")
            for seed, same in (("1", True), ("2", False)):
                sasic("place", "fabric/nand2_11x66.yaml", design, *size, "--effort", "100", "--seed", seed, "-o", again)
                with open(placement) as a, open(again) as b:
                    self.assertEqual(a.read() == b.read(), same)

            rc, out, err = sasic("def", "fabric/nand2_11x66.yaml", design, placement, "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(out, f"sasic_top on nand2_11x66_3x3: 1305 cells, 69 of them the design's, "
                                  f"{len(n.nets)} nets{GRID} -> {out_def}\n")
            with open(out_def) as fh:
                self.assertEqual(fh.read(), placed_def(f, pins, n, pl))

            # --effort 0 keeps the first placement, --seconds stops at the clock
            rc, out, err = sasic("place", "fabric/nand2_11x66.yaml", design, *size, "--effort", "0", "-o", again)
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(read_placement(again, tile, n)[2], constructive(f, pins, n))
            rc, out, err = sasic("place", "fabric/nand2_11x66.yaml", design, *size, "--seconds", "0.2", "-o", again)
            self.assertEqual((rc, err), (0, ""))
            self.assertIn(", 0.2 s of annealing, ", out)

    def test_a_fabric_with_a_clock_tree_of_its_own(self):
        design = random_design(60, flops=30)
        tile = unwired()  # the tree whose leaf buffers drive what the design has on the clock
        with tempfile.TemporaryDirectory() as d:
            placement, clock, out_def, svg = (os.path.join(d, x) for x in ("p.json", "c.json", "p.def", "p.svg"))
            rc, out, err = sasic("check", tile)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r", a clock tree of its own \(trunk buffer R0_CB, leaf buffer R5_CB, gates R5_N2R_0 "
                                  r"and R0_N2L_0, gated blocks of 8 tiles a side\)\n$")
            rc, out, err = sasic("fabric", tile, "--cols", "3", "--rows", "3", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"1305 cells \(28 clock, 306 infra, 971 logic\), .*, "
                                  r"a clock tree of 10 buffers and 10 gates -> ")
            sasic("place", tile, design, "--cols", "3", "--rows", "3", "--effort", "20", "-o", placement)
            # the tree is the fabric's: the fanout asked for is not what decides it
            rc, out, err = sasic("clock", tile, design, placement, "--fanout", "4", "-o", clock)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"^sasic_top on nand2h_11x66_3x3: clock clk to 30 cells through the fabric's tree "
                                  r"\(10 buffers and 10 gates, 4 in a row\): it runs in (\d) of the 9 tiles and 1 of "
                                  r"the 1 gated block, through \d+ buffers, wire \d+\.\d\d mm, latency \d+\.\d um, "
                                  r"skew \d+\.\d um -> " + re.escape(clock))
            on = int(re.search(r"it runs in (\d+) of", out).group(1))
            t, n = load_tile(tile), load_netlist(design)
            f, _, pl = read_placement(placement, t, n)
            self.assertEqual(on, len({(f.cells[c].tx, f.cells[c].ty) for i, c in pl.items()
                                      if n.cells[i].endswith("dfbbp_1")}))
            pins = plan(f.die_w, f.die_h)
            tree = read_tree(clock, layout(f, pins), n, pl, pins)

            rc, out, err = sasic("def", tile, design, placement, "--clock", clock, "--tie", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, rf"94 of them the design's, the fabric's clock tree running in {on} of its 9 tiles "
                                  r"\(10 clock buffers, 10 gates\), \d+ open inputs tied, ")
            with open(out_def) as fh:
                text = fh.read()
            self.assertEqual(text, placed_def(f, pins, n, pl, tree, tie=True))
            self.assertEqual(text.count(" + USE CLOCK ;"), 1 + 10 + 10 - (9 - on))

            rc, out, err = sasic("draw", tile, design, placement, "--clock", clock, "-o", svg)
            self.assertEqual((rc, err), (0, ""))
            with open(svg) as fh:
                self.assertIn(f"the rest of it, held still ({2 * (9 - on)})", fh.read())

            # the tree is a choice: --tree fabric is the default here, --tree built builds one for the design
            again = os.path.join(d, "c2.json")
            rc, out, err = sasic("clock", tile, design, placement, "--tree", "fabric", "--fanout", "4", "-o", again)
            self.assertEqual((rc, err), (0, ""))
            with open(clock) as a, open(again) as b:
                self.assertEqual(a.read(), b.read())
            rc, out, err = sasic("clock", tile, design, placement, "--tree", "built", "--fanout", "4", "-o", again)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"^sasic_top on nand2h_11x66_3x3: clock clk to 30 cells through \d+ buffers in 2 "
                                  r"levels, wire ")
            rc, out, err = sasic("def", tile, design, placement, "--clock", again, "--tie", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"94 of them the design's, \d+ clock buffers, \d+ open inputs tied, ")
            with open(out_def) as fh:
                self.assertNotIn(" + USE CLOCK ;", fh.read())
            # a tile without a tree of its own has only the built one
            plain = "fabric/nand2_11x66.yaml"
            sasic("place", plain, design, "--cols", "3", "--rows", "3", "--effort", "0", "-o", placement)
            rc, out, err = sasic("clock", plain, design, placement, "--tree", "fabric", "-o", again)
            self.assertEqual((rc, out), (1, ""))
            self.assertRegex(err, r"^sasic: \S*nand2_11x66\.yaml describes no clock tree of its own \(clock_tree\): "
                                  r"a tree is built for the design\n$")
            rc, out, err = sasic("clock", plain, design, placement, "--tree", "built", "-o", again)
            self.assertEqual((rc, err), (0, ""))

    def test_a_fabric_whose_flip_flops_are_wired_to_its_clock_tree(self):
        design = random_design(60, flops=30)
        tile, size = "fabric/nand2h_11x66.yaml", ("--cols", "3", "--rows", "3")
        with tempfile.TemporaryDirectory() as d:
            bare, routed, kept, placement, clock, out_def, svg = (
                os.path.join(d, x) for x in ("f.def", "r.def", "w.def", "p.json", "c.json", "p.def", "p.svg"))
            rc, out, err = sasic("check", tile)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r", gated blocks of 8 tiles a side, 8 clock inputs of a tile wired to its leaf "
                                  r"buffer\)\n$")
            # the tree has a net for each leaf buffer too: nine more than on the tile without the wiring
            rc, out, err = sasic("fabric", tile, *size, "--tree", "-o", bare)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r", a clock tree of 10 buffers and 10 gates on 21 nets, every input tied -> ")
            with open(bare) as fh, open(routed, "w") as out_fh:
                out_fh.write(fake_route(fh.read()))
            rc, out, err = sasic("tree", tile, *size, routed, "-o", kept)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"^nand2h_11x66_3x3: the 21 nets of its clock tree as ")

            sasic("place", tile, design, *size, "--effort", "20", "-o", placement)
            rc, out, err = sasic("clock", tile, design, placement, "-o", clock)
            self.assertEqual((rc, err), (0, ""))
            m = re.search(r"it runs in (\d) of the 9 tiles and 1 of the 1 gated block, through \d+ buffers, and clocks "
                          r"(\d+) of the fabric's 72 flip-flops, (\d+) of them not the design's, wire ", out)
            on, clocked, idle = (int(v) for v in m.groups())
            self.assertEqual((clocked, idle), (8 * on, 8 * on - 30))
            # no tree is built for a design on this tile
            rc, out, err = sasic("clock", tile, design, placement, "--tree", "built", "-o", os.path.join(d, "c2.json"))
            self.assertEqual((rc, out), (1, ""))
            self.assertRegex(err, r"^sasic: \S*nand2h_11x66\.yaml wires the clock inputs of its flip-flops to its own "
                                  r"clock tree \(clock_tree\.loads\): no other tree can be built for a design\n$")

            rc, out, err = sasic("def", tile, design, placement, "--clock", clock, "--tie", "--tree-wires", kept,
                                 "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"the wires of the fabric's clock tree on 21 nets \(31\.5 um of wire, 21 vias\), ")
            with open(out_def) as fh:
                text = fh.read()
            self.assertEqual(text.count("+ FIXED met1"), 21)
            self.assertNotIn(" + USE CLOCK ;", text)  # every net of the clock has its wires
            self.assertEqual(text.count(" CLK )"), 72)
            # the routed design has its own names on the flip-flops it uses, and is still found to have the wires
            with open(routed, "w") as fh:
                fh.write(fake_route(text))
            rc, out, err = sasic("tree", tile, *size, routed, "--same-as", kept)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"the 21 nets of its clock tree as \S+r\.def has them routed, 31\.5 um of wire, "
                                  r"21 vias, the same metal as in \S+w\.def\n$")
            rc, out, err = sasic("draw", tile, design, placement, "--clock", clock, "--tree-wires", kept, "-o", svg)
            self.assertEqual((rc, err), (0, ""))
            with open(svg) as fh:
                self.assertNotIn("<line ", fh.read())

    def test_the_fabrics_clock_tree_routed_once(self):
        design = random_design(60, flops=30)
        tile, size = unwired(), ("--cols", "3", "--rows", "3")
        with tempfile.TemporaryDirectory() as d:
            bare, v, routed, kept, placement, clock, out_def, out_v, svg = (
                os.path.join(d, x) for x in ("f.def", "f.v", "r.def", "w.def", "p.json", "c.json", "p.def", "p.v", "p.svg"))
            # the fabric for a router: its tree's nets, every input tied, and the netlist of it
            rc, out, err = sasic("fabric", tile, *size, "--tree", "-o", bare, "--verilog", v)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r", a clock tree of 10 buffers and 10 gates on 12 nets, every input tied -> \S+f\.def, "
                                  r"its netlist -> \S+f\.v\n$")
            t = load_tile(tile)
            f = build_fabric(t, 3, 3)
            pins = plan(f.die_w, f.die_h)
            with open(bare) as fh:
                text = fh.read()
            self.assertEqual(text, tree_def(f, pins))
            with open(v) as fh:
                self.assertEqual(fh.read(), tree_verilog(f, pins))
            rc, out, err = sasic("fabric", tile, *size, "--tree", "--no-tie", "-o", out_def)
            self.assertRegex(out, r" on 12 nets -> ")
            rc, out, err = sasic("fabric", tile, *size, "-o", out_def, "--verilog", v)
            self.assertEqual((rc, out, err), (1, "", "sasic: --verilog writes the netlist of the fabric with its clock "
                                                     "tree's nets: give --tree too\n"))
            rc, out, err = sasic("fabric", "fabric/nand2_11x66.yaml", *size, "--tree", "-o", out_def)
            self.assertEqual((rc, out), (1, ""))
            self.assertRegex(err, r"nand2_11x66\.yaml describes no clock tree of its own \(clock_tree\): the fabric has "
                                  r"no tree to route\n$")

            # a router draws the wires, and sasic tree keeps those of the tree
            with open(routed, "w") as fh:
                fh.write(fake_route(text))
            rc, out, err = sasic("tree", tile, *size, routed, "-o", kept)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"^nand2h_11x66_3x3: the 12 nets of its clock tree as \S+r\.def has them routed, "
                                  r"18\.0 um of wire, 12 vias -> \S+w\.def\n$")
            wires = read_wires(kept, f, pins)
            with open(kept) as fh:
                self.assertEqual(fh.read(), wires_def(f, pins, wires))
            for args, why in (((*size, bare), r"f\.def: the net clk of the clock tree of nand2h_11x66_3x3 has no wires"),
                              (("--cols", "4", "--rows", "3", kept), r"w\.def: not a DEF of nand2h_11x66_4x3, whose die"),
                              ((*size, v), r"f\.v: not a DEF of nand2h_11x66_3x3, whose die")):
                rc, out, err = sasic("tree", tile, *args, "-o", os.path.join(d, "x.def"))
                self.assertEqual((rc, out), (1, ""))
                self.assertRegex(err, "^sasic: .*" + why)
            rc, out, err = sasic("tree", tile, *size, routed)
            self.assertEqual((rc, out, err), (1, "", "sasic: nothing to do: -o keeps the tree's wires, --same-as "
                                                     "compares them with wires kept before\n"))
            rc, out, err = sasic("fabric", tile, *size, "--tree-wires", kept, "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r" on 12 nets with their wires \(18\.0 um of wire, 12 vias\), every input tied -> ")
            with open(out_def) as fh:
                self.assertEqual(fh.read(), tree_def(f, pins, wires=wires))

            # every design on the fabric has them from then on
            sasic("place", tile, design, *size, "--effort", "20", "-o", placement)
            sasic("clock", tile, design, placement, "-o", clock)
            rc, out, err = sasic("def", tile, design, placement, "--clock", clock, "--tie", "--tree-wires", kept,
                                 "-o", out_def, "--verilog", out_v)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"gates\), the wires of the fabric's clock tree on 12 nets \(18\.0 um of wire, "
                                  r"12 vias\), \d+ open inputs tied, ")
            n = load_netlist(design)
            _, n, pl = read_placement(placement, t, n)
            tree = read_tree(clock, layout(f, pins), n, pl, pins)
            with open(out_def) as fh:
                text = fh.read()
            self.assertEqual(text, placed_def(f, pins, n, pl, tree, tie=True, wires=wires))
            self.assertEqual(text.count("+ FIXED met1"), 12)
            # a routed design is checked against the wires kept: the same metal, or the nets that differ
            with open(routed, "w") as fh:
                fh.write(fake_route(text))
            rc, out, err = sasic("tree", tile, *size, routed, "--same-as", kept)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"has them routed, 18\.0 um of wire, 12 vias, the same metal as in \S+w\.def\n$")
            with open(routed, "w") as fh:
                fh.write(fake_route(text).replace("+ FIXED met1 ( 1000 2000 )", "+ FIXED met1 ( 1000 2100 )"))
            rc, out, err = sasic("tree", tile, *size, routed, "--same-as", kept)
            self.assertEqual((rc, out), (1, ""))
            self.assertRegex(err, r"^sasic: \S+r\.def: 1 net of the clock tree of nand2h_11x66_3x3 does not have the "
                                  r"wires of \S+w\.def, the first the one joining \S+, the pin clk\n$")
            rc, out, err = sasic("draw", tile, design, placement, "--clock", clock, "--tree-wires", kept, "-o", svg)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"its clock tree, the wires of the fabric's clock tree drawn -> ")
            with open(svg) as fh:
                self.assertIn('<path class="ct" d="M', fh.read())
            # the design's clock has to be in the fabric's tree: not out of any tree, and not in one built for it
            refused = (r"^sasic: sasic_top does not have the fabric's clock tree as it is routed: no net joins .* has to "
                       r"go through the fabric's tree \(sasic clock, without --tree built\)\n$")
            rc, out, err = sasic("def", tile, design, placement, "--tree-wires", kept, "-o", out_def)
            self.assertEqual((rc, out), (1, ""))
            self.assertRegex(err, refused)
            sasic("clock", tile, design, placement, "--tree", "built", "-o", clock)
            rc, out, err = sasic("def", tile, design, placement, "--clock", clock, "--tree-wires", kept, "-o", out_def)
            self.assertEqual((rc, out), (1, ""))
            self.assertRegex(err, refused)

    def test_clock_then_def(self):
        design = random_design(60, flops=30)
        tile = "fabric/nand2_11x66.yaml"
        with tempfile.TemporaryDirectory() as d:
            placement, clock, out_def = (os.path.join(d, x) for x in ("p.json", "c.json", "p.def"))
            sasic("place", tile, design, "--cols", "3", "--rows", "3", "--effort", "20", "-o", placement)
            rc, out, err = sasic("clock", tile, design, placement, "--fanout", "4", "-o", clock)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"^sasic_top on nand2_11x66_3x3: clock clk to 30 cells through \d+ buffers in 2 levels, "
                                  r"wire \d+\.\d\d mm, latency \d+\.\d um, skew \d+\.\d um -> " + re.escape(clock))
            t, n = load_tile(NAND2), load_netlist(design)
            f, _, pl = read_placement(placement, t, n)
            pins = plan(f.die_w, f.die_h)
            spec, tree = read_tree(clock, layout(f, pins), n, pl, pins)
            self.assertEqual(spec.fanout, 4)
            buffers = sum(1 for _, k, _ in tree.nodes if k == "buf")
            self.assertEqual(int(re.search(r"through (\d+) buffers", out).group(1)), buffers)

            rc, out, err = sasic("def", tile, design, placement, "--clock", clock, "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(out, f"sasic_top on nand2_11x66_3x3: 1305 cells, 94 of them the design's, "
                                  f"{buffers} clock buffers, {len(n.nets)} nets{GRID} -> {out_def}\n")
            with open(out_def) as fh:
                self.assertEqual(fh.read(), placed_def(f, pins, n, pl, (spec, tree)))

            # a limit that cannot be met is a warning, the tree is still written
            os.remove(clock)
            rc, out, err = sasic("clock", tile, design, placement, "--max-skew", "0", "--max-latency", "1", "-o", clock)
            self.assertEqual(rc, 0)
            self.assertRegex(err, r"^sasic: warning: skew \d+\.\d um is over the limit of 0\.0 um\n"
                                  r"sasic: warning: latency \d+\.\d um is over the limit of 1\.0 um\n$")
            self.assertTrue(os.path.exists(clock))

            for args, message in (
                (("clock", tile, design, placement, "--fanout", "1", "-o", out_def),
                 "sasic: the fanout has to be at least 2, not 1\n"),
                (("clock", tile, design, placement, "--fanout", "2", "-o", out_def),
                 "sasic: the tree needs 30 buffers and the fabric has 18 clock cells\n"),
                (("clock", tile, design, placement, "--max-skew", "-1", "-o", out_def),
                 "sasic: a length cannot be negative\n"),
                (("def", tile, design, placement, "--clock", placement, "-o", out_def),
                 f"sasic: {placement}: not a clock tree written by sasic clock "),
                (("def", tile, random_design(60, flops=29), placement, "--clock", clock, "-o", out_def),
                 f"sasic: {placement}: not a placement of sasic_top on nand2_11x66_3x3: "),
            ):
                os.path.exists(out_def) and os.remove(out_def)
                rc, out, err = sasic(*args)
                self.assertEqual((rc, out), (1, ""), args)
                self.assertTrue(err.startswith(message), err)
                self.assertFalse(os.path.exists(out_def))

    def test_repair_then_def(self):
        design = random_design(60, flops=30)
        tile = "fabric/nand2_11x66.yaml"
        with tempfile.TemporaryDirectory() as d:
            placement, clock, repair, out_def = (os.path.join(d, x) for x in ("p.json", "c.json", "r.json", "p.def"))
            sasic("place", tile, design, "--cols", "3", "--rows", "3", "--effort", "20", "-o", placement)
            sasic("clock", tile, design, placement, "-o", clock)
            rc, out, err = sasic("repair", tile, design, placement, "-o", repair)
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(out, "sasic_top on nand2_11x66_3x3: 1 net over the fanout limit of 16, 1 repeated through "
                                  f"2 of the 41 free buffers -> {repair}\n")
            t, n = load_tile(NAND2), load_netlist(design)
            f, _, pl = read_placement(placement, t, n)
            pins = plan(f.die_w, f.die_h)
            rep = read_repair(repair, f, pins, n, pl)
            self.assertEqual((rep.max_fanout, list(rep.nets), len(rep.buffers(n))), (16, ["rst_n"], 2))
            tree = read_tree(clock, layout(f, pins), n, pl, pins)

            rc, out, err = sasic("def", tile, design, placement, "--clock", clock, "--repair", repair, "--tie", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            tied = len(open_inputs(f, pl, design_nets(f, n, pl, tree, rep)))
            self.assertEqual(out, f"sasic_top on nand2_11x66_3x3: 1305 cells, 94 of them the design's, 2 clock buffers, "
                                  f"2 buffers on 1 repeated net, {tied} open inputs tied, {len(n.nets)} nets{GRID} -> {out_def}\n")
            with open(out_def) as fh:
                self.assertEqual(fh.read(), placed_def(f, pins, n, pl, tree, rep, tie=True))
            # each of the three is its own choice
            rc, out, err = sasic("def", tile, design, placement, "--tie", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertIn(", 94 of them the design's, ", out)
            self.assertRegex(out, r"the design's, \d+ open inputs tied, ")
            with open(out_def) as fh:
                self.assertEqual(fh.read(), placed_def(f, pins, n, pl, tie=True))

            # hold padding: the endpoints a timer names get spare buffers, and a second pass adds to the first
            hold, slacks = os.path.join(d, "h.json"), os.path.join(d, "sta.log")
            ffs = [i for i, typ in n.cells.items() if typ == P + "dfbbp_1"]
            with open(slacks, "w") as fh:
                fh.write(f"@@ hold_wns -0.15\n@@ hold_violation {ffs[0]}/D -0.15\n@@ hold_violation {ffs[1]}/D -0.05\n"
                         f"@@ hold_violation {ffs[0]}/SET_B -0.01\n")
            rc, out, err = sasic("hold", tile, design, placement, slacks, "--repair", repair, "-o", hold)
            self.assertEqual(rc, 0)
            self.assertEqual(out, "sasic_top on nand2_11x66_3x3: 3 endpoints with hold slack under 0 ns, 2 padded with "
                                  f"3 of the 39 free buffers -> {hold}\n")
            self.assertEqual(err, f"sasic: warning: {ffs[0]}/SET_B (-0.01 ns) is left as it is: nothing drives it\n")
            pad = read_hold(hold, f, pins, n, pl, rep)
            self.assertEqual({k: len(v) for k, v in pad.pads.items()}, {(ffs[0], "D"): 2, (ffs[1], "D"): 1})
            rc, out, err = sasic("def", tile, design, placement, "--clock", clock, "--repair", repair, "--hold", hold,
                                 "--tie", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertIn(", 2 buffers on 1 repeated net, 3 buffers in front of 2 endpoints, ", out)
            with open(out_def) as fh:
                self.assertEqual(fh.read(), placed_def(f, pins, n, pl, tree, rep, tie=True, hold=pad))
            with open(slacks, "w") as fh:
                fh.write(f"{ffs[0]}/D -0.02\n")
            rc, out, err = sasic("hold", tile, design, placement, slacks, "--repair", repair, "--add", hold, "-o", hold)
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(out, "sasic_top on nand2_11x66_3x3: 1 endpoint with hold slack under 0 ns, 1 padded with "
                                  f"1 of the 36 free buffers, 4 buffers in front of 2 endpoints in all -> {hold}\n")
            picture = os.path.join(d, "p.svg")
            rc, out, err = sasic("draw", tile, design, placement, "--clock", clock, "--repair", repair, "--hold", hold,
                                 "-o", picture)
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(out, "sasic_top on nand2_11x66_3x3: 94 cells, its clock tree, 2 repair buffers, "
                                  f"4 hold buffers drawn -> {picture}\n")
            with open(picture) as fh:
                self.assertEqual(fh.read(), placement_svg(f, pins, n, pl, tree, rep, read_hold(hold, f, pins, n, pl, rep)))
            rc, out, err = sasic("draw", tile, design, placement, "-o", picture)
            self.assertEqual((rc, out, err), (0, f"sasic_top on nand2_11x66_3x3: 94 cells drawn -> {picture}\n", ""))
            # a padding is of one placement and one repair: without the repair its buffers may be the repair's
            with open(slacks, "w") as fh:
                fh.write("nothing to see\n")
            rc, out, err = sasic("hold", tile, design, placement, slacks, "-o", os.path.join(d, "h2.json"))
            self.assertEqual((rc, out), (1, ""))
            self.assertEqual(err, f"sasic: {slacks}: expected an endpoint and its hold slack in ns, not 'nothing to see'\n")
            self.assertFalse(os.path.exists(os.path.join(d, "h2.json")))

            # the mixed-gate tile has tie cells too
            mixed_tile, small = "fabric/fabric_11x66.yaml", random_design(10)
            rc, out, err = sasic("def", mixed_tile, small, _mixed(d), "--tie", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            m, mn = load_tile(os.path.join(ROOT, mixed_tile)), load_netlist(small)
            mf, _, mpl = read_placement(os.path.join(d, "mixed.json"), m, mn)
            self.assertIn(f", {len(open_inputs(mf, mpl, mn.nets))} open inputs tied, ", out)
            with open(out_def) as fh:
                self.assertEqual(fh.read(), placed_def(mf, plan(mf.die_w, mf.die_h), mn, mpl, tie=True))

            # a pin counted as more loads than the limit: every net with an output pin gets a buffer for it
            rc, out, err = sasic("repair", tile, design, placement, "--pin-load", "17", "-o", repair)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r": \d+ nets over the fanout limit of 16 with a pin counted as 17 loads, \d+ repeated ")
            heavy = read_repair(repair, f, pins, n, pl)
            # the nets a cell of the design drives onto a pin, a tie cell's left out: those never switch
            on_pins = [net for net, terms in n.nets.items()
                       if (driver(f, n, terms) or (None,))[0] is not None and any(inst is None for inst, _ in terms)
                       and not n.cells[driver(f, n, terms)[0]].endswith("conb_1")]
            self.assertEqual((heavy.pin_load, sorted(set(heavy.nets) - {"rst_n"})), (17, sorted(on_pins)))
            self.assertGreater(len(on_pins), 3)
            rc, out, err = sasic("def", tile, design, placement, "--repair", repair, "--tie", "-o", out_def,
                                 "--verilog", os.path.join(d, "p.v"))
            self.assertEqual((rc, err), (0, ""))

            # nets that are left are named, the rest is still repaired
            rc, out, err = sasic("repair", tile, design, placement, "--max-fanout", "2", "-o", repair)
            self.assertEqual(rc, 0)
            self.assertRegex(out, r": \d+ nets over the fanout limit of 2, \d+ repeated through \d+ of the 41 free buffers -> ")
            warned = err.splitlines()
            self.assertEqual(len(warned), 6)
            self.assertRegex(warned[0], r"^sasic: warning: \S+ \(\d+ loads\) is left as it is: it needs \d+ buffers and \d+ are free$")
            self.assertRegex(warned[5], r"^sasic: warning: \d+ more nets left as they are$")
            read_repair(repair, f, pins, n, pl)

            for args, message in (
                (("repair", tile, design, placement, "--max-fanout", "1", "-o", out_def),
                 "sasic: the fanout limit has to be at least 2, not 1\n"),
                (("def", tile, design, placement, "--repair", clock, "-o", out_def),
                 f"sasic: {clock}: not a repair written by sasic repair "),
                (("def", tile, design, placement, "--repair", os.path.join(d, "none.json"), "-o", out_def),
                 f"sasic: {os.path.join(d, 'none.json')}: No such file or directory\n"),
            ):
                os.path.exists(out_def) and os.remove(out_def)
                rc, out, err = sasic(*args)
                self.assertEqual((rc, out), (1, ""), args)
                self.assertTrue(err.startswith(message), err)
                self.assertFalse(os.path.exists(out_def))

    @unittest.skipUnless(shutil.which("yosys"), "needs yosys")
    def test_a_design_given_as_verilog(self):
        design = random_design(60, flops=5)
        with tempfile.TemporaryDirectory() as d:
            verilog = os.path.join(d, "design.v")
            subprocess.run(["yosys", "-q", "-p", f"read_json {design}; write_verilog -noattr -norename {verilog}"], check=True)
            a, b = os.path.join(d, "a.json"), os.path.join(d, "b.json")
            tile = "fabric/nand2_11x66.yaml"
            rc, out, err = sasic("place", tile, verilog, "--cols", "2", "--rows", "2", "--effort", "5", "-o", a)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"^sasic_top on nand2_11x66_2x2: 69 cells placed, ")
            sasic("place", tile, design, "--cols", "2", "--rows", "2", "--effort", "5", "-o", b)
            t = load_tile(NAND2)
            _, _, pa = read_placement(a, t, load_netlist(verilog))
            _, _, pb = read_placement(b, t, load_netlist(design))
            # the same cells, each on a cell of its type; where exactly depends on the order the file lists them in
            self.assertEqual(set(pa), set(pb))
            out_def = os.path.join(d, "v.def")
            rc, out, err = sasic("def", tile, verilog, a, "--tie", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            rc, out, err = sasic("place", tile, save("module m (input a); always @(a) ; endmodule", "bad.v"), "-o", a)
            self.assertEqual((rc, out), (1, ""))
            self.assertRegex(err, r"^sasic: \S+bad.v:1: 'always': only a gate-level netlist can be read")

    def test_repair_counts_constants_and_warns_about_nets_nothing_drives(self):
        cells = [("t", P + "conb_1", {"LO": [2]})]
        cells += [(f"u{k}", P + "inv_2", {"A": [2], "Y": [10 + k]}) for k in range(20)]
        cells += [(f"v{k}", P + "inv_2", {"A": [3], "Y": [40 + k]}) for k in range(18)]
        design = save({"modules": {"sasic_top": module(cells=cells, wires=[("zero", [2], False), ("loose", [3], False)])}})
        with tempfile.TemporaryDirectory() as d:
            placement, repair = os.path.join(d, "p.json"), os.path.join(d, "r.json")
            sasic("place", "fabric/nand2_11x66.yaml", design, "--cols", "2", "--rows", "2", "--effort", "0", "-o", placement)
            rc, out, err = sasic("repair", "fabric/nand2_11x66.yaml", design, placement, "-o", repair)
            self.assertEqual(rc, 0)
            self.assertEqual(out, "sasic_top on nand2_11x66_2x2: 2 nets over the fanout limit of 16, 0 repeated through "
                                  f"0 of the 20 free buffers, 1 constant left to sasic def --tie -> {repair}\n")
            self.assertEqual(err, "sasic: warning: loose (18 loads) is left as it is: nothing drives it\n")
            # tie-off takes the constant's loads in other tiles than its tie cell, and says how many
            out_def = os.path.join(d, "wide.def")
            rc, out, err = sasic("def", "fabric/nand2_11x66.yaml", design, placement, "--tie", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            t, n = load_tile(NAND2), load_netlist(design)
            f, _, pl = read_placement(placement, t, n)
            far = far_constants(f, pl, n.nets)
            self.assertTrue(0 < len(far) <= 20)
            self.assertRegex(out, rf" open inputs tied, {len(far)} loads? of constants tied in (its own tile|their own tiles), ")
            with open(out_def) as fh:
                text = fh.read()
            zero = [l for l in text.splitlines() if l.startswith("- zero ")][0]
            self.assertEqual(zero.count("("), 1 + 20 - len(far))

    def test_a_design_with_more_inverters_than_the_fabric(self):
        design = random_design(60, flops=5)            # 20 inverters, and one tile has 19
        t = load_tile(NAND2)
        with tempfile.TemporaryDirectory() as d:
            f = lambda name: os.path.join(d, name)
            rc, out, err = sasic("place", "fabric/nand2_11x66.yaml", design, "--cols", "1", "--rows", "1",
                                 "--effort", "20", "-o", f("p.json"))
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(out, r"^sasic_top on nand2_11x66_1x1: 70 cells placed, 6 inv_2 on nand2_2 cells, wirelength ")
            n = load_netlist(design)
            fabric, placed, pl = read_placement(f("p.json"), t, n)
            moved = sorted(inst for inst in n.cells if placed.cells[inst] != n.cells[inst])
            self.assertEqual(len(moved), 6)
            self.assertEqual(len(pl), 70)              # the 69 cells of the design and the tie cell for the stand-ins
            # every later step reads the design the same way
            for args in (("clock", "-o", f("c.json")), ("repair", "-o", f("r.json")),
                         ("draw", "--clock", f("c.json"), "--repair", f("r.json"), "-o", f("p.svg")),
                         ("def", "--clock", f("c.json"), "--repair", f("r.json"), "--tie", "-o", f("p.def"))):
                rc, out, err = sasic(args[0], "fabric/nand2_11x66.yaml", design, f("p.json"), *args[1:])
                self.assertEqual((rc, err), (0, ""), args)
            self.assertRegex(out, r"145 cells, 70 of them the design's")
            with open(f("p.def")) as fh:
                text = fh.read()
            for inst in moved:
                self.assertRegex(text, rf"- {re.escape(_instance(inst))} \S+nand2_2 \+ FIXED")
                self.assertEqual(len(re.findall(rf"\( {re.escape(_instance(inst))} B \)", text)), 1)

    def test_place_and_def_errors(self):
        design = random_design(60, flops=5)
        with tempfile.TemporaryDirectory() as d:
            placement, out_def = os.path.join(d, "p.json"), os.path.join(d, "p.def")
            tile = "fabric/nand2_11x66.yaml"
            for args, message in (
                (("place", tile, random_design(60, flops=9), "--cols", "1", "--rows", "1", "-o", placement),
                 r"sasic: sasic_top does not fit on nand2_11x66_1x1: it needs 9 \S+dfbbp_1 \(the fabric has 8\)$"),
                (("place", tile, random_design(120), "--cols", "1", "--rows", "1", "-o", placement),
                 r"sasic: sasic_top does not fit on nand2_11x66_1x1: it needs 43 \S+inv_2 \(the fabric has 19\), 77 "
                 r"\S+nand2_2 \(the fabric has 66\); the cells that can stand in have no room for the rest either$"),
                (("place", tile, "nowhere.json", "-o", placement), "sasic: nowhere.json: No such file or directory"),
                (("place", tile, tile, "-o", placement), f"sasic: {tile}: not JSON "),
                (("place", tile, design, "--top", "cpu", "-o", placement), f"sasic: {design}: no module cpu, it has "),
                (("place", tile, design, "--effort", "-1", "-o", placement), "sasic: --effort and --seconds cannot be"),
            ):
                rc, out, err = sasic(*args)
                self.assertEqual((rc, out), (1, ""), args)
                self.assertTrue(re.match(message, err) or err.startswith(message), err)
                self.assertEqual(err.count("\n"), 1)
                self.assertFalse(os.path.exists(placement))
            sasic("place", tile, design, "--cols", "3", "--rows", "3", "--effort", "10", "-o", placement)
            for args, message in (
                (("def", "fabric/fabric_11x66.yaml", design, placement, "-o", out_def),
                 f"sasic: {placement}: made for the tile nand2_11x66, not fabric_11x66\n"),
                (("def", tile, random_design(20), placement, "-o", out_def),
                 f"sasic: {placement}: not a placement of sasic_top on nand2_11x66_3x3: "),
                (("def", tile, design, design, "-o", out_def),
                 f"sasic: {design}: not a placement written by sasic place "),
            ):
                rc, out, err = sasic(*args)
                self.assertEqual((rc, out), (1, ""), args)
                self.assertTrue(err.startswith(message), err)
                self.assertFalse(os.path.exists(out_def))

    def test_errors_exit_1_with_one_line_and_no_traceback(self):
        with tempfile.TemporaryDirectory() as d:
            out_def = os.path.join(d, "f.def")
            for args, message in (
                (("fabric", "nowhere.yaml", "-o", out_def), "sasic: nowhere.yaml: No such file or directory\n"),
                (("fabric", "fabric/nand2_11x66.yaml", "--cols", "0", "-o", out_def),
                 "sasic: a fabric needs at least 1 by 1 tiles, not 0 by 32\n"),
                (("check", "nowhere.yaml"), "sasic: nowhere.yaml: No such file or directory\n"),
            ):
                rc, out, err = sasic(*args)
                self.assertEqual((rc, out, err), (1, "", message))
                self.assertFalse(os.path.exists(out_def))
            # a tile too small for 122 pins on its edges
            rc, out, err = sasic("fabric", write(SMALL), "--cols", "1", "--rows", "1", "-o", out_def)
            self.assertEqual((rc, out), (1, ""))
            self.assertRegex(err, r"^sasic: the die \(14000 x 12000\) is too small for the pin plan: ")
            self.assertFalse(os.path.exists(out_def))


if __name__ == "__main__":
    unittest.main()
