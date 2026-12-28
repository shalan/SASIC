# SASIC — Structured ASIC on Sky130

A structured ASIC fabric and synthesis flow targeting the SkyWater SKY130 HD standard cell library. Each fabric tile provides a fixed arrangement of logic, sequential, and buffer cells that can be programmed via Yosys-based technology mapping — no custom place-and-route required.

## Fabrics

Five fabric tile definitions are included, all using the Sky130 HD standard cell library on a 32x32 tile grid (1,024 tiles).

### `nand2_11x66` — NAND2-Only (default)

Tile: **66 x 11 sites** (30.4 x 29.9 µm)

NAND2-only fabric with balanced cell distribution. Uses only NAND2+INV for combinational logic, with additional DFBBP rows for sequential-heavy designs.

![nand2_11x66 tile layout](docs/tile_nand2_11x66.png)

| Cell | Function | Per Tile | Total |
|------|----------|--------:|---------:|
| `nand2_2` | 2-input NAND | 66 | 67,584 |
| `inv_2` | Inverter | 19 | 19,456 |
| `buf_2` | Buffer | 5 | 5,120 |
| `dfbbp_1` | DFF (set/reset) | 8 | 8,192 |
| `conb_1` | Constant 0/1 | 11 | 11,264 |

Infrastructure (not available for synthesis): `clkbuf_4` (clock buffer), `and2_1` (scan chain), `tapvpwrvgnd_1`, `decap_3/4`.

### `nand2b_11x66` — NAND2, rebalanced

Tile: **66 x 11 sites** (30.4 x 29.9 µm)

The NAND2 tile with a smaller flip-flop: `dfrtp_1` (20 sites, a reset and no set) where `nand2_11x66` has
`dfbbp_1` (26 sites, set, reset and both outputs), and the freed sites given to one more flip-flop, one more
NAND gate, six more inverters and two more buffers. Of the
24,586 flip-flops in the 15 designs, 655 have an asynchronous reset, 88 a set and none both; synthesis makes
one that is set from one that is reset, between two inverters. A design with a flip-flop that has both does
not synthesize for this tile.

![nand2b_11x66 tile layout](docs/tile_nand2b_11x66.png)

| Cell | Function | Per Tile | Total |
|------|----------|--------:|---------:|
| `nand2_2` | 2-input NAND | 67 | 68,608 |
| `inv_2` | Inverter | 25 | 25,600 |
| `buf_2` | Buffer | 7 | 7,168 |
| `dfrtp_1` | DFF (reset) | 9 | 9,216 |
| `conb_1` | Constant 0/1 | 11 | 11,264 |

Infrastructure: as nand2_11x66, with `decap_4` only.

By their cells, the designs need 0.90 of the tiles they need of `nand2_11x66` (geometric mean over the 15;
0.72 for `arith` to 0.98 for `aes_128`): see [which tile](#which-tile) below.

### `nand2h_11x66` — NAND2, with a clock tree of its own

`nand2_11x66`, cell for cell, with a clock tree that is part of the fabric: an H-tree from the middle of the
fabric to every tile, made of the tile's two clock buffers and one of its NAND gates (two in the tiles where a
block of 8 × 8 tiles is gated). The tree goes all the way: each tile's leaf buffer is wired to the clock
inputs of all eight flip-flops of the tile, whether a design uses them or not. Every design has the same
tree. A design decides only where the clock runs: the gate of a tile, and of a block, lets the clock through
where the design has a flip-flop, and holds it still elsewhere, by a tie cell of its own tile. On 32 × 32
tiles the tree is 1,377 clock buffers and 1,040 gates, with 12 cells between the clock pin and any flip-flop.

A design is synthesized for `nand2_11x66` (the cells are the same) and has 65 NAND gates a tile instead of 66.
Every flip-flop is clocked by the clock pin: a design that clocks one from anything else, or uses the clock
as data, is refused, and so is `sasic clock --tree built`. With every one of the 8,192 flip-flops on the
clock, the clock arrives after 2.53 to 2.57 ns with 41 ps of skew (typical corner, extracted wires), and the
tree takes 10.5 mW at 50 MHz; a design in a corner of the fabric switches a fraction of it. In a tile the
clock runs in, all eight flip-flops are clocked: the 6502 uses 143 and clocks 504. The tree costs a small
design latency, hold margin at its inputs and power against a tree built for it: the flow guide, section 4.8,
has the tree, the measurements and the comparison.

