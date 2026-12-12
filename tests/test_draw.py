import os
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET

from sasic.clock import build_clock, clock_spec, layout
from sasic.draw import WIDTH, placement_svg
from sasic.fabric import build_fabric
from sasic.hold import pad_hold
from sasic.netlist import Netlist, load_netlist
from sasic.pins import plan
from sasic.place import constructive
from sasic.repair import buffer_nets
from sasic.tile import load_tile

from test_netlist import P, random_design
from test_tile import NAND2

NS = "{http://www.w3.org/2000/svg}"


class DrawTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = build_fabric(load_tile(NAND2), 3, 2)
        cls.pins = plan(cls.f.die_w, cls.f.die_h)
        cls.n = load_netlist(random_design(100, flops=40))
        cls.pl = constructive(cls.f, cls.pins, cls.n)
        spec = clock_spec(cls.pins)
        cls.clock = (spec, build_clock(layout(cls.f, cls.pins), cls.n, cls.pl, spec))
        cls.repair, _ = buffer_nets(cls.f, cls.pins, cls.n, cls.pl)
        ff = next(i for i, t in cls.n.cells.items() if t == P + "dfbbp_1")
        cls.hold, _ = pad_hold(cls.f, cls.pins, cls.n, cls.pl, {f"{ff}/D": -0.15}, cls.repair)

    def groups(self, svg):
        root = ET.fromstring(svg)
        return root, {g.get("class"): list(g) for g in root.iter(NS + "g")}

    def test_the_design_alone(self):
        svg = placement_svg(self.f, self.pins, self.n, self.pl)
        root, g = self.groups(svg)
        self.assertEqual(sorted(g), ["d", "p", "pu"])
        self.assertEqual(len(g["d"]), len(self.n.cells))
        self.assertEqual(len(g["p"]) + len(g["pu"]), len(self.pins))
        self.assertEqual(len(g["pu"]), len(self.n.ports))
        # six tiles and the legend's sample of one
        self.assertEqual(len(root.findall(f"{NS}rect[@class='tile']")), 6 + 1)
        # every cell says what it is when pointed at
        inst, slot = next(iter(self.pl.items()))
        self.assertEqual(g["d"][0].find(NS + "title").text, f"{inst}\n{self.f.cells[slot].type[len(P):]} on {slot}")
        # everything is inside the picture, the fabric's lower left cell at the lower left
        self.assertEqual(float(root.get("width")), WIDTH)
        for r in root.iter(NS + "rect"):
            self.assertTrue(0 <= float(r.get("x")) <= WIDTH - float(r.get("width")))
            self.assertTrue(0 <= float(r.get("y")) <= float(root.get("height")) - float(r.get("height")))
        # a cell is where the fabric has it, with the fabric's y running upwards
        c, scale = self.f.cells[slot], (WIDTH - 40) / self.f.die_w
        self.assertAlmostEqual(float(g["d"][0].get("x")), 20 + c.llx * scale, places=2)
        self.assertAlmostEqual(float(g["d"][0].get("y")), 58 + (self.f.die_h - c.lly - self.f.tile.site_h) * scale, places=2)
        self.assertAlmostEqual(float(g["d"][0].get("width")), c.width * scale, places=2)
        # the legend counts what is drawn
        text = " ".join(t.text for t in root.iter(NS + "text"))
        self.assertIn(f"the design's cells ({len(self.n.cells)})", text)
        self.assertIn(f"({len(self.f.cells) - len(self.n.cells):,} in all)", text)
        self.assertNotIn("clock", text)
        # the same picture every time
        self.assertEqual(svg, placement_svg(self.f, self.pins, self.n, self.pl))

    def test_clock_tree_and_buffers(self):
        svg = placement_svg(self.f, self.pins, self.n, self.pl, self.clock, self.repair, self.hold)
        root, g = self.groups(svg)
        tree = self.clock[1]
        bufs = [r for _, k, r in tree.nodes if k == "buf"]
        self.assertEqual(len(g["ct"]), len(tree.edges))
        self.assertEqual([r.find(NS + "title").text for r in g["c"]], [f"{b}\nclock buffer" for b in bufs])
        added = self.repair.buffers(self.n) + self.hold.buffers()
        self.assertEqual(len(g["b"]), len(added))
        titles = [r.find(NS + "title").text for r in g["b"]]
        self.assertIn(f"{self.repair.buffers(self.n)[0]}\nrepeats rst_n", titles)
        self.assertTrue(any("\nhold padding of " in t for t in titles))
        # a line of the tree starts at the clock pin
        pin = next(p for p in self.pins if p.name == self.clock[0].root)
        scale = (WIDTH - 40) / self.f.die_w
        self.assertTrue(any(abs(float(l.get("x1")) - (20 + pin.x * scale)) < 0.01 for l in g["ct"]))
        text = " ".join(t.text for t in root.iter(NS + "text"))
        self.assertIn(f"clock buffers ({len(bufs)}) and the clock tree", text)
        self.assertIn(f"buffers of the repair and the hold padding ({len(added)})", text)
        free = len(self.f.cells) - len(self.n.cells) - len(bufs) - len(added)
        self.assertIn(f"({free:,} in all)", text)

    def test_names_are_escaped(self):
        n = Netlist("a<b&c", "x.json", {'u"<1>&': P + "inv_2"}, {}, {})
        pl = constructive(self.f, self.pins, n)
        svg = placement_svg(self.f, self.pins, n, pl)
        root, g = self.groups(svg)
        self.assertEqual(g["d"][0].find(NS + "title").text.split("\n")[0], 'u"<1>&')
        self.assertEqual(root.find(NS + "title").text, f"a<b&c placed on {self.f.name}")

    def test_dark_colours_are_in_the_file(self):
        svg = placement_svg(self.f, self.pins, self.n, self.pl)
        self.assertEqual(len(re.findall(r"prefers-color-scheme: dark", svg)), 1)


if __name__ == "__main__":
    unittest.main()
