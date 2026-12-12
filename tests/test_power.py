import os
import re
import tempfile
import unittest

from sasic.defout import fabric_def, placed_def
from sasic.fabric import build_fabric
from sasic.netlist import load_netlist
from sasic.pins import plan
from sasic.place import PlacementError, constructive
from sasic.power import PowerError, build_grid, def_vias, grid_problems, has_room, shorts
from sasic.tile import TileError, load_tile

from test_cli import sasic
from test_netlist import P, module, random_design, save
from test_tile import MIXED, NAND2, NAND2B, SMALL, write

with open(NAND2) as _f:
    NAND2_TEXT = _f.read()
RING = "ring:       { width: 1.6, spacing: 1.7, core_offset: 1.5, die_offset: 0.8 }"
VERTICAL = "vertical:   { layer: met4, width: 1.6, power: [16.10], ground: [0.92] }"
HORIZONTAL = "horizontal: { layer: met5, width: 1.6, power: [22.44], ground: [7.48] }"


def changed(old, new):
    assert old in NAND2_TEXT
    return write(NAND2_TEXT.replace(old, new))


def rect(w):
    half = w.width // 2
    return (w.x0, w.y0 - half, w.x1, w.y0 + half) if w.y0 == w.y1 else (w.x0 - half, w.y0, w.x0 + half, w.y1)


