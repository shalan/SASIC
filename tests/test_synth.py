import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from sasic.netlist import load_netlist
from sasic.tile import load_tile

from test_tile import NAND2, P

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
spec = importlib.util.spec_from_file_location("tile_mix", os.path.join(ROOT, "tools", "tile_mix.py"))
tile_mix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tile_mix)

BUF = P + "buf_2"

# mem[ra] > 5 is a 32 bit comparison of four bits: Yosys keeps the 32 bit wire for the one bit of it that a
# flip-flop drives, and the other bits are other names for nets that already have one
DESIGN = """\
module sasic_top(input clk, input [1:0] wa, input [3:0] d, input [1:0] ra, output reg y, output [1:0] q);
  reg [3:0] mem [0:3];
  always @(posedge clk) begin
    mem[wa] <= d;
    y <= mem[ra] > 5;
  end
  assign q = wa;
endmodule
"""


@unittest.skipUnless(shutil.which("yosys"), "needs yosys")
class SynthTest(unittest.TestCase):
    def test_no_buffer_that_drives_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "d.v"), "w") as f:
                f.write(DESIGN)
            run = subprocess.run(
                [sys.executable, os.path.join(ROOT, "tools", "synth.py"), "-d", "d.v", "-t", "sasic_top",
                 "-l", os.path.join(ROOT, "fabric", "nand2_11x66.lib"), "-m", os.path.join(ROOT, "tech", "techmap_2.v"),
                 "--fabric", NAND2, "-o", "d", "--flatten"],
                cwd=tmp, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout[-2000:] + run.stderr[-2000:])
            netlist = load_netlist(os.path.join(tmp, "d_mapped.json"))
        tile = load_tile(NAND2)
        cells = tile_mix.demand(tile, netlist)
        # every cell drives something
        self.assertEqual(cells, tile_mix.demand(tile, netlist, live=True))
        # q = wa still gets its two buffers: an output fed straight from an input
        self.assertEqual(cells[BUF], 2)


if __name__ == "__main__":
    unittest.main()
