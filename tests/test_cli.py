import os
import re
import subprocess
import sys
import tempfile
import unittest

from sasic.defout import fabric_def
from sasic.fabric import build_fabric
from sasic.pins import plan
from sasic.tile import load_tile

from test_tile import NAND2, SMALL, write

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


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
        self.assertIn("PINS 122 ;", lines)
        i = lines.index("- clk + NET clk + DIRECTION INPUT + USE CLOCK")
        self.assertRegex(lines[i + 1], r"^  \+ LAYER met2 \( -140 0 \) \( 140 600 \) \+ FIXED \( \d+ 0 \) N ;$")
        self.assertEqual(len(re.findall(r"^- \S+ \+ NET ", text, re.M)), 122)
        self.assertEqual(lines[-2:], ["END PINS", "END DESIGN"])


class CliTest(unittest.TestCase):
    def test_check(self):
        rc, out, err = sasic("check", "fabric/nand2_11x66.yaml")
        self.assertEqual((rc, err), (0, ""))
        self.assertRegex(out, r"^nand2_11x66: 66 sites x 11 rows, 145 cells \(.*66 sky130_fd_sc_hd__nand2_2.*\)\n$")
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
                                  f"(200 clock, 3400 infra, 10900 logic), 110 rows, 122 pins -> {out_def}\n")
            f = build_fabric(load_tile(NAND2), 10, 10)
            with open(out_def) as fh:
                self.assertEqual(fh.read(), fabric_def(f, plan(f.die_w, f.die_h)))
            # the size the description gives, a name and a margin of one's own
            rc, out, err = sasic("fabric", write(SMALL), "--name", "tiny", "--margin-sites", "40", "--margin-rows", "20",
                                 "-o", out_def)
            self.assertEqual((rc, err), (0, ""))
            self.assertTrue(out.startswith("tiny: 3 x 2 tiles, die 52.000 x 88.000 um, 42 cells "))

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