The tree's wires are the fabric's too. They are routed once, on the fabric with no design on it, and kept
in a file; every design on that fabric then has the same metal, and a routed design is checked against it:

```bash
sasic fabric fabric/nand2h_11x66.yaml --cols 10 --rows 10 --rings --tree --verilog output/tree.v -o output/tree.def
# route output/tree.def, then keep the tree's wires
sasic tree fabric/nand2h_11x66.yaml --cols 10 --rows 10 --rings output/tree.routed.def -o output/tree.wires.def
# a design's DEF with them (sasic def ... --tree-wires output/tree.wires.def), and the check after its route
sasic tree fabric/nand2h_11x66.yaml --cols 10 --rows 10 --rings output/arith.routed.def --same-as output/tree.wires.def
```

On 32 × 32 tiles that is 2,418 nets, 122 mm of wire and 28,445 vias, routed with no violation, and all of
the clock's wires but the ties that hold the gates. With the leaves the fabric's, the clock skew of a small
design is the trunk's alone: 3 ps for arith on 10 × 10 tiles, where it was 41 ps with the leaves routed with
the design. In SiPath the flow
`examples/sipath/tree.yaml` routes the tree, and `tree_wires` in a design file gives a design its wires.

A design that needs a tree of its own, a second clock or a gated one goes on `nand2_11x66`: on this tile the
flip-flops are the tree's. (`sasic clock --tree built` is for a tile whose `clock_tree` has no `loads`.)

### `nand2s_11x66` — NAND2, sparse

Tile: **66 x 11 sites** (30.4 x 29.9 µm)

`nand2_11x66` with a third of its NAND gates and half of its flip-flops taken out, and decaps and fill in
their place. Every run of five NAND gates is three, with two or three free sites on each side of a gate, and
one flip-flop of each pair is gone; the inverters, buffers, tie cells and clock buffers are where they were.
A design is synthesized for `nand2_11x66`: the cells are the same.

| Cell | Function | Per Tile | Total |
|------|----------|--------:|---------:|
| `nand2_2` | 2-input NAND | 44 | 45,056 |
| `inv_2` | Inverter | 19 | 19,456 |
| `buf_2` | Buffer | 5 | 5,120 |
| `dfbbp_1` | DFF (set/reset) | 4 | 4,096 |
| `conb_1` | Constant 0/1 | 11 | 11,264 |

Infrastructure: as nand2_11x66, with `decap_12` and `fill_2`. Decaps, fill and taps take 280 of the tile's
726 sites, where `nand2_11x66` has 66.

It is for a design whose fabric is sized by its wires and not by its cells. The Z80 on 16 × 16 tiles of
`nand2_11x66` uses all but 27 of the inverters, 43 % of the NAND gates and 160 of the 2,048 flip-flops, and
every input of a spare cell is tied by a wire on metal 1: 28,877 of them, against 13,517 on this tile. With
the router's settings as they are (80 % of every layer), the same Z80 on the same 16 × 16 tiles ended its
detailed route with 143 violations on `nand2_11x66` after all 64 passes and with none on this tile after 58,
on 800 mm of wire for 831 mm and 118,000 vias for 140,000. That is one design and one placement seed; the
timing and the KLayout check were not run on this tile.

What it costs is cells. Counted by cells alone the 15 designs need 1.52 times the tiles they need of
`nand2_11x66` (geometric mean; 1.0 for `arith` to 2.0 for `frv32_soc`), and seven of them run out of
flip-flops first. The flow guide, section 1.5, has the measurements.

### `fabric_11x66` — Mixed-Gate

Tile: **66 x 11 sites** (30.4 x 29.9 µm)

Mixed-gate variant with NAND2, NOR2, and NAND3 for denser logic packing at the cost of less uniform routing.

![fabric_11x66 tile layout](docs/tile_11x66.png)

| Cell | Function | Per Tile | Total |
|------|----------|--------:|---------:|
| `nand2_2` | 2-input NAND | 51 | 52,224 |
| `nor2_2` | 2-input NOR | 21 | 21,504 |
| `nand3_2` | 3-input NAND | 10 | 10,240 |
| `inv_2` | Inverter | 13 | 13,312 |
| `buf_2` | Buffer | 9 | 9,216 |
| `dfbbp_1` | DFF (set/reset) | 4 | 4,096 |
| `conb_1` | Constant 0/1 | 11 | 11,264 |

Infrastructure: same as nand2_11x66. The tie cells are at the right end of every row.

