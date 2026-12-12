import unittest

from sasic.pins import SKY130_HD_HORIZONTAL, SKY130_HD_VERTICAL, Track, plan
from sasic.tech import AREA

# the die of a 10 x 10 fabric of the 66 x 11 tile with the default margin
W, H = 312800, 310080


class PinsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pins = {p.name: p for p in plan(W, H)}

    def test_the_interface(self):
        pins = self.pins
        self.assertEqual(len(pins), 122)
        self.assertEqual(set(pins), {"clk", "rst_n"} | {f"{b}_{k}" for b in ("in", "out", "oeb") for k in range(40)})
        self.assertEqual({p.direction for n, p in pins.items() if n.startswith(("out_", "oeb_"))}, {"OUTPUT"})
        self.assertEqual({p.direction for n, p in pins.items() if not n.startswith(("out_", "oeb_"))}, {"INPUT"})
        self.assertEqual([n for n, p in pins.items() if p.use == "CLOCK"], ["clk"])

    def test_clock_and_reset_in_the_middle_of_bottom_and_top(self):
        clk, rst = self.pins["clk"], self.pins["rst_n"]
        self.assertEqual((clk.edge, clk.x, clk.y, clk.layer), ("south", 156630, 0, "met2"))
        self.assertEqual((rst.edge, rst.x, rst.y, rst.layer), ("north", 156630, H, "met2"))

    def test_groups_go_clockwise_from_the_bottom_of_the_left_edge(self):
        at = lambda n: (self.pins[n].edge, self.pins[n].x, self.pins[n].y)
        # left edge, bottom to top; in, out and oeb two met3 tracks (1360) apart
        self.assertEqual([at(n) for n in ("in_0", "out_0", "oeb_0")],
                         [("west", 0, 26860), ("west", 0, 28220), ("west", 0, 29580)])
        self.assertEqual(at("in_1"), ("west", 0, 54740))
        self.assertLess(at("out_0")[2], at("out_9")[2])
        # top edge, left to right; two met2 tracks (920) apart
        self.assertEqual([at(n) for n in ("in_10", "out_10", "oeb_10")],
                         [("north", 25070, H), ("north", 25990, H), ("north", 26910, H)])
        self.assertEqual([at(n)[1] for n in ("in_11", "in_12")], [51290, 77510])
        # right edge, top to bottom
        self.assertEqual([at(n) for n in ("in_20", "oeb_20")], [("east", W, 280500), ("east", W, 283220)])
        self.assertGreater(at("out_20")[2], at("out_29")[2])
        # bottom edge, right to left
        self.assertEqual([at(n) for n in ("in_30", "oeb_30")], [("south", 285890, 0), ("south", 287730, 0)])
        self.assertGreater(at("out_30")[1], at("out_39")[1])

    def test_top_and_bottom_leave_the_middle_to_clock_and_reset(self):
        mid = self.pins["clk"].x
        for edge in ("north", "south"):
            xs = sorted(p.x for p in self.pins.values() if p.edge == edge and p.name not in ("clk", "rst_n"))
            self.assertEqual(sum(x < mid for x in xs), 15)
            self.assertEqual(sum(x > mid for x in xs), 15)
            # the nearest group is most of a twelfth of the edge away
            self.assertGreater(min(abs(x - mid) for x in xs), W // 12 - 2 * 920)

    def test_every_pin_is_on_a_track_and_has_one_to_itself(self):
        for p in self.pins.values():
            t, v = (SKY130_HD_VERTICAL, p.x) if p.edge in ("north", "south") else (SKY130_HD_HORIZONTAL, p.y)
            self.assertEqual((v - t.offset) % t.pitch, 0, p.name)
            self.assertEqual(p.layer, t.layer)
        self.assertEqual(len({(p.edge, p.x, p.y) for p in self.pins.values()}), 122)

    def test_shapes_reach_into_the_die(self):
        shape = lambda n: self.pins[n].rect
        self.assertEqual(shape("clk"), (-140, 0, 140, 600))
        self.assertEqual(shape("rst_n"), (-140, -600, 140, 0))
        self.assertEqual(shape("in_0"), (0, -150, 800, 150))
        self.assertEqual(shape("in_20"), (-800, -150, 0, 150))
        for p in self.pins.values():
            x0, y0, x1, y1 = p.rect
            self.assertTrue(0 <= p.x + x0 and p.x + x1 <= W and 0 <= p.y + y0 and p.y + y1 <= H, p.name)

    def test_shapes_have_their_layers_least_area(self):
        # a pin nothing is routed to is all the metal its net has
        for p in self.pins.values():
            x0, y0, x1, y1 = p.rect
            self.assertGreaterEqual((x1 - x0) * (y1 - y0), AREA[p.layer], p.name)
        # met3 asks for 0.24 um2, which a pin 0.3 um wide has when it is 0.8 um deep
        self.assertEqual(SKY130_HD_HORIZONTAL.width * SKY130_HD_HORIZONTAL.depth, AREA["met3"])
        short = Track("met3", pitch=680, offset=340, width=300, depth=600)
        with self.assertRaisesRegex(ValueError, "a pin of 300 by 600 on met3 is under the layer's least area: "
                                                "at that width it has to be 800 deep"):
            plan(W, H, horizontal=short)
        with self.assertRaisesRegex(ValueError, "a pin of 140 by 400 on met2 is under the layer's least area: "
                                                "at that width it has to be 483 deep"):
            plan(W, H, vertical=Track("met2", pitch=460, offset=230, width=140, depth=400))

    def test_other_die_sizes(self):
        # a 1 x 1 fabric still has room; pins stay on track and apart
        pins = plan(2 * 4600 + 66 * 460, 2 * 5440 + 11 * 2720)
        self.assertEqual(len({(p.edge, p.x, p.y) for p in pins}), 122)
        # the 20 x 20 fabric
        big = {p.name: (p.x, p.y) for p in plan(616400, 609280)}
        self.assertEqual((big["clk"], big["rst_n"]), ((308430, 0), (308430, 609280)))

    def test_a_die_too_small_for_the_plan(self):
        with self.assertRaisesRegex(ValueError, r"die \(20000 x 310080\) is too small for the pin plan: "
                                                r"\w+ and \w+ would share a track on the (north|south) edge"):
            plan(20000, H)
        with self.assertRaisesRegex(ValueError, r"too small for the pin plan: \w+ and \w+ would share a track on the "
                                                r"(west|east) edge"):
            plan(W, 20000)


if __name__ == "__main__":
    unittest.main()
