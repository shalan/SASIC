import os
import unittest

from sasic.fabric import build_fabric
from sasic.tile import TileError, load_tile

from test_tile import MIXED, NAND2, NAND2B, SMALL, write

P = "sky130_fd_sc_hd__"


class FabricTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = build_fabric(load_tile(NAND2), 10, 10)

    def test_size_and_counts(self):
        f = self.f
        self.assertEqual((f.name, f.cols, f.rows), ("nand2_11x66_10x10", 10, 10))
        # 10 sites and 2 rows of margin on each side of 660 sites by 110 rows
        self.assertEqual((f.origin_x, f.origin_y), (4600, 5440))
        self.assertEqual((f.die_w, f.die_h), (2 * 4600 + 660 * 460, 2 * 5440 + 110 * 2720))
        self.assertEqual((f.die_w, f.die_h), (312800, 310080))
        self.assertEqual(len(f.cells), 145 * 100)
        self.assertEqual(f.count(), {"logic": 109 * 100, "clock": 200, "infra": 34 * 100})

    def test_cell_positions(self):
        c = self.f.cells["T0Y0__R0_T0"]
        self.assertEqual((c.type, c.llx, c.lly, c.orient, c.role), (P + "tapvpwrvgnd_1", 4600, 5440, "N", "infra"))
        # the fourth of five NAND2 in row 2 of the first tile: site 5 + 3 * 5 = 20
        c = self.f.cells["T0Y0__R2_N2L_3"]
        self.assertEqual((c.type, c.llx, c.lly, c.width, c.orient), (P + "nand2_2", 4600 + 20 * 460, 5440 + 2 * 2720, 2300, "N"))
        # tile (3, 7), row 1, third inverter at site 37 + 2 * 3 = 43
        c = self.f.cells["T3Y7__R1_I2R_2"]
        self.assertEqual((c.tx, c.ty, c.slot), (3, 7, "R1_I2R_2"))
        self.assertEqual((c.llx, c.lly), (4600 + (3 * 66 + 43) * 460, 5440 + (7 * 11 + 1) * 2720))

    def test_rows_alternate_over_the_whole_fabric(self):
        f = self.f
        rows = f.site_rows()
        self.assertEqual(len(rows), 110)
        self.assertEqual([r.orient for r in rows], ["N", "FS"] * 55)
        self.assertEqual((rows[0].name, rows[0].x, rows[0].y, rows[0].sites), ("ROW_0", 4600, 5440, 660))
        self.assertEqual(rows[11].y, 5440 + 11 * 2720)
        # every cell faces the way its row does
        by_y = {r.y: r.orient for r in rows}
        self.assertTrue(all(c.orient == by_y[c.lly] for c in f.cells.values()))

    def test_an_odd_tile_is_flipped_in_every_other_row_of_tiles(self):
        # row 1 of the tile is FS in tile row 0 and N in tile row 1: the 11-row tile starts on row 11, an odd one
        f = self.f
        self.assertEqual([f.cells[f"T0Y{ty}__R1_T0"].orient for ty in range(4)], ["FS", "N", "FS", "N"])
        self.assertEqual([f.cells[f"T0Y{ty}__R0_T0"].orient for ty in range(4)], ["N", "FS", "N", "FS"])
        # the top row of a tile and the bottom row of the next never face the same way
        for ty in range(9):
            self.assertNotEqual(f.cells[f"T0Y{ty}__R10_T0"].orient, f.cells[f"T0Y{ty + 1}__R0_T0"].orient)

    def test_an_even_tile_looks_the_same_in_every_row_of_tiles(self):
        f = build_fabric(load_tile(write(SMALL)))
        self.assertEqual((f.cols, f.rows, len(f.cells)), (3, 2, 7 * 6))
        self.assertEqual([f.cells[f"T0Y{ty}__A_T"].orient for ty in range(2)], ["N", "N"])
        self.assertEqual([f.cells[f"T0Y{ty}__B_T"].orient for ty in range(2)], ["FS", "FS"])
        self.assertEqual((f.cells["T2Y1__A_P_1"].llx, f.cells["T2Y1__A_P_1"].lly), (10 * 500 + (2 * 8 + 6) * 500, 2 * 2000 + 2 * 2000))

    def test_cells_tile_the_fabric_without_gaps_or_overlaps(self):
        for path in (NAND2, MIXED, NAND2B):
            f = build_fabric(load_tile(path), 3, 2)
            by_row = {}
            for c in f.cells.values():
                by_row.setdefault(c.lly, []).append((c.llx, c.llx + c.width))
            self.assertEqual(len(by_row), 22)
            for spans in by_row.values():
                spans.sort()
                self.assertEqual(spans[0][0], f.origin_x)
                self.assertEqual(spans[-1][1], f.die_w - f.origin_x)
                self.assertTrue(all(a[1] == b[0] for a, b in zip(spans, spans[1:])))

    def test_default_size_margin_and_name(self):
        t = load_tile(NAND2)
        f = build_fabric(t, 2, 1, margin_sites=0, margin_rows=0, name="bare")
        self.assertEqual((f.name, f.origin_x, f.origin_y, f.die_w, f.die_h), ("bare", 0, 0, 2 * 66 * 460, 11 * 2720))
        f = build_fabric(t, 1)
        self.assertEqual((f.cols, f.rows), (1, 32))

    def test_bad_requests(self):
        t = load_tile(NAND2)
        with self.assertRaisesRegex(TileError, "at least 1 by 1 tiles, not 0 by 3"):
            build_fabric(t, 0, 3)
        with self.assertRaisesRegex(TileError, "margin cannot be negative"):
            build_fabric(t, 1, 1, margin_rows=-1)
        with self.assertRaisesRegex(TileError, r"small\.yaml: row 0: sites 1-1 are empty; row 0: A_P_0 .* overlaps A_G"):
            build_fabric(load_tile(write(SMALL.replace('origin_sites: { x: 1, y: 0 } }', 'origin_sites: { x: 2, y: 0 } }'))))
        no_layout = SMALL.replace("fabric_layout: { tiles_x: 3, tiles_y: 2 }\n", "")
        self.assertIn("small.yaml: no fabric size given", str(self.raised(lambda: build_fabric(load_tile(write(no_layout))))))

    def raised(self, fn):
        with self.assertRaises(TileError) as cm:
            fn()
        return cm.exception


if __name__ == "__main__":
    unittest.main()