## Design Portfolio

15 designs, synthesized for both fabrics with Yosys 0.68 (`./tools/synthesize_all.sh`). Cells are the mapped
cells of the design; utilization is their area against the logic cells of a 32 x 32 fabric.

| Design | Description | `nand2_11x66` cells | Util% | | `fabric_11x66` cells | Util% | |
|--------|-------------|------:|------:|---|------:|------:|---|
| arith | Arithmetic test | 546 | 0.4% | OK | 408 | 0.3% | OK |
| tt_bit_serial_cpu | 8-bit bit-serial CPU | 1,684 | 1.5% | OK | 1,389 | 1.4% | OK |
| tt_spi_pwm | SPI PWM generator | 1,961 | 1.8% | OK | 1,513 | 1.6% | OK |
| vga_glyph_demo | VGA glyph renderer | 2,559 | 1.9% | OK | 2,001 | 1.7% | OK |
| uart_to_spi_bridge | UART-to-SPI bridge | 2,452 | 2.2% | OK | 1,750 | 1.9% | OK |
| 6502 | 6502 microprocessor | 3,239 | 2.7% | OK | 2,403 | 2.4% | OK |
| tt_warp | Demoscene VGA + music (SystemVerilog) | 9,475 | 7.3% | OK | 7,810 | 6.8% | OK |
| z80 | Z80 microprocessor | 12,359 | 8.6% | OK | 8,707 | 7.6% | OK |
| tt_tiny_nn | Neural network inference | 14,764 | 11.8% | OK | 12,037 | 10.9% | OK |
| tt_uart_rv32i | RV32I RISC-V + UART | 21,117 | 20.4% | OK | 15,138 | 17.9% | OK |
| tt_sha256 | SHA-256 processor | 34,355 | 29.2% | OK | 25,141 | 25.7% | OK |
| tt_kianv_rv32ima | RV32IMA uLinux SoC | 36,939 | 34.1% | OK | 29,518 | 31.0% | OK |
| frv32_soc | FemtoRV32 SoC | 53,405 | 57.8% | OK | 46,190 | 55.0% | Over |
| soc | System-on-Chip | 77,942 | 76.3% | OK | 65,181 | 72.3% | Over |
| aes_128 | AES-128 encryption | 117,407 | 100.9% | Over | 110,980 | 104.1% | Over |

14 of the 15 fit a 32 x 32 `nand2_11x66` fabric. On `fabric_11x66` 12 fit: `frv32_soc` and `soc` need less
area there but more flip-flops than its four a tile give (5,812 and 6,375 against 4,096), and `soc` more NOR2
gates as well.

### Which tile

A design needs as many tiles as the cell type it runs out of first, and `tools/tile_mix.py` gives that number
for every synthesized design, counting the cells a tile lets stand in for others:

```bash
./tools/synthesize_all.sh nand2_11x66 && ./tools/synthesize_all.sh nand2b_11x66 && ./tools/synthesize_all.sh fabric_11x66
python3 tools/tile_mix.py fabric/nand2_11x66.yaml fabric/nand2b_11x66.yaml fabric/fabric_11x66.yaml
```

| Tiles needed, against `nand2_11x66` | `nand2_11x66` | `nand2b_11x66` | `fabric_11x66` |
|-------------------------------------|--------------:|---------------:|---------------:|
| geometric mean over the 15 designs  | 1.00 | 0.90 | 1.25 |
| 6502 | 35.8 | 32.5 | 35.8 |
| z80 | 142.9 | 133.7 | 160.3 |
| frv32_soc | 726.5 | 645.8 | 1,453.0 |

The mixed-gate tile needs less cell area and more tiles: its four flip-flops a tile run out first in 8 of the
15 designs. These are counts of cells, a lower bound: the Z80 has cells for 12 × 12 tiles of `nand2b_11x66`,
and its global route fails on 15 × 15, completes on 16 × 16 with some placement seeds and not with others,
and completes on 17 × 17; on `nand2_11x66` it completes on 16 × 16, where the detailed route ends with no
violations once the router is given less of metal 1. The 6502 routes on 6 × 6 tiles of
`nand2b_11x66` with no violations. The flow guide, section 1.5, has the method
and what it leaves out.

## Directory Structure

