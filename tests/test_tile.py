import os
import tempfile
import unittest

from sasic.tile import TileError, load_tile

HERE = os.path.dirname(os.path.abspath(__file__))
NAND2 = os.path.join(HERE, "..", "fabric", "nand2_11x66.yaml")
MIXED = os.path.join(HERE, "..", "fabric", "fabric_11x66.yaml")
NAND2B = os.path.join(HERE, "..", "fabric", "nand2b_11x66.yaml")
NAND2S = os.path.join(HERE, "..", "fabric", "nand2s_11x66.yaml")
P = "sky130_fd_sc_hd__"

# a tile of two rows of eight sites: a tap, a three-site gate, a repeated two-site gate
SMALL = """
fabric_info:
  technology: "t"
  site_dimensions_um: { width: 0.5, height: 2.0 }
  units: 1000
fabric_layout: { tiles_x: 3, tiles_y: 2 }
cell_definitions:
  tap: { width_sites: 1, role: infra }
  g3:  { width_sites: 3 }
  g2:  { width_sites: 2 }
  ck:  { width_sites: 4, role: clock }
tile_definition:
  dimensions_sites: { width: 8, height: 2 }
  cells:
    - { template_name: "A_T", cell_type: "tap", origin_sites: { x: 0, y: 0 } }
    - { template_name: "A_G", cell_type: "g3",  origin_sites: { x: 1, y: 0 } }
    - { template_name: "A_P", cell_type: "g2",  origin_sites: { x: 4, y: 0 }, repeat: 2, spacing: 2 }
    - { template_name: "B_T", cell_type: "tap", origin_sites: { x: 0, y: 1 } }
    - { template_name: "B_C", cell_type: "ck",  origin_sites: { x: 1, y: 1 } }
    - { template_name: "B_G", cell_type: "g3",  origin_sites: { x: 5, y: 1 } }
"""


def write(text):
    d = tempfile.mkdtemp()
    path = os.path.join(d, "small.yaml")
    with open(path, "w") as f:
        f.write(text)
    return path


