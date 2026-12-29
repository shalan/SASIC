# Structured ASIC Design Flow

Complete guide for designing with the SASIC (Structured ASIC) platform using SkyWater 130nm PDK.

> **Status.** The guide describes the repository as it is: the tiles in `fabric/`, `tools/synth.py`, and the
> `sasic` command for everything from the fabric to the placed DEF. Figures marked *measured* come from runs
> with Yosys 0.68, OpenROAD and KLayout on the SKY130 HD library; the sections say which.

---

## Table of Contents

1. [Overview](#overview)
2. [Phase 1: Fabric Definition](#phase-1-fabric-definition)
3. [Phase 2: Design Preparation](#phase-2-design-preparation)
4. [Phase 3: Synthesis & Technology Mapping](#phase-3-synthesis--technology-mapping)
5. [Phase 4: Placement](#phase-4-placement) (clock tree, fanout repair, tie-off, hold padding)
6. [Phase 5: Verification & Export](#phase-5-verification--export)
7. [Complete Flow Example](#complete-flow-example)
8. [Troubleshooting](#troubleshooting)

---

## Overview

### What is a Structured ASIC?

A Structured ASIC uses a **pre-defined fabric** of standard cells with fixed placement. Unlike traditional standard-cell ASICs where cells can be placed anywhere, structured ASICs use:

- **Fixed tile grid**: Pre-placed cells in a repeating pattern
- **Pre-routed power**: Power and ground networks already in place
- **Predictable timing**: Pre-characterized interconnect delays
- **Faster turnaround**: Skip placement optimization, focus on assignment

### SASIC Architecture

A fabric is one tile repeated in a grid. The tiles in `fabric/` are 66 sites wide and 11 rows tall
(30.36 × 29.92 µm) on the SKY130 HD site (0.46 × 2.72 µm), and a fabric is 32 × 32 of them unless another
size is asked for.

```
┌──────────────────────────────────────────────────────────────┐
│  Die: 980.72 × 968.32 µm  (32 × 32 tiles, default margin)    │
│  ┌────────────────────────────────────────────────────────┐  │
│  │  Cells: 971.52 × 957.44 µm, 1,024 tiles                │  │
│  │                                                        │  │
│  │  One nand2_11x66 tile, 145 cells:                      │  │
│  │    66 × NAND2        19 × inverter     5 × buffer      │  │
│  │     8 × flip-flop (DFBBP, set and reset)               │  │
│  │    11 × tie cell (CONB), one a row                     │  │
│  │     2 × clock buffer, kept for the clock tree          │  │
│  │    22 × well tap, 11 × decap, 1 × scan gate            │  │
│  │                                                        │  │
│  │  111,616 cells for logic, 2,048 clock buffers          │  │
│  └────────────────────────────────────────────────────────┘  │
│  122 pins: 40 groups of in / out / oeb, clk and rst_n        │
│  Power: met1 rails, met4 and met5 straps, optional rings     │
└──────────────────────────────────────────────────────────────┘
```

| | `nand2_11x66` | `fabric_11x66` |
|---|---|---|
| Logic gates a tile | 66 NAND2, 19 inverters | 51 NAND2, 21 NOR2, 10 NAND3, 13 inverters |
| Buffers a tile | 5 | 9 |
| Flip-flops a tile | 8 | 4 |
| Tie cells a tile | 11 | 11 |
| Clock buffers a tile | 2 | 2 |
| Cells in a 32 × 32 fabric | 148,480 (111,616 for logic) | 158,720 (121,856 for logic) |

A design never adds a cell to the fabric: synthesis maps it to the cell types the tile has, and placement
decides which cell of the fabric each of its cells is. The clock tree, the buffers that repeat wide nets, the
buffers that pad hold paths and the tie-offs all use cells the design left free.

### Design Flow Summary

```
┌──────────────────┐
│ 1. FABRIC        │  Describe one tile: its cells, row by row, and the power grid
│    DEFINITION    │  → fabric/<tile>.yaml, fabric/<tile>.lib
└────────┬─────────┘
         ▼
┌──────────────────┐
│ 2. FABRIC        │  sasic check, sasic fabric: rows, cells, pins, power grid
│    GENERATION    │  → fabric.def
└────────┬─────────┘
         ▼
┌──────────────────┐
│ 3. DESIGN        │  Verilog with the fixed 122-port interface
│    PREPARATION   │  → designs/src/your_design.v
└────────┬─────────┘
         ▼
┌──────────────────┐
│ 4. SYNTHESIS &   │  tools/synth.py: map the logic to the tile's cell types
│    TECH MAP      │  → your_design_mapped.json
└────────┬─────────┘
         ▼
┌──────────────────┐
│ 5. PLACEMENT     │  sasic place, clock, repair, (hold,) def --tie
│                  │  → your_design.def: the fabric with the design on it
└────────┬─────────┘
         ▼
┌──────────────────┐
│ 6. VERIFICATION  │  sasic draw; timing, routing and DRC in OpenROAD and KLayout
│    & EXPORT      │  → picture, routed DEF, GDS
└──────────────────┘
```

---

## Phase 1: Fabric Definition

### 1.1 Understanding the Fabric YAML

A fabric is described by one file, `fabric/nand2_11x66.yaml`, `fabric/nand2b_11x66.yaml` or
`fabric/fabric_11x66.yaml`, which gives one tile. `sasic` reads everything it knows about the fabric from it.

#### Technology and size

```yaml
fabric_info:
  technology: "sky130"
  site_dimensions_um: { width: 0.46, height: 2.72 }
  units: 1000            # database units a micron
  site_name: "unithd"
fabric_layout:
  tiles_x: 32            # the fabric's size when --cols and --rows are not given
  tiles_y: 32
```

#### Cell definitions

Every cell type the tile uses, with its width in sites and what `sasic` needs to know to use it:

```yaml
cell_definitions:
  sky130_fd_sc_hd__nand2_2:  { width_sites: 5, pins: { A: input, B: input, Y: output } }
  sky130_fd_sc_hd__clkbuf_4: { width_sites: 6, role: clock, pins: { A: input, X: output }, tie_off: { A: hi } }
  sky130_fd_sc_hd__dfbbp_1:  { width_sites: 26, max_fanout: 8, tie_off: { SET_B: hi },
                               pins: { CLK: input, D: input, SET_B: input, RESET_B: input, Q: output, Q_N: output } }
  sky130_fd_sc_hd__conb_1:   { width_sites: 3, pins: { HI: hi, LO: lo } }
  sky130_fd_sc_hd__buf_2:    { width_sites: 4, buffer: true, pins: { A: input, X: output }, tie_off: { A: hi } }
  sky130_fd_sc_hd__tapvpwrvgnd_1: { width_sites: 1, role: infra }
```

| Key | Meaning |
|-----|---------|
| `width_sites` | The cell's width in sites |
| `role` | `logic` (the default): a design is mapped onto it. `clock`: kept for the clock tree. `infra`: taps, decaps, the scan gate, never given to a design |
| `pins` | The signal pins: `input`, `output`, or `hi` / `lo` for the constant outputs of a tie cell |
| `tie_off` | The level an input is held at when nothing drives it, `lo` unless given (section 4.10) |
| `buffer` | `true` on the one cell type whose spare cells repeat wide nets and pad hold paths (sections 4.9, 4.11) |
| `max_fanout` | A lower fanout limit for a weak driver: 8 on the flip-flop |
| `stands_in` | A type this cell can take the place of when a design has more cells of that type than the fabric: each of this cell's pins with the pin of that type it is, or the level it is held at (section 4.3) |

#### The power grid

```yaml
power:
  nets:       { power: VPWR, ground: VGND }
  pins:       { power: [VPWR, VPB], ground: [VGND, VNB] }
  rails:      { layer: met1, width: 0.48 }
  vertical:   { layer: met4, width: 1.6, power: [16.10], ground: [0.92] }
  horizontal: { layer: met5, width: 1.6, power: [22.44], ground: [7.48] }
  ring:       { width: 1.6, spacing: 1.7, core_offset: 1.5, die_offset: 0.8 }
```

Section 1.4 describes it.

#### The clock tree

A tile may give some of its cells to a clock tree that is part of the fabric, the same in every design.
`nand2h_11x66` does; the other tiles leave the section out, and a tree is built for each design.

```yaml
clock_tree:
  trunk: R0_CB
  leaf: R5_CB
  leaf_gate:  { cell: R5_N2R_0, clock: A, enable: B }
  block_gate: { cell: R0_N2L_0, clock: A, enable: B }
  block: 8
  loads: { sky130_fd_sc_hd__dfbbp_1: CLK }
```

| Key | Meaning |
|-----|---------|
| `trunk` | The clock buffer the tree's upper levels use, in the tiles where a level has a buffer |
| `leaf` | The clock buffer that drives the tile's own cells |
| `leaf_gate` | A two-input logic cell in front of the leaf buffer: the clock on one input, a tie cell of the tile on the other |
| `block_gate` | The same in front of the trunk buffer of a block of tiles |
| `block` | Tiles a side of the largest block one gate holds still |
| `loads` | Optional. A cell type and one of its inputs: that input of every cell of the type is wired to its tile's leaf buffer in every design. Here, the clock input of each flip-flop |

Without `loads` a leaf buffer drives what each design has on the clock in its tile. With it the tree ends at
the flip-flops and no part of it is a design's.

The cells are named as in the tile (`template_name`). Section 4.8 describes the tree.

#### The tile

Each tile is 66 sites wide and 11 rows high. Every cell is listed with the site of its left edge and its row:

```yaml
tile_definition:
  dimensions_sites: { width: 66, height: 11 }
  cells:
    # row 0: tap, decap, clock buffer, four NAND2, inverter | tap, tie cell, flip-flop, inverter
    - { template_name: "R0_T0",  cell_type: "sky130_fd_sc_hd__tapvpwrvgnd_1", origin_sites: { x: 0,  y: 0 } }
    - { template_name: "R0_C3",  cell_type: "sky130_fd_sc_hd__decap_3",       origin_sites: { x: 1,  y: 0 } }
    - { template_name: "R0_CB",  cell_type: "sky130_fd_sc_hd__clkbuf_4",      origin_sites: { x: 4,  y: 0 } }
    - { template_name: "R0_N2L", cell_type: "sky130_fd_sc_hd__nand2_2",       origin_sites: { x: 10, y: 0 }, repeat: 4, spacing: 5 }
    # ... the rest of row 0, then rows 1 to 10
```

**Key points:**
- `repeat` and `spacing` place a run of the same cell: `R0_N2L_0` … `R0_N2L_3`, five sites apart.
- Every row has a well tap at site 0 and at site 33, and is filled from edge to edge: sites no logic cell
  takes hold a decap, or fill where two sites are left. `sasic check` names any cell that leaves the tile,
  any two that overlap and any site left empty.
- A tile of `nand2_11x66` has 145 cells, 109 of them for logic; a tile of `nand2b_11x66` has 153, 119 for
  logic; a tile of `fabric_11x66` has 155, 119 for logic; a tile of `nand2s_11x66` has 175, 83 for logic.
- Rows alternate N and FS over the whole fabric, not inside the tile (section 1.3).

`docs/tile_nand2_11x66.png`, `docs/tile_nand2b_11x66.png` and `docs/tile_11x66.png` show the tiles; `tools/draw-tile.py` draws them
(it needs matplotlib).

### 1.2 Modifying the Fabric (Advanced)

To change a tile, or to make a new one:

1. **Edit the YAML**, keeping every row full, and run `sasic check` on it. The check also builds the power
   grid on a small fabric and reports straps that would touch.
2. **Keep the Liberty file in step.** `fabric/<tile>.lib` lists the cell types synthesis may use. A cell type
   that is in the tile but not in the Liberty file is never used; one in the Liberty file but not in the tile
   makes a design
   mapped to it fail the capacity check.
3. **Give every new cell type its `pins`**, and a `tie_off` where low is not the level it leaks least at.
4. **Keep enough tie cells.** `sasic def --tie` holds every open input from a tie cell of its own tile, 32
   inputs an output: a tile with nothing placed on it has to be able to tie itself off. The tiles have eleven,
   one a row.
5. **Synthesize and place the designs again.** A placement names fabric cells, so it is of one tile file.
6. **See what the designs make of the mix** with `tools/tile_mix.py` (section 1.5).

### 1.3 Generating Fabric Files

Once the tile is defined, one command checks it and one builds the fabric:

```bash
pip install -e .                       # once: installs the sasic command

sasic check  fabric/nand2_11x66.yaml
sasic fabric fabric/nand2_11x66.yaml --cols 10 --rows 10 -o output/f10.def
```

`sasic check` reports cells that leave the tile, cells that overlap and sites left empty; a tile with any of
these cannot be built. `sasic fabric` writes a single DEF holding everything that is the same for every design
on the fabric.

**Size.** `--cols` and `--rows` give the size in tiles; without them the fabric has the `tiles_x` by `tiles_y`
of the tile file (32 × 32). The cells sit `--margin-sites` (default 10, 4.6 µm) from the left and right die
edges and `--margin-rows` (default 2, 5.44 µm) from the bottom and top, so they stay on the site grid.

**Rows.** One `ROW` per row of sites, alternating N and FS from the bottom of the fabric to the top. The count
runs over the whole fabric, not inside each tile: the tiles are 11 rows tall, so every other row of tiles is
flipped (N and FS trade places, no cell moves). Counting inside the tile would put the top row of one tile and
the bottom row of the next the same way up, with one row's power rail on the other's ground rail.

**Cells.** Every cell of every tile, `FIXED`, named `T<col>Y<row>__<template_name>`. An entry with `repeat`
gives `<template_name>_0`, `<template_name>_1`, … A 10 × 10 fabric of `nand2_11x66` has 14,500 cells: 10,900
for logic, 200 clock buffers and 3,400 taps, decaps and scan gates (the `role` of each cell type in the tile
file says which is which).

**Pins.** 122 pins: 40 groups of `in_k`, `out_k`, `oeb_k`, plus `clk` and `rst_n`.

```
              North (met2):  in/out/oeb 10-19, left to right; rst_n in the middle
            ┌─────────────────────────────────────────┐
  West      │                                         │   East
  (met3)    │                                         │   (met3)
  0-9,      │               FABRIC                    │   20-29,
  bottom    │                                         │   top to
  to top    │                                         │   bottom
            └─────────────────────────────────────────┘
              South (met2):  in/out/oeb 30-39, right to left; clk in the middle
```

- The left and right edges are divided into 11 parts with a group at each division; the top and bottom edges
  into 12, the middle division being left to `rst_n` (top) and `clk` (bottom).
- Every pin is on a routing track: met2 tracks (0.46 µm pitch) on the top and bottom, met3 tracks (0.68 µm
  pitch) on the sides. `in`, `out` and `oeb` of a group are two tracks apart with `out` in the middle.
- A pin is a strip from the die's edge inwards, 0.28 × 0.6 µm on met2 and 0.3 × 0.8 µm on met3: each has at
  least the least area its layer allows (0.0676 and 0.24 µm²), so a pin no wire is routed to is still legal.
- `in_*`, `clk` and `rst_n` are inputs, `out_*` and `oeb_*` outputs; `clk` is marked `USE CLOCK`.
- A die too small to give every pin a track of its own is refused with a message naming the two pins.

### 1.4 Power Grid

The fabric DEF also carries the power grid, which is the same for every design on the fabric. The tile file
describes it in its `power` section; a tile file without one gives a DEF without supply nets.

```yaml
power:
  nets:       { power: VPWR, ground: VGND }
  pins:       { power: [VPWR, VPB], ground: [VGND, VNB] }
  rails:      { layer: met1, width: 0.48 }
  vertical:   { layer: met4, width: 1.6, power: [16.10], ground: [0.92] }
  horizontal: { layer: met5, width: 1.6, power: [22.44], ground: [7.48] }
  ring:       { width: 1.6, spacing: 1.7, core_offset: 1.5, die_offset: 0.8 }
```

Distances are in microns, and a strap is placed by its centre, measured from the tile's lower left corner.

**Rails.** One along every row boundary, as wide as the fabric, on the supply rails the cells themselves have
there: ground under a row that faces N and power under one that faces FS, so the two alternate.

**Straps.** At the same places in every tile. A vertical strap is joined to every rail of its net by a stack of
vias (met1 to met4 in the tiles here), and to every horizontal strap of its net by one via. The tiles in
`fabric/` have one power and one ground strap a tile in each direction, half a tile apart: 15.18 µm across and
14.96 µm up. A tile is 11 rows tall, so in every other row of tiles the rails are the other way round and a
strap's vias land on the other rails; the straps themselves do not move.

**Rings.** Two around the cells, ground inside and power outside, with their left and right sides on the
vertical straps' layer and their top and bottom on the horizontal straps'. Every strap runs on to the ring of
its net and is joined to it there. They need room between the cells and the die's edge:

```
 die edge   power ring    ground ring    cells
    │ 0.8 µm │ 1.6 µm │ 1.7 µm │ 1.6 µm │ 1.5 µm │
    └────────── 7.2 µm, so 16 sites and 3 rows ──┘
```

The default margin (10 sites and 2 rows) is smaller, so the rings are a choice made when the fabric is sized:

```bash
sasic fabric fabric/nand2_11x66.yaml --cols 10 --rows 10 --rings -o output/f10.def
```

`--rings` makes the margin at least 16 sites and 3 rows, which for 10 × 10 tiles makes the die 318.32 ×
315.52 µm in place of 312.80 × 310.08 µm; every pin moves with the die's edge. Without it the grid has no
rings and each vertical strap ends on the outermost rails of its net, each horizontal one at the edge of the
cells; the command's summary line says which was drawn. `--no-power` leaves the grid out altogether.

**In the DEF.** A `VIAS` section with the vias the grid uses, a `VPWR` and a `VGND` pin whose shapes are the
net's metal on the grid's top layer, and a `SPECIALNETS` section with both nets: every cell's supply pins
(`( * VPWR ) ( * VPB )` and `( * VGND ) ( * VNB )`), then the rails, straps, rings and vias.

**Checked.** `sasic check` draws the grid on a small fabric, with and without rings, and reports a crossing too
small for a via and any place where the two nets come closer than the layer allows. Against OpenROAD's own
grid generator, given the same widths and positions: without rings every wire, via and pin shape is the same
(269 wires and vias on a 2 × 2 fabric); with rings all but two of 301 are, the horizontal ground straps, which
OpenROAD runs on past the ground ring to the outer edge of the power ring and `sasic` ends on the ground ring.
OpenROAD finds every shape of both nets connected, and KLayout's SKY130 rule deck (metal and via rules) finds
nothing on the grid's metal.

**Measured.** With the grid in the DEF, `arith` (with and without rings) and the 6502 (with rings) on 10 × 10
tiles, each with its clock tree, repair and ties, go through OpenROAD's global and detailed routing with no
violations. The timing figures of section 4 do not change with the grid: they are taken before routing, from
the placement.

### 1.5 The Mix of Cells

A design fits a fabric that has enough cells of every type it uses, so the type it runs out of first sets the
number of tiles it needs, and what is left of the other types is area nobody uses. `tools/tile_mix.py` gives
that number for every synthesized design and every tile it is given:

```bash
./tools/synthesize_all.sh nand2_11x66 && ./tools/synthesize_all.sh nand2b_11x66 && ./tools/synthesize_all.sh fabric_11x66
python3 tools/tile_mix.py fabric/nand2_11x66.yaml fabric/nand2b_11x66.yaml fabric/fabric_11x66.yaml
```

```
design                                     nand2_11x66                      nand2b_11x66                      fabric_11x66
                        tiles       runs out of   used    tiles       runs out of   used    tiles       runs out of   used
6502                     35.8     inv_2+nand2_2    78%     32.5     nand2_2+inv_2    81%     35.8           dfbbp_1    70%
aes_128                1404.8           nand2_2    76%   1382.2           nand2_2    73%   1458.1           nand3_2    75%
arith                    12.0             buf_2    35%      8.6             buf_2    47%      6.7             buf_2    54%
frv32_soc               726.5           dfbbp_1    84%    645.8           dfrtp_1    84%   1453.0           dfbbp_1    40%
soc                     859.4           nand2_2    93%    803.3           nand2_2    89%   1593.8           dfbbp_1    48%
tt_bit_serial_cpu        17.7           nand2_2    92%     16.4           nand2_2    88%     27.8           dfbbp_1    54%
tt_kianv_rv32ima        404.3     inv_2+nand2_2    89%    383.4           nand2_2    86%    618.8           dfbbp_1    53%
tt_sha256               384.3     inv_2+nand2_2    80%    338.8           nand2_2    80%    407.8           nand3_2    66%
tt_spi_pwm               20.5     nand2_2+inv_2    93%     18.1     inv_2+nand2_2    94%     36.5           dfbbp_1    47%
tt_tiny_nn              167.2     inv_2+nand2_2    74%    151.9           nand2_2    76%    147.2            nor2_2    78%
tt_uart_rv32i           226.6     inv_2+nand2_2    95%    205.8     inv_2+nand2_2    94%    444.5           dfbbp_1    42%
tt_warp                 107.6     inv_2+nand2_2    72%     96.3     inv_2+nand2_2    75%    108.6            nor2_2    66%
uart_to_spi_bridge       26.0     inv_2+nand2_2    88%     22.4     inv_2+nand2_2    90%     41.0           dfbbp_1    48%
vga_glyph_demo           28.9     inv_2+nand2_2    69%     26.3           nand2_2    70%     27.7           nand3_2    64%
z80                     142.9     inv_2+nand2_2    63%    133.7     inv_2+nand2_2    67%    160.3            nor2_2    50%

tiles needed relative to nand2_11x66, geometric mean over 15 designs: nand2_11x66 1.00, nand2b_11x66 0.90, fabric_11x66 1.25
```

The tiles are a fraction: 35.8 is a fabric of 36 tiles or more. The count is with the tile's stand-ins, as
`sasic place` uses them (section 4.3): `inv_2+nand2_2` says that the two types together run out, every
inverter and every NAND gate of that many tiles in use, some NAND gates as inverters. *used* is the design's
cell area against the logic area of those tiles.

**`--live`** leaves out the cells whose outputs go nowhere, which `sasic place` gives a cell all the same.
`tools/synth.py` leaves none (section 3.1), so here it changes nothing; it is for a netlist from elsewhere.
Yosys's `insbuf` buffers every alias that is left when it runs, read or not, and a tile with few buffers then
looks short of them: before `synth.py` split buses, 268 of the 335 buffers of `tt_spi_pwm` on `nand2_11x66`
and 4,422 of the 4,523 of `aes_128` drove nothing, five of the 15 designs ran out of buffers first, and
`nand2b_11x66`, with seven a tile for five, seemed to need 0.77 of the tiles.

**What the designs want**, in the 15 of `designs/src`:

- *Inverters and NAND gates together.* With a NAND gate standing in for an inverter the two are one pool, and
  ten of the 15 designs run out of that pool on `nand2_11x66`, using 63 to 95 % of the logic area.
- *Flip-flops without a set.* Of 24,586 flip-flops, 23,843 have neither an asynchronous set nor a reset, 655
  have a reset, 88 a set, and none has both. `dfbbp_1` has both and two outputs in 26 sites; `dfrtp_1` has a
  reset in 20, and synthesis makes the 88 from it with two inverters each (section 3.5).
- *Flip-flops more than gate types.* `fabric_11x66` needs less cell area than `nand2_11x66` (its NOR2 and NAND3
  gates save about 8 %) and a quarter more tiles: with four flip-flops a tile, eight of the 15 designs run
  out of those first, at 40 to 70 % of the logic area.

**`nand2b_11x66`** is the NAND2 tile with `dfrtp_1` for `dfbbp_1`, and the sites that frees given to one more
flip-flop, one more NAND gate, six more inverters and two more buffers: 618 sites of logic for 615. It
needs 0.90 of the tiles, 0.72 (`arith`) to 0.98 (`aes_128`). What it gives up is the flip-flop with both a set
and a reset, which no design here has, and the inverted output, which the netlists for the other two tiles
read on 3,690 of their 49,172 flip-flops; here an inverter makes it, and the counts above include those.

**`--search`** looks for a better mix of the first tile's own cell types in the sites its logic cells take now,
by moving one or two cells at a time between types while the geometric mean falls. On `nand2_11x66` it
finds 64 NAND2, 21 inverters and 6 buffers with the 8 flip-flops, which needs 0.4 % fewer tiles: the gain of
`nand2b_11x66` is the smaller flip-flop, not the proportions. On `nand2b_11x66` it finds 69 NAND2, 23 inverters, 11 buffers and 8 flip-flops, 0.97 of
its tiles, which is within what a different set of designs would change. It counts the buffers the designs
come with; repair and hold padding take theirs from what is left, and the search knows nothing of rows: the
mix it gives still has to be laid out with a tap at sites 0 and 33 and a tie cell in every row.

**What the count leaves out.** Routing and timing, so it is a lower bound on the fabric. The Z80 has cells for
12 × 12 tiles of `nand2b_11x66`; OpenROAD's global router fails on 13 × 13, with 86 % of the routing resources
in use, and on 15 × 15, with 77 %. On 16 × 16 it fails or completes with the seed of the placement, at 67 to
70 %, and it completes on 17 × 17 with 66 %; on `nand2_11x66` it completes on 16 × 16 with 64 %, on 4 to 10 %
less wire. A global route that completes is not yet a layout: on 16 × 16 tiles the detailed route of
`nand2_11x66` ends clean with one routing setting changed and that of `nand2b_11x66` does not (section 5.3).
For that design the wires set the size of the fabric, and the tile with more cells gains it nothing. The 6502 is the other case: it routes on 6 × 6 tiles of `nand2b_11x66`, nine tenths full, with 46 % of
the routing resources in use (section 5.3).

**`nand2s_11x66`** is for that case: `nand2_11x66` with cells taken out. Every run of five NAND gates is
three, with 3, 2, 2 and 3 free sites around them, and one flip-flop of each pair is gone: 44 NAND gates and 4
flip-flops a tile for 66 and 8, with the 19 inverters, the 5 buffers and the 11 tie cells where they were.
The freed sites hold decaps and fill: 280 of the tile's 726 sites are not cells, where `nand2_11x66` has 66.
A design is synthesized for `nand2_11x66`, and `tools/tile_mix.py` counts it on this tile from those
netlists.

What the Z80 leaves spare on 16 × 16 tiles of `nand2_11x66` is what the tile gives up. It uses 4,837 of the
4,864 inverters, all 19 in 247 of the 256 tiles, 43 % of the NAND gates and 160 of the 2,048 flip-flops; a
tile in the middle of the fabric has 27 NAND gates and nearly all of its flip-flops spare, and each of their
inputs is tied
by a wire on metal 1 (section 4.10). Measured on the same 16 × 16 tiles with rings, the default seed, the
clock tree, repair and ties, and the router's settings as section 5.3 has them (80 % of every layer):

| | `nand2_11x66` | `nand2s_11x66` |
|---|---:|---:|
| Open inputs tied | 28,877 | 13,517 |
| Placed wirelength | 585.5 mm | 603.4 mm |
| Global route | 1,078.6 mm, 64 % | 1,025.4 mm, 61 % |
| Violations after 20 passes of the detailed route | 548 | 116 |
| Violations at the end | 143, after all 64 passes | 0, after 58 |
| Routed wire | 830.5 mm | 799.6 mm |
| Vias | 139,977 | 117,955 |

The violations of `nand2_11x66` are shorts and spacings on metal 1 and metal 2 in the full tiles at the
middle of the fabric, and only where both layers are about two thirds in use: after 20 passes the tiles with
ten or more are at 66 % of metal 1 and 69 % of metal 2, the full tiles with none at 55 % and 57 %. The tie
wires take 14 points of metal 1 in every tile, and 6 or 7 on `nand2s_11x66`.
Two things about these figures. The route was run with the design read from the DEF alone and
`-droute_end_iter 64`, and its 143 are not the 110 of section 5.3 for the same tile; the two tiles here were
run the same way. And it is one design with one placement seed: the timing and KLayout's check were not run
on `nand2s_11x66`.

By its cells the tile needs more of the fabric. Over the 15 designs it is 1.52 times the tiles of
`nand2_11x66` (geometric mean), from 1.0 (`arith`, which runs out of buffers on both) to 2.0 (`frv32_soc`):
seven designs run out of its four flip-flops first. The Z80 has cells for 193
tiles of it against 143, 14 × 14 for 12 × 12; its global route fails on 14 × 14, with 82 % of the routing
resources in use, and completes on 15 × 15 with 66 %. A design that fills `nand2_11x66` by its cells gains
nothing here, and a lower limit on the cells of a tile in the placer does not do the same job: with 53 cells
a tile in place of 58 on `nand2_11x66`, the Z80's global route is 1,162.0 mm and ends with congestion.

---

## Phase 2: Design Preparation

### 2.1 Fixed Interface Requirements

All designs **MUST** use the `sasic_top` module with this exact interface:

```verilog
module sasic_top (
    // Clock and Reset
    input  wire clk,              // Global clock
    input  wire rst_n,            // Active-low reset

    // 40 Input pins (10 per side)
    input  wire in_0,  input  wire in_1,  input  wire in_2,  input  wire in_3,
    input  wire in_4,  input  wire in_5,  input  wire in_6,  input  wire in_7,
    input  wire in_8,  input  wire in_9,  input  wire in_10, input  wire in_11,
    input  wire in_12, input  wire in_13, input  wire in_14, input  wire in_15,
    input  wire in_16, input  wire in_17, input  wire in_18, input  wire in_19,
    input  wire in_20, input  wire in_21, input  wire in_22, input  wire in_23,
    input  wire in_24, input  wire in_25, input  wire in_26, input  wire in_27,
    input  wire in_28, input  wire in_29, input  wire in_30, input  wire in_31,
    input  wire in_32, input  wire in_33, input  wire in_34, input  wire in_35,
    input  wire in_36, input  wire in_37, input  wire in_38, input  wire in_39,

    // 40 Output pins (10 per side)
    output wire out_0,  output wire out_1,  output wire out_2,  output wire out_3,
    output wire out_4,  output wire out_5,  output wire out_6,  output wire out_7,
    output wire out_8,  output wire out_9,  output wire out_10, output wire out_11,
    output wire out_12, output wire out_13, output wire out_14, output wire out_15,
    output wire out_16, output wire out_17, output wire out_18, output wire out_19,
    output wire out_20, output wire out_21, output wire out_22, output wire out_23,
    output wire out_24, output wire out_25, output wire out_26, output wire out_27,
    output wire out_28, output wire out_29, output wire out_30, output wire out_31,
    output wire out_32, output wire out_33, output wire out_34, output wire out_35,
    output wire out_36, output wire out_37, output wire out_38, output wire out_39,

    // 40 Output Enable pins (10 per side, active LOW)
    output wire oeb_0,  output wire oeb_1,  output wire oeb_2,  output wire oeb_3,
    output wire oeb_4,  output wire oeb_5,  output wire oeb_6,  output wire oeb_7,
    output wire oeb_8,  output wire oeb_9,  output wire oeb_10, output wire oeb_11,
    output wire oeb_12, output wire oeb_13, output wire oeb_14, output wire oeb_15,
    output wire oeb_16, output wire oeb_17, output wire oeb_18, output wire oeb_19,
    output wire oeb_20, output wire oeb_21, output wire oeb_22, output wire oeb_23,
    output wire oeb_24, output wire oeb_25, output wire oeb_26, output wire oeb_27,
    output wire oeb_28, output wire oeb_29, output wire oeb_30, output wire oeb_31,
    output wire oeb_32, output wire oeb_33, output wire oeb_34, output wire oeb_35,
    output wire oeb_36, output wire oeb_37, output wire oeb_38, output wire oeb_39
);
    // Your implementation here
endmodule
```

### 2.2 Understanding Tri-State I/O

Each I/O group consists of 3 pins:

| Pin | Direction | Purpose |
|-----|-----------|---------|
| `in_X` | Input to fabric | Receive external signal |
| `out_X` | Output from fabric | Drive external signal |
| `oeb_X` | Output from fabric | Output enable bar (active LOW) |

**Configuration:**

```verilog
// ========== Example 1: Pin as OUTPUT ==========
assign out_0 = my_output_signal;  // Drive this signal
assign oeb_0 = 1'b0;               // Enable output (LOW = enabled)

// ========== Example 2: Pin as INPUT ==========
wire external_input = in_0;       // Read this signal
assign out_0 = 1'b0;               // Don't care (output disabled)
assign oeb_0 = 1'b1;               // Disable output (HIGH = disabled)

// ========== Example 3: Bidirectional (with control) ==========
assign out_0 = tx_data;            // Transmit data
assign oeb_0 = ~tx_enable;         // Enable output when tx_enable=1
wire rx_data = in_0;               // Receive data (always readable)
```

### 2.3 Design Template

Use this template for your designs:

```verilog
`default_nettype none

// ========== YOUR SUBMODULES HERE ==========
module my_logic (
    input  wire        clk,
    input  wire        rst_n,
    input  wire [7:0]  data_in,
    output reg  [7:0]  data_out,
    // ... other ports
);
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n)
            data_out <= 8'b0;
        else
            data_out <= data_in + 1;
    end
endmodule

// ========== TOP MODULE (REQUIRED) ==========
module sasic_top (
    input  wire clk,
    input  wire rst_n,
    input  wire in_0,  input  wire in_1,  ...,  input  wire in_39,
    output wire out_0, output wire out_1, ..., output wire out_39,
    output wire oeb_0, output wire oeb_1, ..., output wire oeb_39
);

    // ========== INSTANTIATE YOUR DESIGN ==========
    my_logic u_logic (
        .clk(clk),
        .rst_n(rst_n),
        .data_in({in_7, in_6, in_5, in_4, in_3, in_2, in_1, in_0}),
        .data_out({out_7, out_6, out_5, out_4, out_3, out_2, out_1, out_0})
    );

    // ========== CONFIGURE OUTPUT ENABLES ==========
    // Set oeb LOW for outputs, HIGH for inputs
    // This example: pins 0-7 are outputs, rest are inputs
    assign {oeb_39, oeb_38, oeb_37, oeb_36, oeb_35, oeb_34, oeb_33, oeb_32,
            oeb_31, oeb_30, oeb_29, oeb_28, oeb_27, oeb_26, oeb_25, oeb_24,
            oeb_23, oeb_22, oeb_21, oeb_20, oeb_19, oeb_18, oeb_17, oeb_16,
            oeb_15, oeb_14, oeb_13, oeb_12, oeb_11, oeb_10, oeb_9,  oeb_8,
            oeb_7,  oeb_6,  oeb_5,  oeb_4,  oeb_3,  oeb_2,  oeb_1,  oeb_0}
        = 40'hFFFFFF00;  // Lower 8 bits = outputs (oeb=0), rest = inputs (oeb=1)

    // ========== TIE UNUSED OUTPUTS ==========
    assign {out_39, out_38, out_37, out_36, out_35, out_34, out_33, out_32,
            out_31, out_30, out_29, out_28, out_27, out_26, out_25, out_24,
            out_23, out_22, out_21, out_20, out_19, out_18, out_17, out_16,
            out_15, out_14, out_13, out_12, out_11, out_10, out_9,  out_8}
        = 32'b0;

endmodule

`default_nettype wire
```

### 2.4 Design Guidelines

#### Do's ✅

- **Use behavioral arithmetic**: `+`, `-`, `*` operators map well to fabric cells
- **Use explicit flip-flops**: `nand2_11x66` and `fabric_11x66` have DFBBP cells with set and reset; `nand2b_11x66` has DFRTP cells, with a reset (section 3.5)
- **Keep utilization < 70%**: Target 50-70% for good routability
- **Pipeline long paths**: Break combinational chains with registers
- **Use clock and reset**: All flip-flops should use `clk` and `rst_n`

#### Don'ts ❌

- **Don't change port names**: Must match `sasic_top` interface exactly
- **Don't use latches**: Only D flip-flops are available
- **Don't exceed capacity**: Maximum ~70,000 functional cells
- **Don't use complex memory**: No block RAM in fabric (use registers)
- **Don't use analog cells**: Digital fabric only

#### Coding Style

```verilog
// ✅ GOOD: Behavioral arithmetic
assign sum = a + b;
assign diff = a - b;

// ✅ GOOD: Explicit flip-flop
always @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        count <= 8'b0;
    else if (enable)
        count <= count + 1;
end

// ❌ BAD: Latch inference
always @(*) begin
    if (enable)
        q <= d;  // Latch! Not supported
end

// ❌ BAD: Complex case with don't-cares
always @(*) begin
    case (sel)
        2'b00: y = a;
        2'b01: y = b;
        default: y = 1'bx;  // May infer $lut
    endcase
end
```

### 2.5 Example Designs

#### Example 1: Simple ALU

```verilog
module sasic_top (
    input  wire clk, rst_n,
    input  wire in_0,  ..., input  wire in_39,
    output wire out_0, ..., output wire out_39,
    output wire oeb_0, ..., output wire oeb_39
);

    wire [7:0] a = {in_7, in_6, in_5, in_4, in_3, in_2, in_1, in_0};
    wire [7:0] b = {in_15, in_14, in_13, in_12, in_11, in_10, in_9, in_8};
    wire [2:0] op = {in_18, in_17, in_16};

    reg [7:0] result;
    reg       carry;

    always @(*) begin
        case (op)
            3'b000: {carry, result} = a + b;      // ADD
            3'b001: {carry, result} = a - b;      // SUB
            3'b010: result = a & b;               // AND
            3'b011: result = a | b;               // OR
            3'b100: result = a ^ b;               // XOR
            3'b101: result = ~a;                  // NOT
            default: result = 8'b0;
        endcase
    end

    assign {out_7, out_6, out_5, out_4, out_3, out_2, out_1, out_0} = result;
    assign out_8 = carry;

    // Configure I/O
    assign {oeb_39, ..., oeb_0} = 40'hFFFFFE00;  // out_0-8 are outputs
    assign {out_39, ..., out_9} = 31'b0;

endmodule
```

#### Example 2: Counter with Parallel Load

```verilog
module sasic_top (
    input  wire clk, rst_n,
    input  wire in_0,  ..., input  wire in_39,
    output wire out_0, ..., output wire out_39,
    output wire oeb_0, ..., output wire oeb_39
);

    wire [15:0] load_data = {in_15, ..., in_0};
    wire        load_en   = in_16;
    wire        count_en  = in_17;

    reg [15:0] counter;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n)
            counter <= 16'b0;
        else if (load_en)
            counter <= load_data;
        else if (count_en)
            counter <= counter + 1;
    end

    assign {out_15, ..., out_0} = counter;

    assign {oeb_39, ..., oeb_0} = 40'hFFFF0000;  // out_0-15 are outputs
    assign {out_39, ..., out_16} = 24'b0;

endmodule
```

---

## Phase 3: Synthesis & Technology Mapping

### 3.1 Synthesis Overview

`tools/synth.py` runs Yosys and ABC on the design and checks the result against the fabric:

1. Reads the Verilog (SystemVerilog for a `.sv` file) and elaborates it from `sasic_top`.
2. Turns processes, state machines and memories into logic, and flattens the hierarchy when asked to.
3. Maps flip-flops to the fabric's flip-flop (`dfflibmap`) and the logic to the gates in the fabric's Liberty
   file (ABC).
4. Puts a buffer where two names would otherwise be one wire, such as an output fed straight from an input
   (`insbuf`), and makes every constant a tie cell (`hilomap`): the placer refuses a netlist with a constant on
   a pin. Buses are split into their bits first (`splitnets`, ports excepted) and the unread bits removed:
   Yosys keeps a whole bus for one bit in use, and a buffer on each of its other bits would drive nothing.
5. Writes the mapped netlist and counts its cells against what the fabric has.

### 3.2 Running Synthesis

One design:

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

Every design in `designs/src/`, for one fabric:

```bash
./tools/synthesize_all.sh                 # nand2_11x66
./tools/synthesize_all.sh fabric_11x66    # the mixed-gate tile
make synth                                # the same as the first
```

The batch names its outputs `designs/synth/<design>_<fabric>_mapped.json`, which is where `make place` looks
for them. It ends with a line a design: `OK`, `OVER` for a design that synthesizes but needs more cells of some
type than the fabric has, or `FAIL`.

**SystemVerilog.** A file whose name ends in `.sv` is read with `read_verilog -sv`, by `synth.py` and so by the
batch; `--sv` reads every file that way whatever its name. `designs/src/tt_warp.sv` needs it: it uses static
casts (`1'(...)`), which plain Verilog does not have.

### 3.3 Synthesis Parameters

| Parameter | Required | Default | Description |
|-----------|----------|---------|-------------|
| `-d`, `--design` | Yes | - | Input Verilog or SystemVerilog file(s) |
| `-t`, `--top` | Yes | - | Top module name (`sasic_top`) |
| `-l`, `--liberty` | Yes | - | The fabric's Liberty file, for ABC (`fabric/<tile>.lib`) |
| `-m`, `--techmap` | Yes | - | Technology mapping rules (`tech/techmap_2.v`) |
| `--fabric` | Recommended | - | Tile description, for the capacity check |
| `-o`, `--output` | No | `<top>` | Output base name |
| `--dff-liberty` | No | `--liberty` | Liberty file for flip-flop mapping |
| `--flatten` | No | False | Flatten the hierarchy |
| `--sv` | No | False | Read every file as SystemVerilog (`.sv` files are read that way without it) |
| `--abc-mode` | No | `gate_default` | ABC optimization mode |
| `--clock-period` | No | - | Clock period in ns |
| `-D`, `--delay` | No | 7500 | ABC delay target in ps |
| `-v`, `--verbose` | No | False | Verbose output |

### 3.4 ABC Optimization Modes

| Mode | Description | Use Case |
|------|-------------|----------|
| `gate_default` | No script, let ABC decide | General purpose |
| `area_basic` | Area optimization | High utilization designs |
| `area_min` | Aggressive area minimization | Maximum density |

### 3.5 Technology Mapping

The cells a design can be mapped to are the ones in the fabric's Liberty file: `nand2_2`, `inv_2`, `buf_2` and
`dfbbp_1` for `nand2_11x66`, and `nor2_2` and `nand3_2` as well for `fabric_11x66`. ABC builds everything,
adders included, from those gates.

`nand2b_11x66` has `dfrtp_1` for its flip-flop: an asynchronous reset, no set and no inverted output. Yosys
maps a flip-flop with a reset or with neither straight onto it (`RESET_B` tied high for the second), and one
with an asynchronous set onto a `dfrtp_1` between two inverters: it stores the inverse and resets to 0. A
flip-flop with both a set and a reset cannot be made of it, and synthesis stops with *"dffs with async set
and reset are not supported"*; such a design belongs on one of the other tiles.

`tech/techmap_2.v` holds rules that map adders onto half-adder cells (`ha_2`) and an OR gate. No tile in
`fabric/` has those cells, and with the present script no rule of the file fires: arithmetic is already in
gates when the file is read. A mapped netlist has none of its cells. The file is kept for a tile that has
half adders.

### 3.6 Output Files

```
designs/synth/arith_nand2_11x66_mapped.json   # the mapped netlist, which sasic place reads
designs/synth/arith_nand2_11x66_mapped.v      # the same as structural Verilog
designs/synth/arith_nand2_11x66_mapped.blif   # and as BLIF
synthesis.log                                 # Yosys's log, in the directory synth.py ran in
techmap_whitelist.v                           # the techmap rules in use, in the same directory
```

`sasic place` takes the JSON or the Verilog (section 4.4). Use the same one for every later step: Yosys numbers
the cells anew in the Verilog it writes, so the two files name them differently.

### 3.7 Checking the Output

`synth.py` ends with the cells the design needs against what the fabric has:

```
Mapped cell usage (by type):
  sky130_fd_sc_hd__buf_2           : 69
  sky130_fd_sc_hd__conb_1          : 3
  sky130_fd_sc_hd__dfbbp_1         : 261
  sky130_fd_sc_hd__inv_2           : 2677
  sky130_fd_sc_hd__nand2_2         : 6465

Resources vs Capacity (excluding non-functional classes):
  sky130_fd_sc_hd__buf_2           : 69/5120 (1%)
  sky130_fd_sc_hd__dfbbp_1         : 261/8192 (3%)
  sky130_fd_sc_hd__inv_2           : 2677/19456 (14%)
  sky130_fd_sc_hd__nand2_2         : 6465/67584 (10%)

Functional area utilization (site-widths): 47418/647168 (7.3%)

Capacity check: OK
```

The capacity is that of the fabric the tile file describes, 32 × 32 tiles. A smaller fabric
(`sasic place --cols --rows`) has proportionally less, and `sasic place` checks the design against the fabric it
is given.

A design with too many cells of one type still fits when the tile lets another type stand in for it and that
one has room (section 4.3). The check then ends with `Capacity check: OK with stand-ins` and the cells
`sasic place` will move, and the exit code is 0.

| Exit code | Meaning |
|-----------|---------|
| 0 | Synthesized, and it fits (with stand-ins, if it says so) |
| 2 | Synthesized, but it needs more cells of some type than the fabric has, stand-ins counted |
| 3 | `$lut` cells are left: ABC could not map the logic |
| other | Yosys failed; see `synthesis.log` |

### 3.8 Common Synthesis Issues

#### Issue: a syntax error in a file that is SystemVerilog

```
designs/src/tt_warp.v:276: ERROR: Static cast is only supported in SystemVerilog mode.
```

**Solution:** name the file `.sv`, or pass `--sv`.

#### Issue: Port Name Mismatch

`sasic place` refuses a design with a port the fabric has no pin for, or one of the wrong direction.

**Solution:** give the module exactly the 122 ports of section 2.1, with those names.

#### Issue: Unmapped Cells

```
ERROR: $lut cells remain after technology mapping
```

**Solution:**
- Avoid `case` statements with `x` or `z`
- Use explicit logic equations
- Add `--flatten`

#### Issue: Capacity

```
  sky130_fd_sc_hd__nand2_2         : 92715/67584 (137%)  **OVER**
ERROR: Fabric capacity violations detected.
```

**Solution:**
- Try `--abc-mode area_min`
- Try the other tile: `fabric_11x66` has NOR2 and NAND3 gates, which pack some logic more densely, and half
  the flip-flops
- Simplify the logic

#### Issue: Latch Inference

Yosys warns of a latch when a combinational block leaves a signal unassigned on some path. The fabric has no
latch cell, so the design then cannot be mapped.

**Solution:**
- Assign registers only in `always @(posedge clk)` blocks
- Give every signal of a combinational block a default value at its top

---

## Phase 4: Placement

### 4.1 Placement Overview

The fabric's cells do not move. Placing a design is choosing, for each of its cells, which logic cell of the
fabric stands for it:

1. `sasic place` reads the mapped netlist (the `*_mapped.json` of `synth.py`, or a structural Verilog file) and
   builds the fabric from the tile description.
2. It checks that the design fits: a fabric pin for every port, a fabric cell for every cell. Cells of a type
   the fabric is short of go on stand-ins, where the tile has them (section 4.3).
3. It makes a first placement, then shortens the wires by simulated annealing.
4. It writes the placement: which fabric cell each cell of the design is on.
5. `sasic clock` builds the clock tree from the fabric's clock buffers (section 4.8).
6. `sasic repair` repeats the nets with too many loads through the fabric's spare buffers (section 4.9).
7. `sasic def` writes the fabric with the placed design on it as a DEF, with its clock tree, its repaired nets
   and every open input tied (section 4.10).
8. `sasic draw` draws the result (section 5.2). When a timer then reports endpoints that fail hold, `sasic hold`
   pads them and `sasic def --hold` writes the DEF again (section 4.11).

### 4.2 Running Placement

```bash
# on the fabric the tile description gives (32 x 32 tiles)
sasic place fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json -o output/arith.place.json

# on a fabric of another size
sasic place fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json \
    --cols 10 --rows 10 -o output/arith.place.json

# the clock tree of the placed design
sasic clock fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
    -o output/arith.clock.json

# the nets with too many loads, cut into trees of spare buffers
sasic repair fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
    -o output/arith.repair.json

# the placed fabric as a DEF; the fabric's size is read from the placement
sasic def fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
    --clock output/arith.clock.json --repair output/arith.repair.json --tie -o output/arith.def
```

`--clock`, `--repair`, `--hold` and `--tie` are each optional. `--tree-wires` is for a fabric whose own clock
tree is routed (section 4.8). Without `--clock`, the DEF has the clock as one net from
the pin to every flip-flop; without `--repair`, every net is as the netlist has it; without `--tie`, inputs
that nothing drives are left open.

### 4.3 Placement Algorithm

**The start.** Cells are taken breadth first from the pins inwards. Each goes to the free fabric cell of its type
nearest the middle of the cells and pins it is already connected to. Nets that join more than 64 cells (a reset)
pull on nothing at this point.

**Annealing.** A move takes a random cell to a random fabric cell of its type within a window of tiles, and swaps
with the cell already there. A move that shortens the wires is kept; one that lengthens them is kept with a
probability that falls as the temperature does. The window shrinks as fewer moves are accepted, and the
temperature follows VPR's schedule. The last 5% of the moves only take improvements.

**What is measured.** The wirelength is the sum, over every net but the clock, of the half perimeter of the box
around what the net joins: a cell counts at its centre, a port at its pin. The clock is left out because its
wires are the clock tree's.

**Spreading.** No tile takes more of the design than half its logic cells, or 1.2 times the average per tile
when that is more. A design is spread rather than packed into the tiles nearest its pins, where its wires
could not all be routed.

**Stand-ins.** A fabric has a fixed number of cells of each type, and a design seldom wants them in the same
proportion: on `nand2_11x66` most designs run out of inverters while NAND gates are left over. A NAND gate with
one input held high is an inverter, and the tile file says so:

```yaml
sky130_fd_sc_hd__nand2_2: { width_sites: 5, pins: { A: input, B: input, Y: output },
                            stands_in: { sky130_fd_sc_hd__inv_2: { A: A, B: hi, Y: Y } } }
```

When a design has more cells of a type than the fabric, `sasic place` puts some of them on such stand-ins. This
is decided before placement, from the counts alone: the type that is short gives cells away until it is no
fuller than the type that takes them, so the cells left on it are not forced onto every last one the fabric has.
A design that fits as it is gets no stand-ins, and is placed as before. In `fabric_11x66`, a NAND2, a NOR2
(other input low) or a NAND3 can stand in for an inverter, and a NAND3 for a NAND2.

The design as placed is then not quite the netlist that was read: the cells moved have the stand-in's type and
pins, and their held inputs are on a constant net of the design, one it has or a new one (`stand_in_hi`, from a
tie cell `stand_in_tie` added to the design). `sasic def --tie` holds each of those inputs from a tie cell of
its own tile, like any other constant (section 4.10); without `--tie` they are all on that one net. The
placement file records which cells were moved, so every later command, given the same netlist file, sees the
design as it was placed.

The 6502 needs 933 inverters and 2,107 NAND gates. As it is, the smallest square fabric of `nand2_11x66` with
that many inverters is 8 × 8; with stand-ins it goes on 6 × 6, which is then 99% full, and on 7 × 7 with room
to route (section 5.3).

### 4.4 Placement Parameters

| Parameter | Required | Description |
|-----------|----------|-------------|
| `TILE.yaml` | Yes | Tile description |
| `NETLIST` | Yes | Mapped netlist: Yosys JSON (`write_json`), or structural Verilog when its name ends in `.v`, `.vg` or `.sv` |
| `-o` | Yes | The placement to write (JSON) |
| `--cols`, `--rows` | No | Fabric size in tiles (default: the tile description's) |
| `--margin-sites`, `--margin-rows` | No | Margin around the cells (default 10 sites, 2 rows) |
| `--rings` | No | Make the margin at least what the power rings need (16 sites, 3 rows; section 1.4) |
| `--top` | No | The design's module (default: the one Yosys marked as top) |
| `--seed` | No | Seed of the random moves (default 1) |
| `--effort` | No | Annealing moves per cell of the design (default 1000); 0 keeps the first placement |
| `--seconds` | No | Anneal for this long instead of counting moves |

The same netlist, fabric, seed and effort give the same placement again. With `--seconds` the result depends
on how fast the machine is.

More effort gives shorter wires and takes longer in proportion. For the 6502 (3,239 cells) on 10 x 10 tiles,
on one laptop: 105.1 mm at 300 moves per cell (about 4 s), 82.5 mm at 1000 (14 s), 68.7 mm at 3000 (42 s).

### 4.5 Output Files

```
arith.place.json         # which fabric cell each cell of the design is on, and the fabric's size
arith.clock.json         # the clock tree: what the clock pin and each buffer used drives (section 4.8)
arith.repair.json        # the nets that were cut and the pieces each now consists of (section 4.9)
arith.hold.json          # only after sasic hold: the endpoints padded against hold, and their buffers (section 4.11)
arith.def                # the fabric with the design on it
```

The placement file:

```json
{
 "design": "sasic_top",
 "fabric": { "tile": "nand2_11x66", "cols": 10, "rows": 10, "margin_sites": 10, "margin_rows": 2 },
 "cells": {
  "$abc$2554$auto$blifparse.cc:397:parse_blif$2555": "T2Y7__R5_I2L",
  ...
 }
}
```

A placement with stand-ins (section 4.3) also has `"stand_ins"`: each cell that was moved, with the type of the
cell it is on.

### 4.6 Understanding DEF Output

The DEF is the fabric's own (see 1.3), power grid included (see 1.4), with two changes: a fabric cell the
design uses carries the design's instance name, and there is a `NETS` section with the design's nets. Cells the
design does not use keep their fabric names and are connected to nothing, unless `--tie` holds their inputs
(section 4.10).

```def
DESIGN sasic_top ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 312800 310080 ) ;
ROW ROW_0 unithd 4600 5440 N DO 660 BY 1 STEP 460 0 ;
...
COMPONENTS 14500 ;
- T0Y0__R0_T0 sky130_fd_sc_hd__tapvpwrvgnd_1 + FIXED ( 4600 5440 ) N ;
- $abc$2554$auto$blifparse.cc:397:parse_blif$2959 sky130_fd_sc_hd__nand2_2 + FIXED ( 74520 21760 ) N ;
...
END COMPONENTS
PINS 124 ;
...
END PINS
SPECIALNETS 2 ;
...
END SPECIALNETS
NETS 606 ;
- clk ( PIN clk ) ( $flatten\A.\counter_inst.$auto$ff.cc:337:slice$497 CLK ) ... ;
...
END NETS
END DESIGN
```

A pin the design has no port for keeps a net of its own with nothing else on it.
With `--clock`, the clock net is cut at the clock tree's buffers (section 4.8); with `--repair`, the nets it
cut are written as their pieces (section 4.9); with `--tie`, the tie nets follow the design's (section 4.10).

**The netlist of the DEF.** `--verilog PLACED.v` also writes what the DEF holds as structural Verilog: one
module with the fabric's 122 pins as its ports and every cell of the fabric as an instance, the design's under
their own names, on the DEF's nets. A tool that loads a netlist and takes the placement from a DEF, or a
gate-level simulation of the fabric as it will be built, reads this file.

```verilog
module sasic_top (
  clk,
  rst_n,
  ...
);
  input clk;
  ...
  wire \$abc$1021$n87 ;
  sky130_fd_sc_hd__tapvpwrvgnd_1 T0Y0__R0_T0 ();
  sky130_fd_sc_hd__nand2_2 \$abc$1021$auto$blifparse.cc:396:parse_blif$1034  (.A(in_3), .B(\$abc$1021$n87 ), .Y(out_0));
  ...
endmodule
```

A net takes the name of the port it is on, a name that is not a plain identifier is written escaped, and the
cells' supply pins are left out, as in the netlists synthesis writes.

### 4.7 Placement Quality Metrics

`sasic place` prints one line:

```
sasic_top on nand2_11x66_10x10: 546 cells placed, wirelength 15.12 mm (52.72 mm before annealing), 546000 moves, 3.1 s -> output/arith.place.json
```

When cells went on stand-ins (section 4.3), the line says how many:

```
sasic_top on nand2_11x66_7x7: 3239 cells placed, 253 inv_2 on nand2_2 cells, wirelength 73.21 mm (228.42 mm before annealing), 3239000 moves, 18.3 s -> p.json
```

A design that does not fit is refused, with the types it has too many of even with stand-ins:

```
sasic: sasic_top does not fit on nand2_11x66_32x32: it needs 19569 sky130_fd_sc_hd__inv_2 (the fabric has 19456), 92715 sky130_fd_sc_hd__nand2_2 (the fabric has 67584); the cells that can stand in have no room for the rest either
```

### 4.8 Clock Tree

The fabric has clock buffers in every tile (the cell types with `role: clock` in the tile file; `nand2_11x66`
has two `clkbuf_4` a tile). A clock tree is a choice of which of them to use and what each drives:

```bash
sasic clock fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
    -o output/arith.clock.json [--fanout 16] [--max-skew UM] [--max-latency UM] [--buffer-delay UM]
```

```
sasic_top on nand2_11x66_10x10: clock clk to 11 cells through 1 buffer in 1 level, wire 0.51 mm, latency 329.5 um, skew 40.0 um -> output/arith.clock.json
```

**The tree.** Every cell on the clock is reached from the clock pin through the same number of buffers, and
neither the pin nor a buffer drives more than `--fanout` loads. The levels are the fewest that reach every cell:
one level up to `fanout`² cells, two up to `fanout`³.

**How it is built.** Two groupings of the cells are tried. One cuts them in halves across the wider side, from
the top down, until each group fits one buffer; the other gathers nearest neighbours from the bottom up. For
each, the buffers are put on free clock cells level by level, from the flip-flops towards the pin, each as near
as possible to what it drives (a minimum-cost assignment over the 12 nearest free clock cells of each buffer).
Single buffers are then moved to nearby free clock cells while that lowers the skew without adding more than a
tenth to the wire. Of the two trees, the one whose buffers are loaded most evenly is kept, and of two equally
even ones the one with less wire.

**The model.** Latency is the length of wire from the pin to a cell, measured between cell centres along x and
y, plus `--buffer-delay` for each buffer; skew is the longest latency less the shortest. The line `sasic clock`
prints gives these lengths. They guide the construction and are not delays: a buffer's delay depends on what it
drives, which is why even loading is preferred to short wire.

**Limits.** `--max-skew` and `--max-latency` are lengths in microns under the same model. When one is missed,
cells at the two extremes are moved or swapped between neighbouring buffers, and buffers are moved at any cost
in wire, for as long as that helps. A limit still missed is reported as a warning and the tree is written.

**The file.** For the clock pin and for each buffer used, named by its fabric cell, what it drives:

```json
{
 "design": "sasic_top",
 "pin": "clk",
 "fanout": 16,
 "drives": {
  "clk": ["T8Y5__R5_CB"],
  "T8Y5__R5_CB": ["$flatten\\A.\\counter_inst.$auto$ff.cc:337:slice$497", "..."]
 }
}
```

**In the DEF.** `sasic def --clock` cuts the clock net at the buffers. The pin's net keeps its name and ends at
the inputs of the first buffers; each buffer drives a net named after the clock net and the buffer. The pins of
a buffer are the ones its cell type lists in the tile file (`pins: { A: input, X: output }`).

```
- clk ( PIN clk ) ( T8Y5__R5_CB A ) ;
- clk_T8Y5__R5_CB ( T8Y5__R5_CB X ) ( $flatten\A.\counter_inst.$auto$ff.cc:337:slice$497 CLK ) ... ;
```

`sasic def` refuses a tree that is not one of this design as placed: made for another placement, with a buffer
that is not a clock cell, or missing a cell the clock drives.

**Measured.** Timing analysis in OpenROAD with the clock propagated through the tree, wire resistance and
capacitance estimated from the placement, typical corner, on the placements of section 5.3 (`nand2_11x66` with
power rings, the default seed and effort) with repair and ties in:

| Design | Fabric | Flip-flops | `--fanout` | Buffers | Levels | Clock latency (ns) | Skew (ps) |
|--------|--------|-----------:|-----------:|--------:|-------:|-------------------:|----------:|
| arith  | 10 × 10 |  11 | 16 |  1 | 1 | 0.205         |   1 |
| 6502   | 10 × 10 | 143 |  4 | 48 | 3 | 0.493 – 0.545 |  53 |
| 6502   | 10 × 10 | 143 |  8 | 21 | 2 | 0.420 – 0.526 | 106 |
| 6502   | 10 × 10 | 143 | 16 |  9 | 1 | 0.237 – 0.310 |  72 |
| z80    | 20 × 20 | 160 |  4 | 63 | 3 | 0.563 – 0.947 | 384 |
| z80    | 20 × 20 | 160 |  8 | 24 | 2 | 0.462 – 0.918 | 456 |
| z80    | 20 × 20 | 160 | 16 | 10 | 1 | 0.324 – 0.533 | 209 |

A fanout of 16 is the default: it uses the fewest buffers and gives the least latency, and its skew is close to
the smaller fanouts' or below. Designs with many more flip-flops than these have not been measured.

#### A clock tree that is part of the fabric

The tree above is made for one design. `nand2h_11x66` is `nand2_11x66` with a `clock_tree` section (section
1.1): the same cells in the same places, with both clock buffers of every tile and one or two of its NAND gates
given to a tree that is laid out from the size of the fabric and nothing else. The tree goes all the way: the
clock input of every flip-flop is on the leaf buffer of its tile, whether a design uses the flip-flop or not
(`loads` in the tile's description). Every design has the same tree, and decides one thing: where in it the
clock runs.

**The tree.** On 32 × 32 tiles:

```
clk pin, in the middle of the south edge
 └ T16Y0, T16Y8             two buffers up the middle column
   └ T16Y16                 the root, in the middle of the fabric
     └ T8Y16, T24Y16        left and right of it                       ┐ an H
       └ 4 buffers          the middle of each quarter (16 x 16 tiles) ┘
         └ 8 buffers        left and right of each                     ┐ an H
           └ 16 gates, each with a buffer     a block of 8 x 8 tiles   ┘
             └ 64 buffers                     4 x 4 tiles
               └ 256 buffers                  2 x 2 tiles
                 └ 1,024 gates, each with a buffer     a tile
                   └ 8,192 flip-flops                  the eight of each tile, on its buffer
```

It takes 1,377 of the fabric's 2,048 clock buffers and 1,040 of its 67,584 NAND gates, and there are 12 cells
in a row between the pin and a flip-flop, wherever the flip-flop is. For a fabric of any size
(`sasic/fixedclock.py`):

- The fabric is halved along both sides, level by level, until no block is more than three tiles a side. Each
  level has a buffer in the middle tile of each of its blocks, driven from the block it is a part of, and every
  block goes through the same number of levels.
- Where a level's blocks are more than `block` tiles a side, a buffer drives two more, left and right, and each
  of those the buffers above and below it, instead of four a quarter of a block away.
- The first level with blocks of `block` tiles a side or fewer has a gate in front of each of its buffers; a
  fabric no larger than that has one, in front of the root. Every tile has a gate in front of its leaf buffer.
- Buffers of the root's column, `block` tiles apart, repeat the clock from the pin at the edge to the root.
- A buffer is the trunk buffer of the tile it is meant for, or of the nearest tile whose trunk buffer is free
  (on 7 × 7 tiles the root and a buffer of the last level are both meant for the middle tile, and the second
  is one tile to its left).

`sasic fabric` says how much of the fabric the tree takes, and no cell of a design is placed on its gates: a
design has 65 of a tile's 66 NAND gates, and 64 in a tile with a block's gate.

**The gates.** A gate is a NAND gate with the clock on one input and a tie cell of its own tile on the other.
Held high, it passes the clock on, inverted; held low, its output stays high and nothing behind it switches.
Every path has two gates, so the clock at a flip-flop is the clock at the pin and not its inverse. A tile's gate
is held high when the design has a flip-flop in that tile, a block's when one of its tiles does. That level
is the one thing a design changes in the tree. The enables are nets like the design's others: `sasic def
--tie` writes them (section 4.10), to a tie cell and never to a rail.

**The flip-flops.** A tile's leaf buffer drives its eight flip-flops in every design. Where the clock runs in
a tile, it runs to all eight: the ones the design does not use are held in reset and switch nothing but their
clock inputs. Where it does not run, the leaf buffer's output stays high and so does the clock input of the
tile's flip-flops. Two things follow for a design, and `sasic clock` refuses a design that asks otherwise,
naming the cell:

- Every flip-flop is clocked by the clock pin. One clocked by a gate's output, by another input or by a
  constant cannot go on this fabric.
- The clock goes to clock inputs only. A design that uses the clock as data, on a gate's input, cannot either.

**The commands** are the same:

```bash
sasic clock fabric/nand2h_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
    -o output/arith.clock.json
```

```
sasic_top on nand2h_11x66_10x10: clock clk to 11 cells through the fabric's tree (124 buffers and 104 gates, 8 in a row): it runs in 4 of the 100 tiles and 1 of the 4 gated blocks, through 9 buffers, and clocks 32 of the fabric's 800 flip-flops, 21 of them not the design's, wire 7.01 mm, latency 439.6 um, skew 22.4 um -> output/arith.clock.json
```

The design is the one synthesized for `nand2_11x66`: the two tiles have the same cells. `--fanout` does not
shape the fabric's tree, and the limits are still compared with the lengths. The file has the form above and holds the
whole tree, with each of the design's flip-flops under the leaf buffer of its tile; `sasic def` refuses a file whose tree
is not the fabric's. In the DEF every buffer and every gate has its net, named as above, a leaf buffer's with
the eight flip-flops of its tile under the design's names where the design uses them,
and the tree's nets are marked as clock nets, so that a router gives them the clock's layers in every design:

```
- clk ( PIN clk ) ( T5Y0__R0_CB A ) + USE CLOCK ;
- clk_T7Y5__R0_CB ( T7Y5__R0_CB X ) ( T7Y2__R0_N2L_0 A ) ( T7Y7__R0_N2L_0 A ) + USE CLOCK ;
- clk_T7Y7__R0_N2L_0 ( T7Y7__R0_N2L_0 Y ) ( T7Y7__R0_CB A ) + USE CLOCK ;
- clk_T8Y5__R5_CB ( T8Y5__R5_CB X ) ( T8Y5__R0_DFR CLK ) ... ( $flatten\A.\counter_inst.$auto$ff.cc:337:slice$500 CLK ) ... ( T8Y5__R10_DFR CLK ) + USE CLOCK ;
- tie_hi_T7Y7__R0_CB1R ( T7Y7__R0_CB1R HI ) ( T7Y7__R0_DFR SET_B ) ( T7Y7__R0_N2L_0 B ) ;
- tie_lo_T2Y2__R0_CB1R ( T2Y2__R0_CB1R LO ) ( T2Y2__R0_N2L_0 B ) ... ;
```

`sasic draw --clock` draws the part of the tree the clock runs in, and the rest of it fainter.

**No other tree.** `sasic clock` takes `--tree fabric` or `--tree built` (in SiPath the parameter `tree` of
`sasic_clock`). `built` builds a tree for the design as on the other tiles, on the fabric's clock buffers, and
leaves the fabric's gates unused, their inputs held low. It is for a tile whose `clock_tree` has no `loads`.
On `nand2h_11x66` the flip-flops are wired to the fabric's tree, and `--tree built` is refused:

```
sasic: fabric/nand2h_11x66.yaml wires the clock inputs of its flip-flops to its own clock tree (clock_tree.loads): no other tree can be built for a design
```

`--tree fabric` on a tile without a tree of its own is an error too. What the fabric's tree costs a small
design was measured on the tile before its flip-flops were wired, when both trees could be had for one
placement of arith on 10 × 10 tiles (global-route estimates, typical corner):

| | The fabric's tree | A tree built for the design |
|---|---:|---:|
| Clock buffers the clock runs through | 9 of 124, and 5 of 104 gates | 1 |
| Clock latency (ns) | 1.270 – 1.307 | 0.185 |
| Skew (ps) | 37 | 0.5 |
| Clock network at 50 MHz (mW) | 0.113 | 0.009 |
| Hold slack as placed (ns) | 0.218 | 0.360 |
| Routed wire (mm), violations | 58.4, none | 54.1, none |

**Measured.** OpenROAD, typical corner, a 20 ns clock propagated through the tree, wire resistance and
capacitance extracted with OpenRCX after the detailed route; `nand2h_11x66` with power rings, repair and ties
in, the tree's wires routed once (below). Each row is a run of the flow in SiPath (section 5.4) to a detailed
route with no violation; the last is a netlist of 8,192 flip-flops, which puts one on every flip-flop of the
fabric. Power is OpenSTA's, at 50 MHz with the inputs switching in one cycle of ten: the clock network is the
tree's buffers and gates, the flip-flops are a group of their own.

| Design | Fabric | Flip-flops | Tiles with the clock | Blocks | Flip-flops clocked | Clock latency (ns) | Skew (ps) | Clock network (mW) | Flip-flops (mW) | Design (mW) |
|--------|--------|-----------:|---------------------:|-------:|-------------------:|-------------------:|----------:|-------------------:|----------------:|------------:|
| arith  | 10 × 10 |    11 |     4 of 100   | 1 of 4   |    32 | 1.259 – 1.261 |  2.8 |  0.116 |  0.088 |  0.267 |
| 6502   | 16 × 16 |   143 |    63 of 256   | 4 of 4   |   504 | 1.631 – 1.712 | 81.5 |  1.24  |  1.32  |  3.15  |
| arith  | 32 × 32 |    11 |     7 of 1,024 | 1 of 16  |    56 | 2.470 – 2.478 |  8.3 |  0.404 |  0.153 |  0.722 |
| 8,192 flip-flops | 32 × 32 | 8,192 | 1,024 of 1,024 | 16 of 16 | 8,192 | 2.530 – 2.571 | 41.3 | 10.5 | 20.9 | 31.6 |

No pin of the tree is over its limit of slew or capacitance in any row, and the slowest edge on a net of the
tree is 0.25 ns. Estimated from the placement instead of extracted wires, the latency of the last row is
2.4886 to 2.4888 ns: the tree is balanced by construction to 0.2 ps, and the skew measured is what the routing
of its wires adds.

*Wired against not wired.* The same four runs on the tile as it was before `loads`, when a leaf buffer drove
the design's flip-flops of its tile and that net was routed with the design; the tree's other wires were
routed once in both.

| | arith, 10 × 10 | 6502, 16 × 16 | arith, 32 × 32 | 8,192 flip-flops |
|---|---:|---:|---:|---:|
| Skew at the flip-flops (ps), not wired | 40.6 | 108.8 | 42.3 | 46.3 |
| wired | 2.8 | 81.5 | 8.3 | 41.3 |
| Spread at the leaf buffers' inputs (ps), not wired | 2.3 | 88.0 | 8.3 | 43.5 |
| wired | 1.3 | 72.5 | 5.8 | 38.1 |
| Clock latency (ns), not wired | 1.177 – 1.218 | 1.544 – 1.653 | 2.323 – 2.365 | 2.537 – 2.584 |
| wired | 1.259 – 1.261 | 1.631 – 1.712 | 2.470 – 2.478 | 2.530 – 2.571 |
| Flip-flops clocked, not wired | 11 | 143 | 11 | 8,192 |
| wired | 32 | 504 | 56 | 8,192 |
| Clock network (mW), not wired | 0.103 | 1.05 | 0.369 | 10.5 |
| wired | 0.116 | 1.24 | 0.404 | 10.5 |
| Flip-flops (mW), not wired | 0.036 | 0.42 | 0.041 | 20.9 |
| wired | 0.088 | 1.32 | 0.153 | 20.9 |
| Design (mW), not wired | 0.202 | 2.06 | 0.578 | 31.6 |
| wired | 0.267 | 3.15 | 0.722 | 31.6 |
| Open inputs tied, not wired | 18,087 | 42,709 | 193,047 | 169,061 |
| wired | 17,298 | 40,797 | 184,864 | 169,061 |

- **Skew.** Not wired, a leaf buffer drove one flip-flop in one tile and six in the next, and the skew at the
  flip-flops was mostly the difference between such loads: 40.6 ps in arith, with 2.3 ps between the leaf
  buffers' inputs. Wired, every leaf buffer drives the same eight over the same metal, and what is left is the
  trunk's: 2.8 ps. The 6502's clock runs in 63 tiles across the fabric, the trunk's own spread is 72.5 ps, and
  wiring the flip-flops takes the skew from 108.8 to 81.5 ps and no further.
- **Power.** In a tile the clock runs in, all eight flip-flops are clocked. The 6502 uses 143 flip-flops and
  clocks 504; the 361 it does not use are held in reset and switch nothing but their clock inputs, and take
  0.9 mW between them, which with 0.2 mW more in the clock network is half again the design's power (2.06 to
  3.15 mW). A design that fills its tiles pays nothing: the last column is the same on both.
- **Latency** is 0.04 to 0.15 ns more for the three designs that do not fill the fabric. Most of it is before
  the leaf buffers: at their inputs arith on 32 × 32 tiles is 0.095 ns later than it was. The tree was routed
  again with the leaf nets, whose metal is now beside the trunk's in every tile whatever the design; the
  cause was not looked into further.

**What each tree allows.** A design chooses between the two by the tile it goes on:

| | A tree built for the design | The fabric's tree |
|---|---|---|
| Tiles | `nand2_11x66`, `nand2b_11x66`, `nand2s_11x66`, `fabric_11x66` | `nand2h_11x66` |
| A flip-flop clocked by anything but the clock pin: a divided or gated clock, another input | Yes. That net is one of the design's signals and has no tree | No: `sasic clock` refuses the design |
| The clock on an input that is not a flip-flop's clock input | Yes. The cell is one more load of the tree | No: refused |
| More than one clock pin | No: the fabric has one, `clk` | No |
| `--fanout` | Shapes the tree | No effect |
| `--max-skew`, `--max-latency` | The tree is reworked to meet them, and a limit still missed is a warning | A limit missed is a warning. The tree does not change |
| What a design decides | The whole tree: its buffers, what each drives, its wires | Which gates are open |
| Clock buffers the tree is made of | As many as the design's loads need: 1 for arith, 9 for the 6502 | The same in every design: 124, and 104 gates, on 10 × 10 tiles |
| Where the clock does not switch | Everywhere but in the tree's own buffers and nets. Every other clock buffer has its input tied | Behind a shut gate: a tile with no flip-flop of the design, a block with no such tile. The tree before the block gates always switches |
| A flip-flop the design does not use | Not clocked: its clock input is tied | Clocked when its tile has a flip-flop the design uses |
| The tree's wires | Routed with the design, and different in each | Routed once and the same in every design (below) |
| A design with nothing on the clock | No tree | The whole tree, every gate shut |

The two refusals come with `loads`, which wires the flip-flops to the tree. A tile with a `clock_tree` and no
`loads` (there is none in `fabric/`) takes either tree, and a design on it can do both. What the fabric's tree
costs in latency, power and hold margin is in the tables around this one.

**Against a tree built for the design.** The 6502 on 16 × 16 tiles, the same seed, on both tiles:

| | `nand2_11x66`, a tree for the design | `nand2h_11x66`, the fabric's tree |
|---|---:|---:|
| Clock buffers the clock runs through | 9, in 1 level | 107 of 344, and 67 of 260 gates |
| Flip-flops clocked | 143 | 504 |
| Clock latency (ns) | 0.218 – 0.290 | 1.631 – 1.712 |
| Skew (ps) | 71 | 82 |
| Clock network at 50 MHz (mW) | 0.12 | 1.24 |
| Hold slack as placed (ns) | 0.413 | −0.673, at 11 endpoints |
| Hold slack after `sasic hold` (ns) | nothing to pad | 0.123, with 34 buffers |
| Setup slack (ns) | 7.93 | 7.31 |
| Routed wire (mm), violations | 198.3, none | 226.9 with the tree's 30.2, none |

The slacks are SiPath's, as in section 5.4. The latency, skew and power of the left column are from a global
route's estimate of the wires, those of the right column from extracted wires as in the table before.

The fabric's tree costs a design latency and power, and does not give this one less skew: the clock crosses
the whole fabric whatever the design, the part of the tree before the block gates always runs, and every
flip-flop of a tile the clock runs in is clocked. What it gives is a tree, wires included, that does not
depend on the design.

**What follows from the latency.** The clock reaches the flip-flops 1.3 to 2.6 ns after it reaches the pin,
and an input that changes soon after the clock edge at the pins then fails hold at the flip-flop it feeds. With
2 ns of input delay, arith on 32 × 32 tiles has 22 such endpoints, at up to −1.67 ns. `sasic hold` pads them
(section 4.11): with `--max-buffers 12` (`max_buffers: 12` on `sasic_hold`) all 22 are padded, with 261
buffers, the worst hold slack is 0.66 ns, and the route ends with no violations. (Eight buffers an endpoint
at most, the default, left three of them at up to −0.10 ns on the tile before its flip-flops were wired.) A design on this fabric should expect to pad its
inputs, or be given input delays that allow for the latency.

**The tree's wires, routed once.** The tree's cells and connections are the fabric's. Its wires are too, once
they are routed for the fabric with no design on it and kept. The nets kept are the ones no design changes: the
net of the clock pin, and the net from every buffer and every gate of the tree to what it drives, down to the
clock inputs of the eight flip-flops of each tile. That is one net for the pin and one for each buffer and
gate: 229 on 10 × 10 tiles, 605 on 16 × 16 and 2,418 on 32 × 32. (On a tile without `loads` a leaf buffer
drives what the design has on the clock in its tile, its net is routed with the design, and the tree has one
net fewer a tile.) What a gate's enable is tied to is the design's choice, so the tie nets are routed with the
design, and they are the only part of the clock that is.

```bash
# 1. the fabric with the nets of its clock tree and every input tied, and its netlist: what a router is given
sasic fabric fabric/nand2h_11x66.yaml --cols 10 --rows 10 --rings --tree --verilog output/tree.v -o output/tree.def

# 2. route it (OpenROAD: global_route, detailed_route, write_def output/tree.routed.def)

# 3. the tree's wires out of the routed DEF, as a DEF of those nets alone: this file is kept with the fabric
sasic tree fabric/nand2h_11x66.yaml --cols 10 --rows 10 --rings output/tree.routed.def -o output/tree.wires.def

# 4. every design on that fabric has them
sasic def fabric/nand2h_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
    --clock output/arith.clock.json --repair output/arith.repair.json --tie \
    --tree-wires output/tree.wires.def -o output/arith.def

# 5. and once the design is routed: does it still have the fabric's wires?
sasic tree fabric/nand2h_11x66.yaml --cols 10 --rows 10 --rings output/arith.routed.def \
    --same-as output/tree.wires.def
```

```
nand2h_11x66_10x10: 10 x 10 tiles, ..., a clock tree of 124 buffers and 104 gates on 229 nets, every input tied -> output/tree.def, its netlist -> output/tree.v
nand2h_11x66_10x10: the 229 nets of its clock tree as output/tree.routed.def has them routed, 11688.1 um of wire, 2732 vias -> output/tree.wires.def
sasic_top on nand2h_11x66_10x10: 14500 cells, 546 of them the design's, the fabric's clock tree running in 4 of its 100 tiles (124 clock buffers, 104 gates), the wires of the fabric's clock tree on 229 nets (11688.1 um of wire, 2732 vias), 17298 open inputs tied, ... -> output/arith.def
nand2h_11x66_10x10: the 229 nets of its clock tree as output/arith.routed.def has them routed, 11688.1 um of wire, 2732 vias, the same metal as in output/tree.wires.def
```

In the design's DEF the tree's nets come with their wires, marked `FIXED`, the word a DEF has for wires a
router is to leave alone:

```
- clk_T7Y7__R0_N2L_0 ( T7Y7__R0_N2L_0 Y ) ( T7Y7__R0_CB A ) + USE CLOCK
  + FIXED met1 ( 222410 219470 ) ( 226550 * )
    NEW li1 ( 222410 219470 ) L1M1_PR_MR
    NEW li1 ( 226550 219470 ) L1M1_PR_MR ;
```

- **The fabric is routed tied.** Step 1 ties every input as a design's DEF does, with each gate held shut,
  though only the tree's wires are kept. Routed on a fabric with nothing tied (`--no-tie`), the wire from a
  gate's output took the way the tie cell's wire needs to the same gate's enable, and the route of arith on
  10 × 10 tiles was then left with 38 violations it could not remove, nearly all of them such shorts; on the
  tied fabric it ends with none.
- **The file** is a DEF: the fabric's name, units and die, and the tree's nets with their wires. A net is known
  by what it joins and not by its name, so a design whose clock is called something else gets the same wires.
  `sasic tree`, `sasic def` and `sasic fabric --tree-wires` refuse a file whose die or units are another
  fabric's, one in which a net of the tree is missing, joins something else or has no wires, and one with a
  via that is not the technology's.
- **A design** on a routed fabric has all of the tree's nets, with or without flip-flops: the metal is there
  whatever is on the fabric, and a design with nothing on the clock has every gate held shut. A design whose
  clock does not go through the fabric's tree (no `--clock`, or a tree from `--tree built` on a tile without
  `loads`) is refused with `--tree-wires`.
- **The names.** A flip-flop a design uses goes by the design's name in its DEF, and by the fabric cell's in
  the fabric's file. A net of the tree is the same net when it joins the same pins of the same fabric cells:
  `sasic def` knows them by the placement, and `sasic tree` reading a routed design by where each cell is.
- **The check** (step 5) compares metal and not text: a router may cut a wire into pieces or write its paths
  in another order. It names the first net whose wires, vias or patches are not the fabric's.
- **The picture.** `sasic draw --tree-wires` draws the tree as it is routed in place of straight lines from
  cell to cell, the part the clock runs in over the rest.

In SiPath the three steps `sasic_tree`, `sasic_load` and `sasic_route` do steps 1 to 3
(`examples/sipath/tree.yaml`), and a design file that names the wires under `extensions.sasic.tree_wires` gets
steps 4 and 5 in every run (section 5.4).

*Measured*: the tree alone, routed on the tied fabric with power rings, OpenROAD as in section 5.4. The
second line of each size is the tree of the tile before `loads`, which ended at the leaf buffers' inputs.

| Fabric | Nets of the tree | Wire (mm) | Vias | Violations | Nets with an antenna violation | The whole run (s) |
|--------|-----------------:|----------:|-----:|-----------:|-------------------------------:|------------------:|
| 10 × 10 |   229 |  11.69 |  2,732 | 0 |  0 |  78 |
| to the leaf buffers | 129 |  5.00 |    806 | 0 |  0 |  24 |
| 16 × 16 |   605 |  30.22 |  7,073 | 0 |  2 |  89 |
| to the leaf buffers | 349 | 13.13 |  2,141 | 0 |  2 |  31 |
| 32 × 32 | 2,418 | 121.63 | 28,445 | 0 | 12 | 287 |
| to the leaf buffers | 1,394 | 53.35 | 8,764 | 0 | 12 | 110 |

The leaf nets more than double the tree's wire and triple its vias: eight clock inputs in each of the tiles,
on metal 1 and metal 2. The times of the wired trees were taken on a machine that was doing other work, and
are upper bounds.

Designs on those fabrics, each routed to no violation with every net of the tree on the fabric's metal
afterwards. These are the runs of the table of measurements above. The wire is what the router drew for the
design; the tree's is beside it in the same layout.

| Design | Fabric | Violations | Tree nets on the fabric's metal | Wire routed with the design (mm) | Antenna violations, and those on the tree | The route step (s) |
|--------|--------|-----------:|--------------------------------:|---------------------------------:|------------------------------------------:|-------------------:|
| arith | 10 × 10 | 0 | 229 of 229 | 53.2 | 1, 0 | 21 |
| 6502 | 16 × 16 | 0 | 605 of 605 | 196.7 | 6, 2 | 67 |
| arith | 32 × 32 | 0 | 2,418 of 2,418 | 441.9 | 18, 12 | 151 |
| 8,192 flip-flops | 32 × 32 | 0 | 2,418 of 2,418 | 651.4 | 30, 12 | 174 |

With the leaves routed with each design the same four took 22, 52, 113 and 118 s, on a quieter machine. The
design of 8,192 flip-flops has 69 mm less wire of its own than it had: its 1,024 leaf nets are the fabric's.

The antenna violations on the tree are the same nets in every design of a fabric: the two of 16 × 16 tiles in
the tree alone and under the 6502, the twelve of 32 × 32 in the tree alone and under both designs. They are
all on the trunk, none on a leaf net, and they are the fabric's, to be repaired once.

Routing the tree once does not by itself make the clock better or worse: with the leaves left to the design,
the skew of the four was 40.6, 108.8, 42.3 and 46.3 ps, and with the whole tree routed with the 6502 it was
119.3 ps. What it changes is whose the wires are; what brought the skew down in the tables above is that the
leaves are the fabric's too, and alike in every tile.

**The same metal is not the same delay.** In arith on 32 × 32 tiles the clock is at the leaf buffers of its
seven tiles after 2.309 to 2.315 ns. In the design of 8,192 flip-flops it is at the same seven after 2.376 to
2.381 ns, 0.067 ns later, over the same wires. The extracted capacitance of the tree's nets is 17.24 pF under
arith and 17.90 pF under the flip-flops: a design's own wires run next to the tree's, and the more of them
there are, the more capacitance the tree's wires see. The tree's resistance, its shape and its antenna
violations are the fabric's; its latency moves by some 3 % with what is routed around it. Before the leaf
nets were the fabric's the same two designs were 0.17 ns and 7 % apart.

**Not done.**

- Every flip-flop of a tile the clock runs in is clocked, used or not, and a tile's gate is the finest there
  is. A design that uses one flip-flop of a tile pays for eight clock inputs: the 6502 for 504 where it uses
  143. Less would take a gate at each flip-flop, which is another tile.
- A flip-flop cannot be clocked by anything but the clock pin: no divided or gated clock of the design's own,
  and no second clock. Such a design goes on `nand2_11x66`.
- Nothing keeps a design's wires away from the tree's, so the latency depends on the design as measured above.
  Wider spacing for the tree's nets, or shields, would be drawn once with the tree.
- The antenna violations on the tree's nets are not repaired: a fixed fabric has no diode to add. They are
  now the same nets in every design, so one repair of the tree's wires would serve them all.
- The tree is routed with every gate's enable tied low and every flip-flop unused. A design ties some
  enables high, from the other output of the same tie cell, and brings its own wires to the flip-flops it
  uses, past the leaf nets on metal 1 and metal 2; the four designs above routed with no violation, and
  nothing proves every design will.
- The wires are OpenROAD's for one fabric size; another size, or another margin, is another fabric and is
  routed again. The figures are for the typical corner, without on-chip variation.

### 4.9 Fanout Repair

A driver with too many loads switches slowly: the transition at its output misses the library's slew limit, and
the paths through it lose time. `sasic repair` cuts such a net into a tree of the fabric's spare buffers:

```bash
sasic repair fabric/nand2_11x66.yaml designs/synth/6502_nand2_11x66_mapped.json output/6502.place.json \
    -o output/6502.repair.json [--max-fanout 16] [--pin-load 1]
```

```
sasic_top on nand2_11x66_10x10: 22 nets over the fanout limit of 16, 19 repeated through 40 of the 447 free buffers, 3 constants left to sasic def --tie -> output/6502.repair.json
```

**Which nets.** Those with more loads than `--max-fanout` (16 by default), or than the `max_fanout` of the
driver's cell type in the tile file when that is lower: a flip-flop (`dfbbp_1`) drives 8 at most. The clock is
the clock tree's. A net a tie cell holds never switches and is left to tie-off, which spreads its loads over
the tie cells of their own tiles (section 4.10).

**Output pins.** A pin among a net's loads counts as `--pin-load` loads: 1 by default, a load like a cell's
input. What a pin drives outside the fabric can be much heavier. SiPath loads every output of a macro with the
input of a 16x inverter, 33 fF, which is about eight inputs of the fabric's gates; with `--pin-load 8` a
flip-flop, which drives 8 at most, is over its limit with a pin and one gate. A net that is within its limit
by the number of its loads and over it by what its pins weigh is not cut into a tree: each of its pins gets a
buffer of its own, the free one nearest the driver, and the driver has the buffer's input in the pin's place.
The length of the wire is not looked at.

On arith on 10 × 10 tiles, routed and extracted in SiPath, four flip-flops that each drove a pin and one to
three gates over a long wire had transitions of 0.86 to 1.01 ns, against a limit of 0.75 ns. With a pin counted
as 8 loads each of the eight flip-flops that drive a pin has a buffer in front of the pin, and SiPath's report
after extraction lists no transition over the limit.

**The buffers.** The cells of the type marked `buffer: true` in the tile file (`buf_2`, five a tile) that the
placement did not use. The loads of a net are grouped by where they are, and each group's buffer goes to a free
buffer cell near it, by the same grouping and assignment that builds the clock tree. The driver then drives the
buffers, or a second level of buffers when there are more groups than it may drive; every load ends up behind
the same number of buffers.

**When buffers run out.** The widest nets are repaired first. A net that needs more buffers than are free is
left as it is and named in a warning; so is a net nothing drives.

**The file.** For each net that was cut, its pieces: the first keeps the net's name and starts at its driver,
the others are named after the net and their buffer's fabric cell. A term is `[cell, pin]`, or `[null, port]`.
A netlist calls the net on a pin by the pin's name, so for a net named after an output pin that is now behind
a buffer the DEF and the netlist exchange two names: the buffer's net has the pin's, and the driver's net the
one the file gives the buffer's.
The Z80's reset, 137 loads through nine buffers:

```json
{
 "design": "sasic_top",
 "max_fanout": 16,
 "pin_load": 1,
 "nets": {
  "rst_n": {
   "rst_n": [[null, "rst_n"], ["T2Y6__R4_B2R", "A"], ["T5Y4__R4_B2R", "A"], "..."],
   "rst_n_T2Y6__R4_B2R": [["T2Y6__R4_B2R", "X"], ["$flatten\\CPU.\\uc.$auto$ff.cc:337:slice$184574", "RESET_B"], "..."],
   "...": []
  }
 }
}
```

The netlist and the placement stay as they are: a buffer keeps its fabric cell's name, and `sasic def --repair`
writes the pieces in place of the net. `sasic def` refuses a repair that is not one of this design as placed:
pieces that do not join exactly what the net joined, a buffer that is not a free buffer cell, a piece with no
driver or over the limit.

**Measured.** OpenROAD timing analysis as in 4.8 (clock propagated, 20 ns clock, typical corner), the same
placement, clock tree and ties before and after `--repair`:

| Design | Fabric | Nets repeated | Buffers | Slew violations | Capacitance violations | Worst setup slack (ns) |
|--------|--------|--------------:|--------:|----------------:|-----------------------:|-----------------------:|
| 6502   | 10 × 10 | 19 |  40 |   0 → 0 | 0 → 0 | 12.97 → 13.23 |
| z80    | 20 × 20 | 47 | 122 | 446 → 0 | 6 → 0 |  2.60 → 6.60 |

The 6502 has no violation to begin with on this placement: its widest nets stay within the library's limits,
and the repair gains it a quarter of a nanosecond. `arith` has no net over the limit but two constants.

### 4.10 Tie-off

An input that nothing drives has no defined voltage. Its cell can then draw current through both its
transistors, and its output is unknown. On a fabric most cells are spare, so most inputs are open: 18,314 for
`arith` on 10 × 10 tiles, 13,379 for the 6502. `sasic def --tie` puts every one of them on a tie net:

```
- tie_hi_T0Y0__R0_CB1R ( T0Y0__R0_CB1R HI ) ( T0Y0__R0_DFR SET_B ) ( T0Y0__R0_CB A ) ;
- tie_lo_T0Y0__R0_CB1R ( T0Y0__R0_CB1R LO ) ( T0Y0__R0_I2L A ) ( T0Y0__R0_N2L_3 A ) ( T0Y0__R0_N2L_3 B ) ... ;
```

**Which inputs.** Every input pin (`pins` in the tile file) of every cell of the fabric that is on no net once
the clock tree and the repair are in: spare cells, clock buffers and buffers left unused, and any input of the
design's own cells that the netlist leaves open.

**The level.** `lo`, unless the cell type's `tie_off` says `hi`. The tile files give the level each cell leaks
least at when hot: inputs low for `nand2`, `nand3`, `inv` and `and2`, high for `nor2`, `buf_2` and `clkbuf_4`;
an unused flip-flop is held in reset (`RESET_B` low, and `SET_B` high where it has one) with its clock and data low.
On `nand2h_11x66` no clock input is open: each is on its tile's leaf buffer (section 4.8), so `arith` on 10 × 10
tiles has 17,298 inputs to tie there, the 789 clock inputs of the flip-flops it does not use not among them.

**The tie cells.** The cell types with a `hi` or a `lo` pin (`conb_1`, eleven a tile in every tile). No tie
wire leaves its tile. Within a tile each input goes to the nearest tie output with room, 32 inputs an output,
so each tie cell collects the inputs around it. An output nothing uses yet is taken before one the design
already uses for a constant of its own; that net then takes the spare inputs at its end.

**The design's own constants.** Synthesis gives a design one tie cell for all its ones and one for all its
zeros, so a constant net can run all over the fabric: in the 6502 one tie cell holds 280 inputs. With `--tie`
every load of such a net that sits in another tile than its tie cell is taken off it and held, at the same
level, by a tie cell of its own tile. The design's tie cell keeps the loads in its own tile and the ports it
drives. The 6502 has 352 such loads and `arith` 70; afterwards no tie net of either leaves its tile and none
has more than 32 loads. The logic is the same; which tie cell holds an input is not what the netlist says.

**When it cannot be done.** A tile whose tie cells cannot hold its open inputs is an error and no DEF is
written. The tiles in `fabric/` have enough for a tile with nothing placed on it.

**Measured.** In the same analysis, the inputs OpenROAD reports as unconnected go from 13,379 to 0 for the 6502
and from 56,525 to 0 for the Z80, and the timing figures do not change.

Holding the design's constants in their own tiles shortens the 6502's wires a little: OpenROAD's global route
is 203.5 mm long, against 207.3 mm with each constant on one net, and timing is the same.

With clock tree, repair and ties together, the designs go through OpenROAD's global and detailed routing;
section 5.3 has the figures.

### 4.11 Hold Padding

A flip-flop fails hold when its data input changes too soon after the clock edge: the new value overtakes the
old one before it is captured. It happens on short paths, one flip-flop straight into the next, when the clock
reaches the second later than the first. The cure is delay on the data path, and on a fabric delay is a spare
buffer.

Whether an endpoint fails is for a timer to say, with the clock tree and the wires in; `sasic` has no timer.
`sasic hold` takes the timer's answer, an endpoint and its hold slack in ns to a line, and writes a padding:

```bash
sasic hold fabric/nand2_11x66.yaml designs/synth/6502_nand2_11x66_mapped.json output/6502.place.json sta.log \
    --repair output/6502.repair.json -o output/6502.hold.json
```

```
sasic_top on nand2_11x66_10x10: 73 endpoints with hold slack under 0 ns, 73 padded with 73 of the 407 free buffers -> output/6502.hold.json
```

`sasic def --hold output/6502.hold.json` then writes each padded endpoint behind its buffers. For a flip-flop
`ff3` whose `D` was on net `n42`, padded with one buffer:

```
- n42 ( u7 Y ) ( u9 A ) ( T3Y8__R6_B2R A ) ;
- n42_T3Y8__R6_B2R ( T3Y8__R6_B2R X ) ( ff3 D ) ;
```

**The slacks.** Any text with `ENDPOINT SLACK` lines will do. A log is read as it is when it has lines of the
form `@@ hold_violation ENDPOINT SLACK`, and then only those count. OpenROAD names instances without the
backslashes Yosys gives them, so names are compared without backslashes.

**How many buffers.** Enough to bring the endpoint up to `--margin` (0 ns by default) at `--per-buffer` ns each
(0.1 by default, about what a `buf_2` and a short wire add at the typical corner), and `--max-buffers` at most
(8).

**Which buffers.** The free buffer cells nearest the endpoint, the worst endpoint choosing first. The buffers of
a repair are not free, which is why `sasic hold` takes `--repair`. Only the endpoint is moved behind the
buffers; its net's other loads see what they saw, so setup elsewhere is not touched.

**What is left.** An endpoint that is not a driven input of one of the design's cells, one on the clock, and
one no buffer is free for are named in a warning and left.

**A second pass.** A buffer's delay is an estimate, so the padded DEF is timed again. If endpoints still fail,
`sasic hold --add output/6502.hold.json` with the new slacks puts more buffers on top of the ones the file has.

**Measured.** At the typical corner none of the three designs fails hold (the 6502 has 0.66 ns to spare), so
the 6502 was timed with 0.75 ns of extra hold uncertainty: 73 endpoints fail, the worst by 0.095 ns. One pass
puts 73 buffers in front of them; timed again with the same uncertainty no endpoint fails (the worst has
0.003 ns), and setup slack is 13.230 ns before and after. That margin is thin: a padding sized with
`--margin 0.05` would have used two buffers on the worst endpoints. The padded design goes through global and
detailed routing with no violations.

---

## Phase 5: Verification & Export

### 5.1 Pin Checks

There is nothing to run: `sasic fabric` only writes a fabric whose pins are each on a routing track of their
layer, each on a track of their own, with their shapes inside the die (see 1.3). The pins of a placed design
are the fabric's, unchanged.

### 5.2 Placement Visualization

`sasic draw` writes a picture of the placed design as an SVG, which any browser opens:

```bash
sasic draw fabric/nand2_11x66.yaml designs/synth/6502_nand2_11x66_mapped.json output/6502.place.json \
    --clock output/6502.clock.json --repair output/6502.repair.json -o output/6502.svg
```

![The 6502 placed on a 10 by 10 fabric, with its clock tree](placement_6502.svg)

Each tile is a grey field, and the cells the design is on stand out on it; the cells left free are not drawn one
by one. With `--clock` the clock tree is drawn as a line from each driver to what it drives, with its buffers;
`--repair` and `--hold` add the buffers each took. The pins the design uses are marked on the edge of the die.
Pointing at a cell or a pin shows its name, and the legend counts what is drawn. `make place` draws the
picture as `output/<design>.svg`.

What to look for: cells of one design far from the rest (a type the nearby tiles ran out of, or a buffer that
sits by the pin it drives), tiles that are full while their neighbours are empty, and clock buffers far from
the flip-flops they drive.

The placed DEF is an ordinary one too: OpenROAD and KLayout read it once the technology and cell LEFs are
loaded.

### 5.3 Timing, Routing and DRC

`sasic` stops at the placed DEF. It has no timer and no router: those are OpenROAD's, and the layout check is
KLayout's. The DEF is written for them: every cell `FIXED`, the pins on routing tracks, the supply nets as
`SPECIALNETS` with the grid's shapes, and the signal nets in `NETS`.

- **Timing.** Read the technology and cell LEFs, the Liberty file, the DEF and an SDC file, propagate the clock
  (the DEF has the clock tree when written with `--clock`), estimate the wires from the placement
  (`estimate_parasitics -placement`) and report. The endpoints that fail hold, if any, go to `sasic hold`
  (section 4.11).
- **Routing.** `global_route`, then `detailed_route`, on the same DEF, with signals on metal 1 to metal 5 and
  the clock on metal 3 to metal 5. Nothing is placed or legalized: the cells are where the fabric has them.
  The global router is given 80 % of each layer's tracks (`set_global_routing_layer_adjustment met1-met5
  0.2`); one row of the table below gives it 70 % of metal 1.
- **DRC and GDS.** The routed DEF with the cell GDS files gives the layout; KLayout's `sky130hd` deck checks
  it.

*Measured*, with the `sky130hd` platform files of the OpenROAD flow scripts, a 20 ns clock, 2 ns of input and
output delay, the typical corner, and each DEF written with `--clock`, `--repair` and `--tie` on a fabric with
power rings:

| Design | Tile | Fabric | Setup slack (ns) | Hold slack (ns) | Violations after detailed routing | KLayout metal DRC |
|--------|------|--------|-----------------:|----------------:|----------------------------------:|------------------:|
| arith | `nand2_11x66` | 10 × 10 | 13.85 | 0.57 | 0 | 0 |
| arith | `fabric_11x66` | 10 × 10 | 13.91 | 0.57 | 0 | 0 |
| 6502 | `nand2_11x66` | 10 × 10 | 13.23 | 0.66 | 0 | 0 |
| 6502, 253 inverters on stand-ins | `nand2_11x66` | 7 × 7 | 13.30 | 0.66 | 0 | 0 |
| 6502, 93 inverters on stand-ins | `nand2b_11x66` | 6 × 6 | 13.29 | 0.52 | 0 | 0 |
| z80 | `nand2_11x66` | 20 × 20 | 6.60 | 0.66 | 0 | 0 |
| z80 | `nand2_11x66` | 16 × 16 | 6.82 | 0.66 | 110 | 16 |
| z80, routed with 70 % of metal 1 | `nand2_11x66` | 16 × 16 | 6.82 | 0.66 | 0 | 0 |
| z80, placed with `--seed 2` | `nand2b_11x66` | 16 × 16 | 5.65 | 0.50 | 116 | 26 |

**The Z80 and the router.** Its global route completes with no congestion on 20 × 20 tiles of `nand2_11x66`
(1,150.3 mm of wire, 43 % of the routing resources) and on 16 × 16 (1,078.2 mm, 64 %). On 16 × 16 tiles of
`nand2b_11x66` it is at the router's limit: the placement of the default seed fails for congestion with 70 %
of the resources in use, and those of `--seed 2` and `--seed 3` complete with 67 % (1,138.6 mm and 1,125.8 mm),
which is why the row above is seed 2. On `nand2_11x66` seeds 2 and 3 complete as the default does, with 63
and 64 %. On `nand2b_11x66` the route also completes on 17 × 17 and 18 × 18 tiles, with 66 % and 60 %, and
fails on 15 × 15 and 13 × 13, with 77 % and 86 %, though the cells fit 12 × 12.

The seed moves the Z80's timing as well: over the three seeds the setup slack on 16 × 16 tiles is 6.08 to
6.82 ns on `nand2_11x66` and 5.65 to 6.22 ns on `nand2b_11x66`.

Detailed routing of the 20 × 20 fabric ends with no violations after 26 passes: 1 h 11 min on eight threads
in an emulated container.

**16 × 16 tiles and the tie wires.** On 16 × 16 tiles of `nand2_11x66` the same settings leave 110 violations
after all 65 of the router's passes, 11 h 14 min on five threads: shorts and spacings, all but two on metal 1
and metal 2, in the tiles at the middle of the fabric, 16 of them in KLayout's count. The placement written without
`--tie` routes with no violations in 33 passes and 32 min, so the tie wires are what the router cannot fit.
Each row has one tie cell, a spare cell's tie wire runs along the row on metal 1, and where the tiles are
full it meets the signal wires on the tracks the pins are reached from; the `RESET_B` pin of a spare
flip-flop can be reached at one point only, and 1,888 of the 2,048 flip-flops are spare.

Giving the global router 70 % of metal 1 in place of 80 %, with the other layers as they were, is enough:
the global route is 1,125.9 mm with 70 % of the resources in use, the detailed route has 4 mm less wire on
metal 1 and 12 mm more on metal 3, and it ends with no violations after 54 passes, and none in KLayout:
1 h 32 min on sixteen threads with nothing else on the machine, 2 h 28 min on eight threads beside two
other routes, with the same count after every pass. Of the 1 h 32 min, 55 min are the six passes over the
router's stubborn tiles, which clear the last 17 violations, and the last of them takes 30 min for one.

The setting has little room. With 60 % of metal 1 the global route of this placement fails for congestion.
With 70 % it completes for `--seed 2` and fails for `--seed 3`, and on `nand2b_11x66` the seed-2 placement
fails with 70 % and with 75 %; that placement ends with 116 violations after 65 passes (17 h 40 min on five
threads) with the 80 % of the other rows, 26 of them in KLayout's count.

On 7 × 7 tiles, half the area of 10 × 10, the 6502's global route is 153.3 mm of wire against 203.5 mm; on
6 × 6 tiles of `nand2b_11x66` it is 134.9 mm, with 46 % of the routing resources in use. The hold slack is
lower on `nand2b_11x66` because its flip-flop is another cell.

None has a slew or a capacitance violation, and OpenROAD finds no unconnected input in any of them. The
timing is from placement-based wire estimates, before routing; the KLayout run is the metal and via rules
(the cells' own layers are the library's).

All of these, and the timing and routing figures of sections 1.5 and 4.8 to 4.11, are of the netlists
`tools/synth.py` writes now (section 3.1), placed with the default seed and effort except where a seed is
named.

### 5.4 Running the Flow in SiPath

[SiPath](https://github.com/shalan/sipath) runs a physical-design flow as a chain of steps. A step can be tried
with several sets of parameters; every attempt keeps its files, its log and its measurements, the best one is
handed on, and a run that stopped is picked up where it was. `sasic/sipath_plugin.py` makes steps of the
commands of Phase 4 and of the routing of section 5.3. It is the only file of the package that needs SiPath.

```bash
pip install -e ".[sipath]"        # sasic, and SiPath from its repository
python3 -m sipath plugins         # lists the sasic_ steps: an installed sasic registers them by itself
python3 -m sipath doctor          # is OpenROAD there (SiPath's tool image, or a native one), and the PDK
make synth
python3 -m sipath run examples/sipath/arith.yaml runs/arith
```

**The design file.** The fabric is not something a step chooses: it is given once, under `extensions.sasic`,
and every step reads it there. `examples/sipath/arith.yaml`:

```yaml
name: arith
top: sasic_top
pdk: sky130A
mode: macro
is_core: true                  # the fabric routes up to metal 5 and has its own power grid there
core_utilization: 0.5          # SiPath asks a soft macro for a floorplan; the fabric's DEF is the one read
netlist: ../../designs/synth/arith_nand2_11x66_mapped.v
sdc: sasic_top.sdc
clock_ports: [clk]
supply_names: {VDD: VPWR, VSS: VGND}   # the fabric's two supply nets, as the tile description names them

plugins: [sasic.sipath_plugin]
extensions:
  sasic:
    tile: fabric/nand2_11x66.yaml    # from the directory sipath runs in
    cols: 10
    rows: 10
    rings: true

flow:
- step: sasic_place
  variants: [{seed: 1}, {seed: 2}, {seed: 3}]   # the shortest wirelength goes on
  parallel: 3
- step: sasic_clock
- step: sasic_repair
- step: sasic_load
- step: sasic_hold
- step: sasic_load_padded
  fn: sasic_load
- step: sasic_route
  variants: [{}, {min_layer_adjustment: 0.3}]
- step: extract                      # SiPath's own steps from here on
- step: drc
- step: lvs
- step: antenna
  variants: [{require: []}]
- step: timing
  variants: [{fail_on_violation: false}]
```

`netlist` is the Verilog netlist synthesis writes next to the JSON one. `supply_names` gives SiPath's two
supplies, `VDD` and `VSS`, the names the tile description gives the fabric's (`power.nets`): SiPath's steps
after routing look the supplies up by these names, so a `sasic_` step stops on a design file that does not
name them as the fabric does, and says which line to add. `extensions.sasic` takes `tile`, `cols`,
`rows`, `margin_sites`, `margin_rows` and `rings` as `sasic place` does, `tie` and `power`, both on unless
set to `false`, as `sasic def` does, and `tree_wires`, the wires of the fabric's own clock tree (below). A flow that leaves a step out is refused before anything runs: `sasic_clock`
without a placement, `sasic_hold` without a load before it, `sasic_route` without a load.

**The steps.**

| Step | What it runs | Parameters | Attempt kept |
|------|--------------|------------|--------------|
| `sasic_place` | `sasic place` | `seed`, `effort`, `seconds` | shortest wirelength |
| `sasic_clock` | `sasic clock` | `fanout`, `max_skew`, `max_latency`, `buffer_delay`, `tree` | least skew, then least wire |
| `sasic_repair` | `sasic repair` | `max_fanout`, `pin_load` | fewest nets left over the limit, then fewest buffers |
| `sasic_load` | OpenROAD: reads the fabric, times it | `hold_margin` | - |
| `sasic_hold` | `sasic hold` | `per_buffer`, `margin`, `max_buffers` | fewest endpoints left, then fewest buffers |
| `sasic_route` | OpenROAD: global and detailed routing | `adjustment`, `min_layer_adjustment`, `detailed`, `iters`, `max_drc`, `max_antenna` | fewest violations, then setup slack |
| `sasic_tree` | `sasic fabric --tree`: the fabric with no design on it | - | - |

On a fabric with a clock tree of its own (section 4.8) `sasic_clock` builds nothing: it reports the tree
(`sasic_clock_buffers`, `sasic_clock_gates`, `sasic_clock_levels`), where the clock runs in it
(`sasic_clock_tiles_on`, `sasic_clock_blocks_on`, `sasic_clock_buffers_on`) and, of the flip-flops wired to
it, how many there are, how many the clock reaches and how many of those are the design's
(`sasic_clock_wired`, `sasic_clock_wired_on`, `sasic_clock_wired_used`). `tree: built` builds a tree for the
design instead, on a tile that does not wire its flip-flops to its tree; on `nand2h_11x66` it fails the step.

The lengths (`max_skew`, `max_latency`, `buffer_delay`) are in microns, the times in ns. The defaults are the
commands' own, but for the two limits on a driver's loads, `fanout` and `max_fanout`: with none given they are
the PDK's (`constraints.max_fanout` in SiPath's description of it: 10 on SKY130), and the commands' 16 where
that is more or the PDK has none. SiPath's timing check counts every driver's loads against the PDK's limit,
and a clock buffer with 11 flip-flops failed it. `pin_load` is 8 in `sasic_repair`, where the command has 1:
SiPath loads every output pin as section 4.9 says. Each parameter is described where its step is declared, in
`sasic/sipath_plugin.py`.

The four steps that run a `sasic` command need no OpenROAD. Each writes what its command writes (the placement,
the clock tree, the repair, the padding) and then the fabric as it stands, as `sasic def` would with what the
chain has so far: a DEF and its netlist (section 4.6). The netlist is what the next step is given.

`sasic_load` is where the fabric enters OpenROAD. SiPath has read the netlist and the constraints; the step
reads the DEF on top of it (`read_def -floorplan_initialize`), which gives the die, the rows, the tracks, the
pins and every cell's place. OpenROAD skips what such a DEF names and the netlist does not have, and a netlist
has no supply nets: the step makes the two first, so the supply pins, the grid's metal and every cell's supply
connection come in with the DEF. It then stops unless every cell is fixed and the grid is whole. With a clock
tree in the chain the clock is propagated from here on. The endpoints with less hold slack than `hold_margin`
are listed in `hold_slacks.txt`, which `sasic_hold` reads.

`sasic_hold` pads those endpoints and writes the fabric again, so a second load has to follow it. A step is
named once in a flow; the second load is the same step under another name, with `fn: sasic_load`.

`sasic_route` sets the routing layers (signals on metal 1 to metal 5, the clock from metal 3) and gives the
global router 80 % of each layer's tracks (`adjustment: 0.2`); `min_layer_adjustment: 0.3` is the row of
section 5.3 with 70 % of metal 1. A layer named under `layer_adjustments` in the design file keeps the value
given there. Then `global_route` and `detailed_route`, and nothing else: no timing repair, no legalization, no
antenna diodes and no fill, since each would add a cell or move one. A route with more violations than
`max_drc` (0) fails. Antenna violations are counted and limited only when `max_antenna` is set: a fixed fabric
has no diode to add.

**After the route.** To SiPath the routed fabric is a routed design, and its own steps take it as it is; none
of the five in the example is the plugin's.

- `extract` writes the wires' parasitics for every corner.
- `drc` streams the layout to GDS and runs KLayout with the PDK's rules on it.
- `lvs` compares the layout with the netlist.
- `antenna` is OpenROAD's antenna check as a check of its own. With `require: []` what it finds is reported and
  does not fail the run, for the reason `max_antenna` is unset: a fixed fabric has no diode to add.
- `timing` reads the parasitics into OpenSTA. It checks setup and hold in every corner, the PDK's limits on
  slew, fanout and capacitance, and that every net with loads has parasitics. With `fail_on_violation: false`
  a check that fails does not stop the step: the run ends with the failed checks named, and exits 1.

The steps of SiPath that change a layout are left out, since each adds cells or metal to a fabric that is
fixed: its timing and antenna repair, and its fill.

**The fabric's clock tree, routed once** (section 4.8). `examples/sipath/tree.yaml` is a flow with no design
in it: `sasic_tree`, `sasic_load` and `sasic_route`. `sasic_tree` takes the place of the four steps that put a
design on the fabric and writes the fabric with its tree's nets and every input tied; the route that follows
keeps the tree's wires in `tree_wires.def` (`sasic_tree_nets`, `sasic_tree_wire_mm`, `sasic_tree_vias`), and
the whole routed fabric in `tree_routed.def`. SiPath wants a netlist in every design file, and this one's is
`none.v`, a module of nothing.

```bash
python3 -m sipath run examples/sipath/tree.yaml runs/tree     # 78 s; 229 nets, 11.69 mm of wire, 2,732 vias
```

A design on the same fabric (the same tile, size and margin) names the file:

```yaml
extensions:
  sasic:
    tile: fabric/nand2h_11x66.yaml
    cols: 10
    rows: 10
    rings: true
    tree_wires: runs/tree/sasic_route/0/tree_wires.def    # from the directory sipath runs in
```

- A file that is not this fabric's tree stops the first step that reads it, with what is wrong.
- `sasic_place` writes the fabric without the wires: the design's clock is not in the tree until `sasic_clock`
  has run. From `sasic_clock` on, every DEF has them.
- `sasic_load` stops unless exactly the tree's nets came into OpenROAD with wires.
- `sasic_route` gives the routers the wires as the nets' own, marked `FIXED`, and they route the rest around
  them. Afterwards it compares the routed design with the file: a net of the tree that does not have the
  fabric's metal fails the attempt. `sasic_tree_nets_kept` is the number of nets compared.
- The step used to make special wiring of the tree's wires while the routers ran, as the power grid is, and
  turn them back afterwards. That held while the tree ended at the leaf buffers. With the leaf nets on metal 1
  the detailed router then reported one or two spacing violations between a wire of the tree and a tie net
  beside it and did not clear them in 64 passes, so the 6502 and arith on 32 × 32 tiles failed; in the layout
  as written the two shapes are 155 nm apart where metal 1 asks for 140 nm. With fixed wires the same designs
  end with no violation within seven passes.
- A flow on a routed fabric has to have `sasic_clock` before the load: `sasic_route` refuses a design whose
  clock is not in the tree.

**Measured.** `examples/sipath/arith.yaml` as above, with SiPath at `dba29b1` (28 December 2026), OpenROAD
26Q4-2853-g93e80ffb10 from SiPath's tool image and 12 threads. The whole run takes 1 min 48 s: 44 s up to
the route, 52 s in `extract`, `drc`, `lvs` and `antenna` together, and 9 s in `timing`.

| Step | Result |
|------|--------|
| `sasic_place` | 15.63, 15.61 and 15.67 mm for seeds 1, 2 and 3; seed 2 goes on |
| `sasic_clock` | 11 flip-flops under two buffers, none with more than the PDK's 10 loads; 0.86 mm of wire |
| `sasic_repair` | 12 nets over the limit of 10 with a pin counted as 8 loads: `rst_n` repeated through two buffers, a buffer in front of each of the eight pins a flip-flop drives, three constants left to tie-off; 10 of the 440 free buffers |
| `sasic_load` | 14,500 cells fixed, 124 pins, 5,997 shapes of the power grid, no cell without its supplies; 11.42 ns of setup slack and 0.35 ns of hold slack |
| `sasic_hold` | nothing to pad |
| `sasic_route` | 0 violations and no net left unrouted either way; 54.34 mm of wire and 23,504 vias with 80 % of every layer, 54.31 mm and 23,463 with 70 % of metal 1; two antenna violations, on `clk` and `rst_n` |
| `extract` | parasitics of the three wire corners; 11.17 ns of setup slack and 0.35 ns of hold slack with them |
| `drc` | 0 violations |
| `lvs` | the layout matches the netlist |
| `antenna` | the same two nets; the worst is `clk` at the inputs of the two clock buffers, 1.90 times the limit on metal 4. Reported, not required |
| `timing` | setup and hold met in all nine corners: 11.17 ns of setup slack at the worst (slow, most wire), 0.350 ns of hold slack at the worst (fast, least wire). No pin over the slew, fanout or capacitance limit. Every net with loads has parasitics |

SiPath ends the run with `execution completed; verification OMITTED` and exits 0: every check it requires
passed, and the two it names as left out, the metal density and the harness, are not in the flow.

Before `sasic_repair` counted a pin as more than one load, the same run failed `timing`: four flip-flops that
drove a pin and one to three gates were over the slew limit (section 4.9). Before the two fanout limits were the PDK's, a clock buffer with 11 flip-flops failed it too.

`timing` needs a SiPath from 28 December 2026 or later to be this quick. One of its checks is that every net
with loads has parasitics. OpenSTA lists 10,414 drivers without any, each an output of a cell the design does
not use or an input pin it has no port for; the count grows with the fabric, not with the design. SiPath
used to ask OpenROAD about them one at a time, in each of the nine corners: 93,736 calls. It now asks about
each once, a thousand in a call
([shalan/sipath#662](https://github.com/shalan/sipath/issues/662)). Before that change the step took 225 s on
this example by SiPath's own measurement, and 52 minutes here on a machine that was busy with other work.

With `hold_margin: 0.45` on the loads and `margin: 0.45` on `sasic_hold`, three endpoints are listed and padded
with one buffer each; the second load finds the worst hold slack at 0.415 ns, and the route still ends with no
violation (measured on 13 December, with a fanout limit of 16). The padding is by an estimate of what a buffer
adds (section 4.11), so one pass need not reach the margin.

The slacks of `sasic_load` and `sasic_route` are from placement-based wire estimates, those of `extract` and
`timing` from the extracted parasitics; all are SiPath's own, over the corners of its SKY130 description, where
the table of section 5.3 is of the typical corner alone. While it reads the DEF OpenROAD warns of three nets it
skips, `A.gray_inst.binary_count[0]`, `[2]` and `[3]`: a name that ends in an index is spelled one way in the
netlist and another in the DEF. Nothing is lost, since the connections are the netlist's.

Not tried: the checks after the route on the other tiles, on a fabric with a clock tree of its own, and on
the larger designs; SiPath's density check and its hardened views.

---

## Complete Flow Example

### Example: 8-bit Processor Design

#### Step 1: Create Design

`designs/simple_cpu.v`:

```verilog
`default_nettype none

module simple_cpu (
    input  wire        clk,
    input  wire        rst_n,
    input  wire [7:0]  instruction,
    input  wire [7:0]  data_in,
    output reg  [7:0]  data_out,
    output reg  [7:0]  pc,
    output wire        halt
);

    // Simple 8-bit CPU with 4 instructions
    // 00: NOP
    // 01: LOAD data_in
    // 10: ADD data_in
    // 11: HALT

    reg [7:0] accumulator;
    reg       halted;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            accumulator <= 8'b0;
            pc <= 8'b0;
            halted <= 1'b0;
            data_out <= 8'b0;
        end else if (!halted) begin
            case (instruction[7:6])
                2'b00: begin  // NOP
                    pc <= pc + 1;
                end
                2'b01: begin  // LOAD
                    accumulator <= data_in;
                    pc <= pc + 1;
                end
                2'b10: begin  // ADD
                    accumulator <= accumulator + data_in;
                    pc <= pc + 1;
                end
                2'b11: begin  // HALT
                    halted <= 1'b1;
                end
            endcase
            data_out <= accumulator;
        end
    end

    assign halt = halted;

endmodule

module sasic_top (
    input  wire clk, rst_n,
    input  wire in_0,  input  wire in_1,  input  wire in_2,  input  wire in_3,
    input  wire in_4,  input  wire in_5,  input  wire in_6,  input  wire in_7,
    input  wire in_8,  input  wire in_9,  input  wire in_10, input  wire in_11,
    input  wire in_12, input  wire in_13, input  wire in_14, input  wire in_15,
    input  wire in_16, input  wire in_17, input  wire in_18, input  wire in_19,
    input  wire in_20, input  wire in_21, input  wire in_22, input  wire in_23,
    input  wire in_24, input  wire in_25, input  wire in_26, input  wire in_27,
    input  wire in_28, input  wire in_29, input  wire in_30, input  wire in_31,
    input  wire in_32, input  wire in_33, input  wire in_34, input  wire in_35,
    input  wire in_36, input  wire in_37, input  wire in_38, input  wire in_39,
    output wire out_0, output wire out_1, output wire out_2, output wire out_3,
    output wire out_4, output wire out_5, output wire out_6, output wire out_7,
    output wire out_8, output wire out_9, output wire out_10, output wire out_11,
    output wire out_12, output wire out_13, output wire out_14, output wire out_15,
    output wire out_16, output wire out_17, output wire out_18, output wire out_19,
    output wire out_20, output wire out_21, output wire out_22, output wire out_23,
    output wire out_24, output wire out_25, output wire out_26, output wire out_27,
    output wire out_28, output wire out_29, output wire out_30, output wire out_31,
    output wire out_32, output wire out_33, output wire out_34, output wire out_35,
    output wire out_36, output wire out_37, output wire out_38, output wire out_39,
    output wire oeb_0, output wire oeb_1, output wire oeb_2, output wire oeb_3,
    output wire oeb_4, output wire oeb_5, output wire oeb_6, output wire oeb_7,
    output wire oeb_8, output wire oeb_9, output wire oeb_10, output wire oeb_11,
    output wire oeb_12, output wire oeb_13, output wire oeb_14, output wire oeb_15,
    output wire oeb_16, output wire oeb_17, output wire oeb_18, output wire oeb_19,
    output wire oeb_20, output wire oeb_21, output wire oeb_22, output wire oeb_23,
    output wire oeb_24, output wire oeb_25, output wire oeb_26, output wire oeb_27,
    output wire oeb_28, output wire oeb_29, output wire oeb_30, output wire oeb_31,
    output wire oeb_32, output wire oeb_33, output wire oeb_34, output wire oeb_35,
    output wire oeb_36, output wire oeb_37, output wire oeb_38, output wire oeb_39
);

    // Wire inputs
    wire [7:0] instruction = {in_7, in_6, in_5, in_4, in_3, in_2, in_1, in_0};
    wire [7:0] data_in     = {in_15, in_14, in_13, in_12, in_11, in_10, in_9, in_8};

    // Wire outputs
    wire [7:0] data_out;
    wire [7:0] pc;
    wire       halt;

    // Instantiate CPU
    simple_cpu u_cpu (
        .clk(clk),
        .rst_n(rst_n),
        .instruction(instruction),
        .data_in(data_in),
        .data_out(data_out),
        .pc(pc),
        .halt(halt)
    );

    // Assign outputs
    assign {out_7, out_6, out_5, out_4, out_3, out_2, out_1, out_0} = data_out;
    assign {out_15, out_14, out_13, out_12, out_11, out_10, out_9, out_8} = pc;
    assign out_16 = halt;

    // Configure output enables
    assign {oeb_39, oeb_38, oeb_37, oeb_36, oeb_35, oeb_34, oeb_33, oeb_32,
            oeb_31, oeb_30, oeb_29, oeb_28, oeb_27, oeb_26, oeb_25, oeb_24,
            oeb_23, oeb_22, oeb_21, oeb_20, oeb_19, oeb_18, oeb_17, oeb_16,
            oeb_15, oeb_14, oeb_13, oeb_12, oeb_11, oeb_10, oeb_9,  oeb_8,
            oeb_7,  oeb_6,  oeb_5,  oeb_4,  oeb_3,  oeb_2,  oeb_1,  oeb_0}
        = 40'hFFFF0000;  // out_0-15 are outputs, rest are inputs

    // Tie unused outputs
    assign {out_39, out_38, out_37, out_36, out_35, out_34, out_33, out_32,
            out_31, out_30, out_29, out_28, out_27, out_26, out_25, out_24,
            out_23, out_22, out_21, out_20, out_19, out_18, out_17}
        = 23'b0;

endmodule

`default_nettype wire
```

#### Step 2: Synthesize

Save the design as `designs/src/simple_cpu.v`, then:

```bash
python3 tools/synth.py \
    -d designs/src/simple_cpu.v \
    -t sasic_top \
    -l fabric/nand2_11x66.lib \
    -m tech/techmap_2.v \
    --fabric fabric/nand2_11x66.yaml \
    -o designs/synth/simple_cpu_nand2_11x66 \
    --flatten -v
```

It ends with the design's cells against the fabric's (section 3.7), `Capacity check: OK`, and
`designs/synth/simple_cpu_nand2_11x66_mapped.json`.

#### Step 3: Place

```bash
make place DESIGN=simple_cpu COLS=10 ROWS=10
```

which runs:

```bash
N=designs/synth/simple_cpu_nand2_11x66_mapped.json
sasic place  fabric/nand2_11x66.yaml $N --cols 10 --rows 10 -o output/simple_cpu.place.json
sasic clock  fabric/nand2_11x66.yaml $N output/simple_cpu.place.json -o output/simple_cpu.clock.json
sasic repair fabric/nand2_11x66.yaml $N output/simple_cpu.place.json -o output/simple_cpu.repair.json
sasic def    fabric/nand2_11x66.yaml $N output/simple_cpu.place.json \
    --clock output/simple_cpu.clock.json --repair output/simple_cpu.repair.json --tie -o output/simple_cpu.def
sasic draw   fabric/nand2_11x66.yaml $N output/simple_cpu.place.json \
    --clock output/simple_cpu.clock.json --repair output/simple_cpu.repair.json -o output/simple_cpu.svg
```

**Output** (these lines are `arith`'s; every design has its own numbers):
```
sasic_top on nand2_11x66_10x10: 546 cells placed, wirelength 15.12 mm (52.72 mm before annealing), 546000 moves, 3.1 s -> output/arith.place.json
sasic_top on nand2_11x66_10x10: clock clk to 11 cells through 1 buffer in 1 level, wire 0.51 mm, latency 329.5 um, skew 40.0 um -> output/arith.clock.json
sasic_top on nand2_11x66_10x10: 2 nets over the fanout limit of 16, 0 repeated through 0 of the 440 free buffers, 2 constants left to sasic def --tie -> output/arith.repair.json
sasic_top on nand2_11x66_10x10: 14500 cells, 546 of them the design's, 1 clock buffer, 0 buffers on 0 repeated nets, 18314 open inputs tied, 69 loads of constants tied in their own tiles, 599 nets, power grid on met1, met4 and met5 without rings (the margin is under 16 sites and 3 rows) -> output/arith.def
sasic_top on nand2_11x66_10x10: 546 cells, its clock tree, 0 repair buffers drawn -> output/arith.svg
```

#### Step 4: Look and Verify

Open `output/simple_cpu.svg` in a browser. Then time and route `output/simple_cpu.def` in OpenROAD
(section 5.3); if the timer reports hold failures, pad them with `sasic hold` and write the DEF again with
`--hold` (section 4.11).

---

## Troubleshooting

### Synthesis Issues

Section 3.8 has the messages of `synth.py` itself. Two more that come from Yosys:

#### Problem: "Module `sasic_top' not found"

**Cause:** the top module has another name.

**Solution:** name it exactly `sasic_top`, or wrap the design in a module of that name (section 2.3).

#### Problem: "$lut cells remain after mapping"

**Cause:** logic ABC could not map, most often an `x` in a `case`.

**Solution:**
```verilog
// Instead of:
case (sel)
    2'b00: y = a;
    2'b01: y = b;
    default: y = 1'bx;  // an x
endcase

// Use:
case (sel)
    2'b00: y = a;
    2'b01: y = b;
    default: y = 1'b0;  // a definite value
endcase
```

### Placement Issues

Every message of `sasic` is one line that starts with `sasic:` and names the file it is about.

#### Problem: "sasic_top does not fit on nand2_11x66_1x1: it needs 9 sky130_fd_sc_hd__dfbbp_1 (the fabric has 8)"

**Cause:** the fabric has too few cells of a type the design uses, and no other type can stand in for it
(section 4.3). When the message ends "the cells that can stand in have no room for the rest either", the types
it names are short together.

**Solution:**
1. Place on a larger fabric (`--cols`, `--rows`)
2. Or synthesize for the other tile, which has other proportions of gates and flip-flops

#### Problem: "sasic_top has a port data_in, and the fabric has no such pin"

**Cause:** the design's ports are not among the 122 of section 2.1, or one has the wrong direction (then the
message names both directions).

**Solution:** give `sasic_top` exactly those ports: `clk`, `rst_n`, and `in_k`, `out_k`, `oeb_k` for k from 0
to 39.

#### Problem: "pin A of u1 is the constant 0; constants have to come from tie cells (yosys hilomap)"

**Cause:** the netlist was not made by `tools/synth.py`, and has constants wired to pins.

**Solution:** run `hilomap -singleton -hicell sky130_fd_sc_hd__conb_1 HI -locell sky130_fd_sc_hd__conb_1 LO`
in Yosys before writing the netlist.

#### Problem: "tile 3,4 of ... has N open inputs to hold lo, more than its 11 tie cells can hold at 32 each"

**Cause:** `sasic def --tie` found a tile whose tie cells cannot hold all its open inputs.

**Solution:** the tiles in `fabric/` have enough for a tile with nothing on it, so this is a tile of your own:
give it more tie cells (section 1.2).

#### Problem: long wires

**Cause:** a placement that stopped early, or a design that needs cells from tiles far apart.

**Solution:**
1. More effort or another seed: `--effort 3000`, `--seed 7`
2. Look at the picture (`sasic draw`): cells far from the rest show which type ran short nearby
3. A larger fabric leaves more of each type within reach

#### Problem: a net "is left as it is: it needs N buffers and M are free"

**Cause:** `sasic repair` ran out of spare buffers.

**Solution:** a larger fabric, or the mixed-gate tile, which has nine buffers a tile where `nand2_11x66` has
five.

#### Problem: "sasic_top cannot go on nand2h_11x66_10x10: u7 has its clock input CLK on the net div2, and on this fabric it is wired to the clock tree: every flip-flop is clocked by clk"

**Cause:** on `nand2h_11x66` the clock input of every flip-flop is wired to the fabric's clock tree (section
4.8), and the design clocks a flip-flop from something else: a divided or gated clock, another input, a
constant. The same message with "has its input A on the clock clk" is a design that uses the clock as data.

**Solution:** clock every flip-flop from `clk`, and make a slower or gated clock an enable on the flip-flop's
data instead. A design that needs another clock goes on `nand2_11x66`, whose flip-flops are wired by the
design.

#### Problem: "fabric/nand2h_11x66.yaml wires the clock inputs of its flip-flops to its own clock tree (clock_tree.loads): no other tree can be built for a design"

**Cause:** `sasic clock --tree built` (or `tree: built` on `sasic_clock`) on a tile whose flip-flops are the
tree's.

**Solution:** leave `--tree` out. A tree built for the design is for `nand2_11x66` and the other tiles
without `loads`.

### Fabric Generation Issues

#### Problem: "the die is too small for the pin plan"

**Cause:** The fabric has too few tiles for 122 pins to each have a routing track on the die edge.

**Solution:**
1. Build a larger fabric (`--cols`, `--rows`)
2. Or widen the margin (`--margin-sites`, `--margin-rows`)

#### Problem: "row N: sites A-B are empty" or "X overlaps Y"

**Cause:** The tile description does not fill a row from edge to edge, or two cells share sites.

**Solution:**
1. Run `sasic check` on the tile file and fix the entries it names
2. Fill leftover sites with decap cells

---

## Reference

### File Locations

```
designs/
  src/                  Verilog and SystemVerilog sources, each with a sasic_top
  synth/                synthesis output: <design>_<tile>_mapped.json, .v, .blif (not in git)
fabric/
  nand2_11x66.yaml      the NAND2-only tile; nand2_11x66.lib lists its cell types for synthesis
  nand2h_11x66.yaml     nand2_11x66 with a clock tree that is part of the fabric (section 4.8)
  nand2s_11x66.yaml     nand2_11x66 with fewer NAND gates and flip-flops, spaced out (section 1.5)
  fabric_11x66.yaml     the mixed-gate tile; fabric_11x66.lib
tech/
  sky130_fd_sc_hd.tlef, sky130_fd_sc_hd.lef, sky130_fd_sc_hd__tt_025C_1v80.lib
  techmap_2.v           technology mapping rules (section 3.5)
sasic/                  the sasic package and command; sipath_plugin.py is its steps for SiPath (section 5.4)
examples/
  sipath/               design files for SiPath: arith.yaml runs arith, tree.yaml routes the clock tree of
                        nand2h_11x66 once (section 4.8); their constraints
tools/
  synth.py              synthesis wrapper
  synthesize_all.sh     batch synthesis
  resource_report.py    utilization report
  draw-tile.py          picture of a tile
tests/                  unit tests: python -m unittest discover -s tests
docs/                   this guide, design guides, pictures
output/                 what make fabric and make place write (not in git)
```

### Quick Reference Commands

```bash
pip install -e .                                   # once: the sasic command

# The fabric
sasic check  fabric/nand2_11x66.yaml
sasic fabric fabric/nand2_11x66.yaml --cols 10 --rows 10 -o output/f10.def

# Synthesis: one design, or all of them
python3 tools/synth.py -d designs/src/your_design.v -t sasic_top -l fabric/nand2_11x66.lib \
    -m tech/techmap_2.v --fabric fabric/nand2_11x66.yaml -o designs/synth/your_design_nand2_11x66 --flatten -v
./tools/synthesize_all.sh

# Placement, clock tree, repair, the placed DEF and its picture
make place DESIGN=your_design COLS=10 ROWS=10      # add RINGS=1 for power rings

# Hold padding, when a timer reports failing endpoints in the placed DEF
N=designs/synth/your_design_nand2_11x66_mapped.json
sasic hold fabric/nand2_11x66.yaml $N output/your_design.place.json sta.log \
    --repair output/your_design.repair.json -o output/your_design.hold.json
sasic def  fabric/nand2_11x66.yaml $N output/your_design.place.json --clock output/your_design.clock.json \
    --repair output/your_design.repair.json --hold output/your_design.hold.json --tie -o output/your_design.def
```

### Fabric Specifications

| Parameter | `nand2_11x66` | `nand2b_11x66` | `fabric_11x66` | `nand2s_11x66` |
|-----------|---------------|----------------|----------------|----------------|
| Technology | SkyWater 130 nm, `sky130_fd_sc_hd` | the same | the same | the same |
| Site | 0.46 × 2.72 µm | the same | the same | the same |
| Tile | 66 sites × 11 rows, 30.36 × 29.92 µm | the same | the same | the same |
| Default fabric | 32 × 32 tiles | the same | the same | the same |
| Die of the default fabric | 980.72 × 968.32 µm | the same | the same | the same |
| Die of a 10 × 10 fabric | 312.80 × 310.08 µm (318.32 × 315.52 µm with power rings) | the same | the same | the same |
| Cells a tile | 145, 109 of them for logic | 153, 119 of them for logic | 155, 119 of them for logic | 175, 83 of them for logic |
| Cells in the default fabric | 148,480 | 156,672 | 158,720 | 179,200 |
| Pins | 122: 40 groups of `in`, `out`, `oeb`, plus `clk` and `rst_n` | the same | the same | the same |
| Pin layers | met2 on the top and bottom edges, met3 on the sides | the same | the same | the same |
| Power grid | met1 rails, met4 and met5 straps, optional rings on met4 and met5 | the same | the same | the same |

---

## Appendix: Tool Reference

### synth.py

**Purpose:** Yosys and ABC synthesis to the fabric's cell types, with a capacity check.

```bash
python3 tools/synth.py -d DESIGN.v [...] -t sasic_top -l FABRIC.lib -m TECHMAP.v --fabric TILE.yaml -o OUT \
    [--flatten] [--sv] [--abc-mode gate_default|area_basic|area_min] [--clock-period NS | -D PS] [-v]
```

Section 3.3 lists the options.

### sasic

**Purpose:** everything between the tile description and the placed DEF.

```bash
sasic check  TILE.yaml
sasic fabric TILE.yaml -o FABRIC.def \
    [--cols N] [--rows M] [--margin-sites 10] [--margin-rows 2] [--rings] [--no-power] [--name NAME]
sasic place  TILE.yaml NETLIST -o PLACEMENT.json \
    [--cols N] [--rows M] [--margin-sites 10] [--margin-rows 2] [--rings] \
    [--top MODULE] [--seed 1] [--effort 1000 | --seconds S]
sasic clock  TILE.yaml NETLIST PLACEMENT.json -o CLOCK.json \
    [--fanout 16] [--max-skew UM] [--max-latency UM] [--buffer-delay UM] [--top MODULE]
sasic repair TILE.yaml NETLIST PLACEMENT.json -o REPAIR.json [--max-fanout 16] [--pin-load 1] [--top MODULE]
sasic hold   TILE.yaml NETLIST PLACEMENT.json SLACKS -o HOLD.json \
    [--repair REPAIR.json] [--add HOLD.json] [--per-buffer 0.1] [--margin 0] [--max-buffers 8] [--top MODULE]
sasic def    TILE.yaml NETLIST PLACEMENT.json -o PLACED.def \
    [--clock CLOCK.json] [--repair REPAIR.json] [--hold HOLD.json] [--tie] [--no-power] [--top MODULE]
sasic draw   TILE.yaml NETLIST PLACEMENT.json -o PICTURE.svg \
    [--clock CLOCK.json] [--repair REPAIR.json] [--hold HOLD.json] [--top MODULE]
```

`NETLIST` is Yosys JSON, or structural Verilog when the file's name ends in `.v`, `.vg` or `.sv`. Every command
prints one line saying what it did; a problem is one line that starts with `sasic:`, and nothing is written.

---

**Last updated:** 2026-12-12, for `sasic` 0.1.0