```
sasic/
  designs/
    src/              Verilog/SV source files (sasic_top wrapper)
    synth/            Synthesis output (mapped .json and .v netlists; not in git)
  sasic/                The `sasic` package and command: tile descriptions, fabrics, pins, power grid, placement,
                        clock tree, repair, hold padding, tie-off, DEF, pictures
  examples/sipath/      Design files that run the flow in SiPath (`sasic/sipath_plugin.py`): a design, and the
                        clock tree of nand2h_11x66 routed once; their constraints
  tests/                Unit tests (`python -m unittest discover -s tests`)
  fabric/
    fabric_11x66.yaml     Mixed-gate tile layout definition
    fabric_11x66.lib      Liberty timing library (7 cells)
    nand2_11x66.yaml      NAND2-only tile layout definition
    nand2_11x66.lib       Liberty timing library (5 cells)
    nand2b_11x66.yaml     NAND2 tile with the smaller flip-flop
    nand2b_11x66.lib      Liberty timing library (5 cells)
    nand2h_11x66.yaml     nand2_11x66 with a clock tree that is part of the fabric (synthesize for nand2_11x66)
    nand2s_11x66.yaml     nand2_11x66 with fewer NAND gates and flip-flops, spaced out (synthesize for nand2_11x66)
  tech/
    sky130_fd_sc_hd__tt_025C_1v80.lib   Full SKY130 HD Liberty (TT corner)
    sky130_fd_sc_hd.lef                  LEF physical data
    sky130_fd_sc_hd.tlef                 Tech LEF
    techmap_2.v                          Yosys technology mapping rules
  tools/                See tools/README.md for full documentation
    synth.py              Yosys synthesis wrapper
    synthesize_all.sh     Batch synthesis for all designs
    resource_report.py    Fabric utilization reporting
    tile_mix.py           Tiles each design needs of a tile; search for a better mix of cells
    draw-tile.py          Tile layout visualization
    draw-fp.py            Interactive floorplan viewer
  docs/                 Flow guide (STRUCTURED_ASIC_FLOW.md), design guides, pictures
```

## Quick Start

### Prerequisites