def connected(grid, net):
    """whether all the net's wires hang together through its vias (a via joins what its centre is on)"""
    wires = [w for w in grid.wires if w.net == net and w.shape != "DRCFILL"]
    parent = list(range(len(wires)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    stacks = {}
    for v in grid.vias:
        if v.net == net:
            stacks.setdefault((v.x, v.y), set()).update((v.via.layers[0], v.via.layers[2]))
    for (x, y), layers in stacks.items():
        on = [i for i, w in enumerate(wires) if w.layer in layers
              and rect(w)[0] <= x <= rect(w)[2] and rect(w)[1] <= y <= rect(w)[3]]
        for i in on[1:]:
            parent[find(i)] = find(on[0])
    return len({find(i) for i in range(len(wires))}) == 1


class LoadTest(unittest.TestCase):
    def test_the_power_section(self):
        t = load_tile(NAND2)
        p = t.power
        self.assertEqual((p.power_net, p.ground_net), ("VPWR", "VGND"))
        self.assertEqual((p.power_pins, p.ground_pins), (("VPWR", "VPB"), ("VGND", "VNB")))
        self.assertEqual((p.rail_layer, p.rail_width), ("met1", 480))
        self.assertEqual((p.vertical.layer, p.vertical.width, p.vertical.power, p.vertical.ground),
                         ("met4", 1600, (16100,), (920,)))
        self.assertEqual((p.horizontal.layer, p.horizontal.power, p.horizontal.ground), ("met5", (22440,), (7480,)))
        self.assertEqual((p.ring.width, p.ring.spacing, p.ring.core_offset, p.ring.die_offset), (1600, 1700, 1500, 800))
        # 1.5 + 1.6 + 1.7 + 1.6 + 0.8 um, in sites of 0.46 and rows of 2.72 um
        self.assertEqual(p.ring.reach, 7200)
        self.assertEqual(t.ring_margin(), (16, 3))
        self.assertEqual(load_tile(MIXED).power, p)

    def test_a_tile_without_one(self):
        t = load_tile(write(SMALL))
        self.assertIsNone(t.power)
        self.assertIsNone(t.ring_margin())
        f = build_fabric(t, margin_sites=40, margin_rows=20)
        self.assertIsNone(build_grid(f))
        self.assertFalse(has_room(f))
        self.assertEqual(grid_problems(t), [])
        text = fabric_def(f, plan(f.die_w, f.die_h))
        self.assertNotIn("SPECIALNETS", text)
        self.assertNotIn("VIAS", text)

    def test_what_the_loader_refuses(self):
        for old, new, message in (
                (VERTICAL, VERTICAL.replace("met4", "met6"),
                 "power.vertical.layer must be one of met1, met2, met3, met4, met5, not 'met6'"),
                (VERTICAL, VERTICAL.replace("met4", "met1"), r"power.vertical.layer \(met1\) must be above the rails' \(met1\)"),
                (VERTICAL, VERTICAL.replace("power: [16.10]", "power: []"),
                 "power.vertical needs at least one power and one ground strap"),
                (VERTICAL, VERTICAL.replace("16.10", "2.0"),
                 r"power.vertical: the straps at 0.92 and 2 um touch \(1.6 um wide, the tile is 30.36 um wide\)"),
                # the last strap of a tile and the first of the next
                (VERTICAL, VERTICAL.replace("16.10", "30.0"), r"power.vertical: the straps at 30 and 0.92 um touch"),
                (VERTICAL, VERTICAL.replace("16.10", "31.0"), "a strap's centre must be inside the tile, from 0 to 30.36 um"),
                (VERTICAL, VERTICAL.replace("width: 1.6", "width: 1.601"),
                 "power.vertical.width must be an even number of database units, not 1601"),
                (HORIZONTAL, HORIZONTAL.replace("met5", "met4"), "power.horizontal.layer and power.vertical.layer are both met4"),
                (HORIZONTAL, HORIZONTAL.replace("met5", "met2"),
                 "power.ring needs the straps on two neighbouring layers, not met4 and met2"),
                ("  " + HORIZONTAL + "\n", "", "power.ring needs power.horizontal"),
                ("nets:       { power: VPWR, ground: VGND }", "nets:       { power: VPWR, ground: VPWR }",
                 "power.nets gives power and ground the same net, VPWR"),
                ("pins:       { power: [VPWR, VPB], ground: [VGND, VNB] }", "pins:       { power: [], ground: [VGND, VNB] }",
                 "power.pins.power must be a name or a list of names"),
                (RING, RING.replace("spacing: 1.7, ", ""), "power.ring.spacing is missing"),
        ):
            with self.subTest(new=new):
                with self.assertRaisesRegex(TileError, message):
                    load_tile(changed(old, new))

    def test_one_pin_name_and_no_horizontal_straps(self):
        text = NAND2_TEXT.replace("pins:       { power: [VPWR, VPB], ground: [VGND, VNB] }",
                                  "pins:       { power: VPWR, ground: VGND }")
        text = text.replace("  " + HORIZONTAL + "\n", "").replace("  " + RING + "\n", "")
        t = load_tile(write(text))
        self.assertEqual((t.power.power_pins, t.power.ground_pins), (("VPWR",), ("VGND",)))
        self.assertIsNone(t.power.horizontal)
        self.assertIsNone(t.ring_margin())
        g = build_grid(build_fabric(t, 2, 2))
        self.assertEqual(g.layers(), ["met1", "met4"])
        self.assertFalse(g.rings)
        # the pins are then the vertical straps
        self.assertEqual({p.layer for p in g.ports}, {"met4"})
        self.assertEqual([len(p.rects) for p in g.ports], [2, 2])
        self.assertEqual(grid_problems(t), [])
        for net in ("VPWR", "VGND"):
            self.assertTrue(connected(g, net))


class GridTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tile = load_tile(NAND2)
        cls.plain = build_fabric(cls.tile, 2, 3)
        cls.ringed = build_fabric(cls.tile, 2, 3, margin_sites=16, margin_rows=3)

    def test_rails(self):
        f = self.plain
        g = build_grid(f)
        rails = [w for w in g.wires if w.shape == "FOLLOWPIN"]
        self.assertEqual(len(rails), 34)  # one under each of 33 rows and one on top
        self.assertTrue(all((w.layer, w.width, w.x0, w.x1) == ("met1", 480, f.origin_x, f.die_w - f.origin_x) for w in rails))
        # ground under the first row, then power and ground in turn, a row apart
        self.assertEqual([w.net for w in rails[:4]], ["VGND", "VPWR", "VGND", "VPWR"])
        self.assertEqual([w.y0 for w in rails], [f.origin_y + k * 2720 for k in range(34)])
        # 33 rows: the last one faces N, so the rail on top of it is power
        self.assertEqual(rails[-1].net, "VPWR")

    def test_the_rails_are_the_cells_own(self):
        # a cell that faces N has ground at its lower edge, one that faces FS power: as the rail under its row is
        g = build_grid(self.plain)
        rail = {w.y0: w.net for w in g.wires if w.shape == "FOLLOWPIN"}
        for c in self.plain.cells.values():
            self.assertEqual(rail[c.lly], "VGND" if c.orient == "N" else "VPWR")

    def test_without_rings(self):
        f = self.plain
        self.assertFalse(has_room(f))
        g = build_grid(f)
        self.assertFalse(g.rings)
        self.assertEqual(g.layers(), ["met1", "met4", "met5"])
        self.assertFalse(any(w.shape == "RING" for w in g.wires))
        x0, y0 = f.origin_x, f.origin_y
        v = sorted((w.x0, w.net, w.y0, w.y1) for w in g.wires if w.layer == "met4")
        # two straps a tile, each from the first rail of its net to the last, over the whole of both
        self.assertEqual(v, [(x0 + 920, "VGND", y0 - 240, y0 + 32 * 2720 + 240),
                             (x0 + 16100, "VPWR", y0 + 2720 - 240, y0 + 33 * 2720 + 240),
                             (x0 + 30360 + 920, "VGND", y0 - 240, y0 + 32 * 2720 + 240),
                             (x0 + 30360 + 16100, "VPWR", y0 + 2720 - 240, y0 + 33 * 2720 + 240)])
        h = sorted((w.y0, w.net, w.x0, w.x1) for w in g.wires if w.layer == "met5")
        self.assertEqual(h, [(y0 + k * 29920 + at, net, x0, f.die_w - x0)
                             for k in range(3) for at, net in ((7480, "VGND"), (22440, "VPWR"))])
        # a stack of three vias where a strap crosses a rail of its net, one via where it crosses a strap
        names = [d.name for d in g.viadefs()]
        self.assertEqual(names, ["via2_3_1600_480_1_5_320_320", "via3_4_1600_480_1_4_400_400",
                                 "via4_5_1600_480_1_4_400_400", "via5_6_1600_1600_1_1_1600_1600"])
        count = {n: sum(1 for v in g.vias if v.via.name == n) for n in names}
        self.assertEqual(list(count.values()), [68, 68, 68, 12])
        self.assertEqual(shorts(g), [])
        for net in ("VPWR", "VGND"):
            self.assertTrue(connected(g, net))

    def test_with_rings(self):
        f = self.ringed
        self.assertTrue(has_room(f))
        g = build_grid(f)
        self.assertTrue(g.rings)
        x0, y0, x1, y1 = f.origin_x, f.origin_y, f.die_w - f.origin_x, f.die_h - f.origin_y
        rings = {(w.net, w.layer): [] for w in g.wires if w.shape == "RING"}
        for w in g.wires:
            if w.shape == "RING":
                rings[w.net, w.layer].append(rect(w))
        # ground 1.5 um from the cells, power 1.7 um further out; sides on met4, top and bottom on met5
        self.assertEqual(sorted(rings[("VGND", "met4")]), [(x0 - 3100, y0 - 3100, x0 - 1500, y1 + 3100),
                                                           (x1 + 1500, y0 - 3100, x1 + 3100, y1 + 3100)])
        self.assertEqual(sorted(rings[("VGND", "met5")]), [(x0 - 3100, y0 - 3100, x1 + 3100, y0 - 1500),
                                                           (x0 - 3100, y1 + 1500, x1 + 3100, y1 + 3100)])
        self.assertEqual(sorted(rings[("VPWR", "met4")]), [(x0 - 6400, y0 - 6400, x0 - 4800, y1 + 6400),
                                                           (x1 + 4800, y0 - 6400, x1 + 6400, y1 + 6400)])
        # the outer ring is at least die_offset from the die's edge
        for a, b, c, d in rings[("VPWR", "met4")] + rings[("VPWR", "met5")]:
            self.assertTrue(a >= 800 and b >= 800 and c <= f.die_w - 800 and d <= f.die_h - 800)
        # every strap runs on to the outer edge of its net's ring
        for w in g.wires:
            if w.shape == "STRIPE":
                out = 3100 if w.net == "VGND" else 6400
                self.assertEqual((w.y0, w.y1) if w.layer == "met4" else (w.x0, w.x1),
                                 (y0 - out, y1 + out) if w.layer == "met4" else (x0 - out, x1 + out))
        # 4 corners a ring, and where its 4 vertical and 6 horizontal straps (2 and 3 a net) end on it
        per_ring = 4 + 2 * 2 + 2 * 3
        plain = build_grid(self.plain)
        self.assertEqual(len(g.vias) - len(plain.vias), 2 * per_ring)
        self.assertEqual(sum(1 for v in g.vias if v.shape == "RING"), 8)
        self.assertEqual(shorts(g), [])
        for net in ("VPWR", "VGND"):
            self.assertTrue(connected(g, net))

    def test_rings_need_the_whole_margin(self):
        for sites, rows in ((15, 3), (16, 2)):
            self.assertFalse(build_grid(build_fabric(self.tile, 1, 1, margin_sites=sites, margin_rows=rows)).rings)
        self.assertTrue(build_grid(build_fabric(self.tile, 1, 1, margin_sites=40, margin_rows=9)).rings)

    def test_the_same_grid_over_every_tile(self):
        f = build_fabric(self.tile, 3, 4)
        g = build_grid(f)
        seen = {}
        for v in g.vias:
            tx, ty = (v.x - f.origin_x) // 30360, (v.y - f.origin_y) // 29920
            if 0 <= ty < 4:  # the rail on top of the fabric belongs to no tile
                seen.setdefault((tx, ty), set()).add((v.net, v.x - f.origin_x - tx * 30360, v.y - f.origin_y - ty * 29920, v.via.name))
        self.assertEqual(len(seen), 12)
        # a tile has 11 rows, so the rails of the next tile up are the other way round: two kinds of tile, by row
        kinds = {ty: {frozenset(s) for (tx, y), s in seen.items() if y == ty} for ty in range(4)}
        self.assertTrue(all(len(k) == 1 for k in kinds.values()))
        self.assertEqual(kinds[0], kinds[2])
        self.assertEqual(kinds[1], kinds[3])
        self.assertNotEqual(kinds[0], kinds[1])
        # the straps cross at the same places in all of them
        crossings = {frozenset(v for v in s if v[3].startswith("via5_6")) for s in seen.values()}
        self.assertEqual(len(crossings), 1)

    def test_vias(self):
        g = build_grid(self.ringed)
        lines = def_vias(g)
        self.assertEqual(lines[0], "VIAS 4 ;")
        # what OpenROAD's grid generator cuts for the same crossings
        self.assertEqual(lines[1:-1], [
            "- via2_3_1600_480_1_5_320_320 + VIARULE M1M2_PR + CUTSIZE 150 150 + LAYERS met1 via met2 "
            "+ CUTSPACING 170 170 + ENCLOSURE 85 165 55 85 + ROWCOL 1 5 ;",
            "- via3_4_1600_480_1_4_400_400 + VIARULE M2M3_PR + CUTSIZE 200 200 + LAYERS met2 via2 met3 "
            "+ CUTSPACING 200 200 + ENCLOSURE 40 85 65 65 + ROWCOL 1 4 ;",
            "- via4_5_1600_480_1_4_400_400 + VIARULE M3M4_PR + CUTSIZE 200 200 + LAYERS met3 via3 met4 "
            "+ CUTSPACING 200 200 + ENCLOSURE 90 60 100 65 + ROWCOL 1 4 ;",
            "- via5_6_1600_1600_1_1_1600_1600 + VIARULE M4M5_PR + CUTSIZE 800 800 + LAYERS met4 via4 met5 "
            "+ CUTSPACING 800 800 + ENCLOSURE 400 190 310 400 ;"])
        # the metal between two vias of a stack covers the pads of both
        fill = {(w.layer, w.width, w.x1 - w.x0) for w in g.wires if w.shape == "DRCFILL"}
        self.assertEqual(fill, {("met2", 370, 1540), ("met3", 330, 1580)})

    def test_a_grid_that_cannot_be_drawn(self):
        # straps narrower than a via from met4 to met5 needs
        t = load_tile(changed(VERTICAL, VERTICAL.replace("width: 1.6", "width: 1.0")))
        with self.assertRaisesRegex(PowerError, "too small for a via from met4 to met5"):
            build_grid(build_fabric(t, 1, 1))
        self.assertEqual(len(grid_problems(t)), 1)
        t = load_tile(changed(VERTICAL, VERTICAL.replace("width: 1.6", "width: 0.4")))
        with self.assertRaisesRegex(PowerError, "narrower than the rails"):
            build_grid(build_fabric(t, 1, 1))

    def test_the_two_nets_too_close(self):
        t = load_tile(changed(RING, RING.replace("spacing: 1.7", "spacing: 0.2")))
        self.assertEqual(shorts(build_grid(build_fabric(t, 1, 1))), [])  # no room, so no rings
        g = build_grid(build_fabric(t, 2, 2, margin_sites=16, margin_rows=3))
        self.assertEqual({layer for layer, _, _ in shorts(g)}, {"met4", "met5"})
        problems = grid_problems(t)
        self.assertEqual(len(problems), 2)
        self.assertRegex(problems[0], r"^VPWR and VGND are under 0.3 um apart on met4 in \d+ places of a 2 by 2 fabric "
                                      r"with rings, first at \([\d.]+, [\d.]+\) um$")
        # the shipped tiles are fine
        self.assertEqual(grid_problems(self.tile), [])
        self.assertEqual(grid_problems(load_tile(MIXED)), [])
        self.assertEqual(grid_problems(load_tile(NAND2B)), [])


class DefTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tile = load_tile(NAND2)

    def test_the_fabric(self):
        f = build_fabric(self.tile, 2, 2, margin_sites=16, margin_rows=3)
        pins = plan(f.die_w, f.die_h)
        g = build_grid(f)
        text = fabric_def(f, pins)
        lines = text.splitlines()
        order = [lines.index(s) for s in ("VIAS 4 ;", "END VIAS", "COMPONENTS 580 ;", "PINS 124 ;", "END PINS",
                                          "SPECIALNETS 2 ;", "END SPECIALNETS", "END DESIGN")]
        self.assertEqual(order, sorted(order))
        # the supply pins: one port each, with the net's metal on the top layer
        i = lines.index("- VPWR + NET VPWR + SPECIAL + DIRECTION INOUT + USE POWER")
        self.assertEqual(lines[i + 1], "  + PORT")
        port = [p for p in g.ports if p.net == "VPWR"][0]
        self.assertEqual((port.use, port.layer, len(port.rects)), ("POWER", "met5", 4))  # 2 straps, 2 sides of the ring
        shapes = []
        for line in lines[i + 2:]:
            m = re.fullmatch(r"    \+ LAYER met5 \( (-?\d+) (-?\d+) \) \( (-?\d+) (-?\d+) \)", line)
            if not m:
                break
            shapes.append(tuple(map(int, m.groups())))
        m = re.fullmatch(r"    \+ FIXED \( (\d+) (\d+) \) N ;", lines[i + 2 + len(shapes)])
        cx, cy = map(int, m.groups())
        self.assertEqual([(a + cx, b + cy, c + cx, d + cy) for a, b, c, d in shapes], list(port.rects))
        self.assertIn("- VGND + NET VGND + SPECIAL + DIRECTION INOUT + USE GROUND", lines)
        # the nets: every cell's supply pins, then the metal and the vias
        self.assertIn("- VPWR ( PIN VPWR ) ( * VPWR ) ( * VPB ) + USE POWER", lines)
        self.assertIn("- VGND ( PIN VGND ) ( * VGND ) ( * VNB ) + USE GROUND", lines)
        special = lines[lines.index("SPECIALNETS 2 ;"):]
        self.assertEqual(sum(1 for s in special if "+ ROUTED" in s), 2)
        wires = [s for s in special if re.search(r"\) \( \d+ \d+ \)$", s)]
        vias = [s for s in special if re.search(r"\) via\d_\d_\S+$", s)]
        self.assertEqual((len(wires), len(vias)), (len(g.wires), len(g.vias)))
        self.assertIn("    NEW met4 1600 + SHAPE RING ( 5060 5060 ) ( 5060 71100 )", special)
        self.assertIn("    NEW met4 0 + SHAPE STRIPE ( 8280 15640 ) via5_6_1600_1600_1_1_1600_1600", special)
        self.assertIn("    NEW met1 0 + SHAPE STRIPE ( 8280 8160 ) via2_3_1600_480_1_5_320_320", special)
        # without the grid the DEF is the cells and the signal pins alone
        bare = fabric_def(f, pins, power=False)
        self.assertNotIn("VPWR", bare)
        self.assertEqual([l for l in lines if l.startswith(("ROW", "- T", "DIEAREA"))],
                         [l for l in bare.splitlines() if l.startswith(("ROW", "- T", "DIEAREA"))])

    def test_a_placed_design(self):
        f = build_fabric(self.tile, 3, 3)
        pins = plan(f.die_w, f.die_h)
        n = load_netlist(random_design(40, flops=3))
        pl = constructive(f, pins, n)
        lines = placed_def(f, pins, n, pl).splitlines()
        bare = placed_def(f, pins, n, pl, power=False).splitlines()
        # the grid is the fabric's: the same lines as in the bare fabric's DEF, and the design's own are untouched
        fab = fabric_def(f, pins).splitlines()
        a, b = fab.index("SPECIALNETS 2 ;"), fab.index("END SPECIALNETS")
        i = lines.index("SPECIALNETS 2 ;")
        self.assertEqual(lines[i:i + b - a + 1], fab[a:b + 1])
        self.assertTrue(lines[i + b - a + 1].startswith("NETS "))
        rest = [l for l in lines if l not in set(fab[a:b + 1])]
        self.assertEqual([l for l in rest if l.startswith("- ") and "SPECIAL" not in l and not l.startswith("- via")],
                         [l for l in bare if l.startswith("- ")])

    def test_names_the_supplies_take(self):
        f = build_fabric(self.tile, 2, 2)
        pins = plan(f.die_w, f.die_h)
        doc = {"modules": {"sasic_top": module(
            ports=[("in_0", "input", [2]), ("out_0", "output", [4])],
            cells=[("a", P + "inv_2", {"A": [2], "Y": [3]}), ("b", P + "inv_2", {"A": [3], "Y": [4]})],
            wires=[("in_0", [2], False), ("VPWR", [3], False), ("out_0", [4], False)])}}
        n = load_netlist(save(doc))
        self.assertIn("VPWR", n.nets)
        pl = constructive(f, pins, n)
        with self.assertRaisesRegex(PlacementError, "sasic_top has a net named VPWR, which is a supply net of the power grid"):
            placed_def(f, pins, n, pl)
        self.assertIn("- VPWR ", placed_def(f, pins, n, pl, power=False))


class CliTest(unittest.TestCase):
    def test_rings(self):
        with tempfile.TemporaryDirectory() as d:
            out_def = os.path.join(d, "f.def")
            rc, out, err = sasic("fabric", "fabric/nand2_11x66.yaml", "--cols", "2", "--rows", "2", "--rings", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            # 16 sites and 3 rows of margin in place of 10 and 2
            self.assertEqual(out, "nand2_11x66_2x2: 2 x 2 tiles, die 75.440 x 76.160 um, 580 cells "
                                  "(8 clock, 136 infra, 436 logic), 22 rows, 122 pins, "
                                  f"power grid on met1, met4 and met5 with rings -> {out_def}\n")
            f = build_fabric(load_tile(NAND2), 2, 2, margin_sites=16, margin_rows=3)
            with open(out_def) as fh:
                self.assertEqual(fh.read(), fabric_def(f, plan(f.die_w, f.die_h)))
            # a wider margin is kept
            rc, out, err = sasic("fabric", "fabric/nand2_11x66.yaml", "--cols", "2", "--rows", "2", "--rings",
                                 "--margin-sites", "30", "-o", out_def)
            self.assertIn("die 88.320 x 76.160 um", out)
            self.assertIn("with rings", out)
            rc, out, err = sasic("fabric", "fabric/nand2_11x66.yaml", "--cols", "2", "--rows", "2", "--no-power", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertTrue(out.endswith(f"22 rows, 122 pins -> {out_def}\n"))
            with open(out_def) as fh:
                self.assertNotIn("SPECIALNETS", fh.read())
            rc, out, err = sasic("fabric", write(SMALL), "--rings", "-o", out_def)
            self.assertEqual((rc, out), (1, ""))
            self.assertRegex(err, r"^sasic: .*small.yaml: --rings, but the description has no power grid with a ring\n$")

    def test_place_with_rings_then_def(self):
        with tempfile.TemporaryDirectory() as d:
            design, placement, out_def = random_design(30, flops=2), os.path.join(d, "p.json"), os.path.join(d, "p.def")
            tile = "fabric/nand2_11x66.yaml"
            rc, out, err = sasic("place", tile, design, "--cols", "2", "--rows", "2", "--rings", "--effort", "0", "-o", placement)
            self.assertEqual((rc, err), (0, ""))
            # the placement records the margin, so the DEF has the rings without being told
            rc, out, err = sasic("def", tile, design, placement, "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertTrue(out.endswith(f"nets, power grid on met1, met4 and met5 with rings -> {out_def}\n"))
            with open(out_def) as fh:
                text = fh.read()
            self.assertIn("DIEAREA ( 0 0 ) ( 75440 76160 ) ;", text)
            self.assertIn("+ SHAPE RING", text)
            rc, out, err = sasic("def", tile, design, placement, "--no-power", "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertTrue(out.endswith(f"nets -> {out_def}\n"))
            with open(out_def) as fh:
                self.assertNotIn("SPECIALNETS", fh.read())

    def test_check_names_a_bad_grid(self):
        bad = changed(RING, RING.replace("spacing: 1.7", "spacing: 0.2"))
        rc, out, err = sasic("check", bad)
        self.assertEqual((rc, out), (1, ""))
        self.assertEqual(len(err.splitlines()), 2)
        self.assertTrue(err.startswith(f"{bad}: power grid: VPWR and VGND are under 0.3 um apart on met4 in "))


if __name__ == "__main__":
    unittest.main()