class TileTest(unittest.TestCase):
    def test_the_nand2_tile(self):
        t = load_tile(NAND2)
        self.assertEqual((t.name, t.width, t.height, t.site_w, t.site_h, t.dbu), ("nand2_11x66", 66, 11, 460, 2720, 1000))
        self.assertEqual((t.cols, t.rows, t.site_name), (32, 32, "unithd"))
        self.assertEqual(t.problems(), [])
        # the per-tile counts the README gives
        c = t.count()
        self.assertEqual([c[P + n] for n in ("nand2_2", "inv_2", "buf_2", "dfbbp_1", "conb_1")], [66, 19, 5, 8, 11])
        self.assertEqual([c[P + n] for n in ("clkbuf_4", "and2_1", "tapvpwrvgnd_1")], [2, 1, 22])
        self.assertEqual(len(t.slots), 145)
        self.assertEqual({t.celltypes[P + n].role for n in ("nand2_2", "inv_2", "buf_2", "dfbbp_1", "conb_1")}, {"logic"})
        self.assertEqual(t.celltypes[P + "clkbuf_4"].role, "clock")
        self.assertEqual({t.celltypes[P + n].role for n in ("and2_1", "tapvpwrvgnd_1", "decap_3", "decap_4")}, {"infra"})

    def test_the_mixed_gate_tile(self):
        t = load_tile(MIXED)
        self.assertEqual((t.width, t.height), (66, 11))
        self.assertEqual(t.problems(), [])
        c = t.count()
        self.assertEqual([c[P + n] for n in ("nand2_2", "nor2_2", "nand3_2", "inv_2", "buf_2", "dfbbp_1")],
                         [51, 21, 10, 13, 9, 4])

    def test_the_rebalanced_nand2_tile(self):
        t = load_tile(NAND2B)
        self.assertEqual((t.name, t.width, t.height, t.cols, t.rows), ("nand2b_11x66", 66, 11, 32, 32))
        self.assertEqual(t.problems(), [])
        c = t.count()
        self.assertEqual([c[P + n] for n in ("nand2_2", "inv_2", "buf_2", "dfrtp_1", "conb_1")], [67, 25, 7, 9, 11])
        self.assertEqual([c[P + n] for n in ("clkbuf_4", "and2_1", "tapvpwrvgnd_1", "decap_4")], [2, 1, 22, 9])
        self.assertEqual(len(t.slots), 153)
        ct = t.celltypes
        self.assertNotIn(P + "dfbbp_1", ct)
        # the flip-flop has a reset and no set, and one left unused is held in reset
        self.assertEqual(ct[P + "dfrtp_1"].inputs, {"CLK": "lo", "D": "lo", "RESET_B": "lo"})
        self.assertEqual((ct[P + "dfrtp_1"].outputs, ct[P + "dfrtp_1"].max_fanout, ct[P + "dfrtp_1"].width), (("Q",), 8, 20))

        self.assertEqual(ct[P + "nand2_2"].stands_in, {P + "inv_2": {"A": "A", "B": "hi", "Y": "Y"}})
        self.assertEqual(t.buffer, ct[P + "buf_2"])
        # the same power grid and clock cells as the other tiles, and every row has an inverter or a flip-flop
        self.assertEqual(t.power, load_tile(NAND2).power)
        self.assertEqual({ct[s.type].role for s in t.slots if s.type == P + "clkbuf_4"}, {"clock"})
        for y in range(11):
            self.assertTrue({P + "nand2_2"} < {s.type for s in t.slots if s.y == y}, y)

    def test_the_sparse_nand2_tile(self):
        t, full = load_tile(NAND2S), load_tile(NAND2)
        self.assertEqual((t.name, t.width, t.height, t.cols, t.rows), ("nand2s_11x66", 66, 11, 32, 32))
        self.assertEqual(t.problems(), [])
        c = t.count()
        self.assertEqual([c[P + n] for n in ("nand2_2", "inv_2", "buf_2", "dfbbp_1", "conb_1")], [44, 19, 5, 4, 11])
        self.assertEqual([c[P + n] for n in ("clkbuf_4", "and2_1", "tapvpwrvgnd_1")], [2, 1, 22])
        self.assertEqual([c[P + n] for n in ("decap_3", "decap_4", "decap_12", "fill_2")], [27, 6, 8, 26])
        self.assertEqual(len(t.slots), 175)
        self.assertEqual({t.celltypes[P + n].role for n in ("decap_12", "fill_2")}, {"infra"})
        # a netlist for nand2_11x66 goes on it: every cell type of that tile is here, defined the same
        for name, cell in full.celltypes.items():
            self.assertEqual(t.celltypes[name], cell, name)
        # what is not a NAND gate is where nand2_11x66 has it, under the same name, or is gone
        there = {(s.name, s.type, s.x, s.y) for s in full.slots}
        kept = [s for s in t.slots if t.celltypes[s.type].role != "infra" and s.type != P + "nand2_2"]
        self.assertEqual(len(kept), 41)
        self.assertEqual([s.name for s in kept if (s.name, s.type, s.x, s.y) not in there], [])
        gone = {s.name for s in full.slots if s.type == P + "dfbbp_1"} - {s.name for s in t.slots}
        self.assertEqual(gone, {"R1_DFL", "R3_DFR", "R7_DFL", "R10_DFR"})
        # the 33 NAND gates that moved have decap or fill on both sides
        moved = [s for s in t.slots if s.type == P + "nand2_2" and (s.name, s.type, s.x, s.y) not in there]
        self.assertEqual(len(moved), 33)
        infra_at = {(s.y, x) for s in t.slots if t.celltypes[s.type].role == "infra"
                    for x in range(s.x, s.x + t.celltypes[s.type].width)}
        for s in moved:
            self.assertIn((s.y, s.x - 1), infra_at, s.name)
            self.assertIn((s.y, s.x + 5), infra_at, s.name)
        self.assertEqual(t.power, full.power)

    def test_pins_tie_levels_and_the_buffer(self):
        for path in (NAND2, MIXED):
            t = load_tile(path)
            ct = t.celltypes
            self.assertEqual(t.buffer, ct[P + "buf_2"])
            self.assertEqual((ct[P + "buf_2"].inputs, ct[P + "buf_2"].outputs), ({"A": "hi"}, ("X",)))
            self.assertEqual((ct[P + "nand2_2"].inputs, ct[P + "nand2_2"].outputs), ({"A": "lo", "B": "lo"}, ("Y",)))
            self.assertEqual(ct[P + "dfbbp_1"].inputs, {"CLK": "lo", "D": "lo", "SET_B": "hi", "RESET_B": "lo"})
            self.assertEqual((ct[P + "dfbbp_1"].outputs, ct[P + "dfbbp_1"].max_fanout), (("Q", "Q_N"), 8))
            self.assertEqual((ct[P + "conb_1"].inputs, ct[P + "conb_1"].outputs), ({}, ("HI", "LO")))
            self.assertEqual((ct[P + "conb_1"].constant("hi"), ct[P + "conb_1"].constant("lo")), ("HI", "LO"))
            self.assertEqual((ct[P + "inv_2"].constant("hi"), ct[P + "inv_2"].max_fanout, ct[P + "inv_2"].buffer), (None, None, False))
            self.assertEqual(ct[P + "clkbuf_4"].inputs, {"A": "hi"})
            self.assertEqual(ct[P + "tapvpwrvgnd_1"].pins, {})
            # every cell with a signal pin says so: logic, clock and the scan gate
            self.assertEqual({n for n, c in ct.items() if not c.pins}, {P + n for n in ("tapvpwrvgnd_1", "decap_3", "decap_4")})
        self.assertEqual(load_tile(MIXED).celltypes[P + "nor2_2"].inputs, {"A": "hi", "B": "hi"})
        self.assertEqual(load_tile(MIXED).celltypes[P + "nand3_2"].inputs, {"A": "lo", "B": "lo", "C": "lo"})
        self.assertIsNone(load_tile(write(SMALL)).buffer)

    def test_pin_and_repair_keys_are_checked(self):
        g2 = "g2:  { width_sites: 2 }"
        for entry, message in (
                ("pins: { A: in }", r"cell_definitions.g2.pins must map each pin to input, output, hi or lo, not"),
                ("pins: [A, Y]", r"cell_definitions.g2.pins must map each pin to input, output, hi or lo, not"),
                ("pins: { A: input, Y: output }, tie_off: { A: high }", r"cell_definitions.g2.tie_off must map inputs to hi or lo, not"),
                ("pins: { A: input, Y: output }, tie_off: { Y: hi }", r"cell_definitions.g2.tie_off names Y, which is not an input in pins$"),
                ("pins: { A: input, Y: output }, tie_off: { B: hi }", r"cell_definitions.g2.tie_off names B, which is not an input in pins$"),
                ("pins: { A: input, Y: output }, buffer: 1", r"cell_definitions.g2.buffer must be true or false, not 1$"),
                ("pins: { A: input, B: input, Y: output }, buffer: true", r"cell_definitions.g2.buffer needs a logic cell with one input and one output in pins$"),
                ("buffer: true", r"cell_definitions.g2.buffer needs a logic cell with one input and one output in pins$"),
                ("role: infra, pins: { A: input, Y: output }, buffer: true", r"cell_definitions.g2.buffer needs a logic cell"),
                ("max_fanout: 1", r"cell_definitions.g2.max_fanout must be a whole number of at least 2, not 1$"),
                ("max_fanout: many", r"cell_definitions.g2.max_fanout must be a whole number of at least 2, not 'many'$")):
            with self.assertRaisesRegex(TileError, "small.yaml: " + message, msg=entry):
                load_tile(write(SMALL.replace(g2, g2[:-1] + ", " + entry + " }")))
        both = SMALL.replace(g2, g2[:-1] + ", pins: { A: input, Y: output }, buffer: true }").replace(
            "g3:  { width_sites: 3 }", "g3:  { width_sites: 3, pins: { A: input, Y: output }, buffer: true }")
        with self.assertRaisesRegex(TileError, r"small.yaml: cell_definitions marks 2 cell types as buffer \(g2, g3\), one at most can be$"):
            load_tile(write(both))
        t = load_tile(write(SMALL.replace(g2, g2[:-1] + ", pins: { A: input, Y: output }, tie_off: { A: hi }, buffer: true, max_fanout: 4 }")))
        self.assertEqual((t.buffer.name, t.buffer.inputs, t.buffer.max_fanout), ("g2", {"A": "hi"}, 4))

    def test_every_row_has_a_tap_at_sites_0_and_33(self):
        for path in (NAND2, MIXED, NAND2B):
            t = load_tile(path)
            taps = {(s.x, s.y) for s in t.slots if s.type == P + "tapvpwrvgnd_1"}
            self.assertEqual(taps, {(x, y) for x in (0, 33) for y in range(t.height)})

    def test_repeated_cells_are_numbered_and_spaced(self):
        t = load_tile(write(SMALL))
        self.assertEqual([(s.name, s.x, s.y) for s in t.slots if s.type == "g2"], [("A_P_0", 4, 0), ("A_P_1", 6, 0)])
        # a cell that is not repeated keeps its name
        self.assertIn("A_G", [s.name for s in t.slots])
        self.assertEqual(t.problems(), [])
        self.assertEqual((t.cols, t.rows, t.site_w, t.site_h), (3, 2, 500, 2000))

    def test_spacing_defaults_to_the_cells_width(self):
        t = load_tile(write(SMALL.replace("repeat: 2, spacing: 2", "repeat: 2")))
        self.assertEqual([s.x for s in t.slots if s.type == "g2"], [4, 6])

    def test_geometry_problems_are_named(self):
        cases = [
            ('origin_sites: { x: 1, y: 0 } }', 'origin_sites: { x: 2, y: 0 } }',
             ["row 0: sites 1-1 are empty", "row 0: A_P_0 (sites 4-5) overlaps A_G (sites 2-4)"]),
            ('"B_G", cell_type: "g3",  origin_sites: { x: 5, y: 1 }', '"B_G", cell_type: "g3",  origin_sites: { x: 6, y: 1 }',
             ["B_G: sites 6-8 run past the tile's 8 sites", "row 1: sites 5-7 are empty"]),
            ('"B_G", cell_type: "g3",  origin_sites: { x: 5, y: 1 }', '"B_G", cell_type: "g3",  origin_sites: { x: 5, y: 2 }',
             ["B_G: row 2 is outside the tile's 2 rows", "row 1: sites 5-7 are empty"]),
        ]
        for old, new, want in cases:
            self.assertIn(old, SMALL)
            self.assertEqual(load_tile(write(SMALL.replace(old, new))).problems(), want)

    def test_a_malformed_description_names_the_file_and_the_key(self):
        cases = [
            ("  units: 1000\n", "", r"small\.yaml: fabric_info\.units is missing"),
            ("width: 0.5", "width: 0.50001", r"small\.yaml: site width \(0\.50001 um\) is not a whole number of database units"),
            ('cell_type: "g3",  origin_sites: { x: 1, y: 0 }', 'cell_type: "g9",  origin_sites: { x: 1, y: 0 }',
             r"small\.yaml: tile_definition\.cells\[1\] \(A_G\)\.cell_type g9 is not in cell_definitions"),
            ("role: clock", "role: fast", r"small\.yaml: cell_definitions\.ck\.role must be one of logic, clock, infra, not 'fast'"),
            ("repeat: 2", "repeat: 0", r"small\.yaml: tile_definition\.cells\[2\] \(A_P\)\.repeat must be a whole number of at least 1"),
            ('"B_T"', '"A_T"', r"small\.yaml: tile_definition\.cells\[3\] \(A_T\) gives the name A_T to a second cell"),
            ("g2:  { width_sites: 2 }", "g2:  { width_sites: two }", r"cell_definitions\.g2\.width_sites must be a whole number"),
        ]
        for old, new, message in cases:
            self.assertIn(old, SMALL)
            with self.assertRaisesRegex(TileError, message):
                load_tile(write(SMALL.replace(old, new)))

    def test_a_missing_file_and_bad_yaml(self):
        with self.assertRaisesRegex(TileError, r"nowhere\.yaml: No such file or directory"):
            load_tile("nowhere.yaml")
        with self.assertRaisesRegex(TileError, r"small\.yaml: not valid YAML"):
            load_tile(write("fabric_info: [unclosed"))
        with self.assertRaisesRegex(TileError, r"small\.yaml: fabric_info is missing"):
            load_tile(write("just a string"))


if __name__ == "__main__":
    unittest.main()