- [Yosys](https://github.com/YosysHQ/yosys) (>= 0.40)
- Python 3.10+; `pip install -e .` installs the `sasic` command and PyYAML
- matplotlib, only for `tools/draw-tile.py` (`pip install matplotlib`); `sasic draw` needs nothing
- OpenROAD and KLayout, to time, route and check a placed DEF (they are not needed to make one)

### Synthesize a single design

```bash
python3 tools/synth.py \
  -d designs/src/arith.v \
  -t sasic_top \
  -l fabric/nand2_11x66.lib \
  -m tech/techmap_2.v \
  --fabric fabric/nand2_11x66.yaml \
  -o designs/synth/arith_nand2_11x66 \
  --flatten -v
```

### Synthesize all designs

```bash
# NAND2-only fabric (default)
./tools/synthesize_all.sh

# Mixed-gate fabric
./tools/synthesize_all.sh fabric_11x66
./tools/synthesize_all.sh nand2b_11x66
```

### Build a fabric

```bash
# Is the tile description sound? (cells inside the tile, no overlaps, no empty sites)
sasic check fabric/nand2_11x66.yaml

# The fabric as a DEF: die, rows, every cell fixed in place, the 122 pins on routing tracks, and the power grid
sasic fabric fabric/nand2_11x66.yaml -o output/nand2_32x32.def             # 32 x 32 tiles, as the tile file says
sasic fabric fabric/nand2_11x66.yaml --cols 10 --rows 10 -o output/f10.def # any other size
sasic fabric fabric/nand2_11x66.yaml --cols 10 --rows 10 --rings -o output/f10.def  # with power rings around it

# Tile layout image
python3 tools/draw-tile.py fabric/fabric_11x66.yaml -o docs/tile_11x66.png
```

Rows alternate N and FS over the whole fabric. The tiles are 11 rows tall, so every other row of tiles is
flipped: otherwise the top row of one tile and the bottom row of the next would face the same way, with one
row's power rail on the other's ground rail.

The power grid is described in the tile file (`power`): a met1 rail along every row boundary, met4 and met5
straps at the same places in every tile, and a ground and a power ring around the cells. The rings need a wider
margin than the default one (7.36 µm left and right, 8.16 µm below and above, in place of 4.6 µm and 5.44 µm),
so they are drawn only when asked for with `--rings`, which makes the die that much larger; without them the
straps end at the edge of the cells. `--no-power` leaves the whole grid out.

### Place a design

```bash
# Put the synthesized design on a 10 x 10 fabric: which fabric cell each of its cells is on
# (add --rings for a fabric with power rings: the placement records the margin, and the DEF follows it)
sasic place fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json \
  --cols 10 --rows 10 -o output/arith.place.json

# The clock tree: which of the fabric's clock buffers to use, and what each drives
# (on fabric/nand2h_11x66.yaml the tree is the fabric's own, down to the flip-flops, and this works out
#  where the clock runs in it)
sasic clock fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
  -o output/arith.clock.json

# Nets with too many loads, repeated through the fabric's spare buffers
sasic repair fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
  -o output/arith.repair.json

# The fabric with the design on it, as a DEF: the design's names on the cells it uses, its nets, the power grid
sasic def fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
  --clock output/arith.clock.json --repair output/arith.repair.json --tie -o output/arith.def
```

The netlist can be the Yosys JSON `synth.py` writes or a structural Verilog file (`.v`): one flat module of
cells with named connections.

`sasic draw` makes a picture of the placement, an SVG that any browser opens: the design's cells on the
fabric's tiles, and with `--clock`, `--repair` and `--hold` the clock tree and the buffers each took. Pointing
at a cell shows its name. This is the 6502 on 10 × 10 tiles:

```bash
sasic draw fabric/nand2_11x66.yaml designs/synth/6502_nand2_11x66_mapped.json output/6502.place.json \
  --clock output/6502.clock.json --repair output/6502.repair.json -o output/6502.svg
```

![The 6502 placed on a 10 by 10 fabric, with its clock tree](docs/placement_6502.svg)

A first placement puts each cell near what it connects to; simulated annealing then shortens the wires
(`--effort` moves per cell, 1000 by default). The same inputs, `--seed` and `--effort` give the same placement
again. A design the fabric has too few cells for is refused, with what is short.

A design seldom wants the fabric's cell types in the proportion the tile has them: on `nand2_11x66` most run out
of inverters with NAND gates to spare. The tile file can say that one type stands in for another
(`stands_in`: a NAND gate with one input held high is an inverter), and `sasic place` then puts the cells the
fabric is short of on those, evenly, and says how many. The 6502 goes on 7 × 7 tiles this way, where its 933
inverters alone needed 8 × 8. A design that fits as it is gets no stand-ins.

The clock tree takes the clock from its pin to every flip-flop through the same number of the fabric's clock
buffers, none driving more than `--fanout` loads (16 by default). With `--clock`, the DEF has the clock net cut
at those buffers; without it, the clock is one net from the pin to every flip-flop.

`sasic repair` cuts every net with more than `--max-fanout` loads (16 by default, 8 on a flip-flop's output)
into a tree of the fabric's spare buffers. With `--pin-load N` an output pin counts as N loads, and a net over
its limit by that alone gets a spare buffer in front of the pin. `--tie` holds every input that nothing drives, most of them on
cells the design does not use, high or low from a tie cell of its own tile, and moves the loads of the design's
own constants onto tie cells of their tiles too.

When a timer reports endpoints that fail hold, `sasic hold` puts spare buffers in front of each, and
`sasic def --hold` writes them (see [tools/README.md](tools/README.md)).

`sasic def --verilog PLACED.v` also writes the DEF's netlist as structural Verilog: every cell of the fabric
as an instance, on the DEF's nets.

### Run the flow in SiPath

`sasic/sipath_plugin.py` makes the commands above, and the routing of the flow guide, steps of
[SiPath](https://github.com/shalan/sipath): placement with several seeds, clock tree, repair, the load into
OpenROAD, hold padding and routing, each attempt kept with its files and measurements. SiPath's own steps then
run on the routed fabric: parasitic extraction, KLayout's design-rule check, the layout against the netlist,
the antenna check and timing on the extracted parasitics.

```bash
pip install -e ".[sipath]"
python3 -m sipath run examples/sipath/arith.yaml runs/arith
```

See section 5.4 of [docs/STRUCTURED_ASIC_FLOW.md](docs/STRUCTURED_ASIC_FLOW.md).

### Wrapping Tiny Tapeout projects

See [docs/tt_wrapping_guide.md](docs/tt_wrapping_guide.md) for instructions on adapting TT-style designs (`tt_um_*`) to the `sasic_top` interface.

## Technology

- **PDK**: SkyWater SKY130 HD (`sky130_fd_sc_hd`)
- **Corner**: TT, 25°C, 1.80V
- **Target**: Caravel Openframe multi-project fabric

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) for details, and [NOTICE](NOTICE) for
the work of others it includes.
