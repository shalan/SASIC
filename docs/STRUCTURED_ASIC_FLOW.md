# Structured ASIC Design Flow

Complete guide for designing with the SASIC (Structured ASIC) platform using SkyWater 130nm PDK.

> **Status.** Fabric generation and the power grid (sections 1.3 and 1.4), placement, the clock tree, repair and tie-off (Phase 4), the pin notes in Phase 5 and the command
> reference describe the current `sasic` command. The rest of this guide predates the 66 × 11 tiles in `fabric/`
> and the repository's present layout: its paths (`structured/...`) and tile sizes are being brought up to date
> as each part of the flow moves into the `sasic` package.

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

```
┌─────────────────────────────────────────────────────────────┐
│  Die Area: 1003.6µm × 989.2µm                               │
│  ┌───────────────────────────────────────────────────────┐  │
│  │  Core Area: 993.6µm × 979.2µm                         │  │
│  │  ┌─────────────────────────────────────────────────┐  │  │
│  │  │  Fabric: 36×90 tiles (3,240 total)              │  │  │
│  │  │                                                  │  │  │
│  │  │  Each tile: 27.6µm × 10.88µm                    │  │  │
│  │  │  - 13× NAND2 gates                              │  │  │
│  │  │  - 8× OR2 gates                                 │  │  │
│  │  │  - 4× Inverters                                 │  │  │
│  │  │  - 3× Buffers                                   │  │  │
│  │  │  - 2× D Flip-Flops (DFBBP)                      │  │  │
│  │  │  - 3× Constant cells (CONB)                     │  │  │
│  │  │  - 8× Well taps (TAP)                           │  │  │
│  │  │  - 6× Decoupling caps (DECAP)                   │  │  │
│  │  │                                                  │  │  │
│  │  │  Total functional cells: ~100,000               │  │  │
│  │  └─────────────────────────────────────────────────┘  │  │
│  └───────────────────────────────────────────────────────┘  │
│  I/O: 122 pins (40 tri-state groups + clk + rst_n)         │
└─────────────────────────────────────────────────────────────┘
```

### Design Flow Summary

```
┌──────────────────┐
│ 1. FABRIC        │  Define tile architecture
│    DEFINITION    │  → fabric.yaml
└────────┬─────────┘
         │
         ▼
┌──────────────────┐
│ 2. FABRIC        │  Generate rows, cells and pins
│    GENERATION    │  → fabric.def
└────────┬─────────┘
         │
         ▼
┌──────────────────┐
│ 3. DESIGN        │  Create Verilog with fixed interface
│    PREPARATION   │  → your_design.v
└────────┬─────────┘
         │
         ▼
┌──────────────────┐
│ 4. SYNTHESIS &   │  Map logic to fabric cells
│    TECH MAP      │  → your_design_mapped.json
└────────┬─────────┘
         │
         ▼
┌──────────────────┐
│ 5. PLACEMENT     │  Assign cells to fabric positions
│                  │  → your_design.def
└────────┬─────────┘
         │
         ▼
┌──────────────────┐
│ 6. VERIFICATION  │  Check and visualize
│    & EXPORT      │  → Final DEF/GDS
└──────────────────┘
```

---

## Phase 1: Fabric Definition

### 1.1 Understanding the Fabric YAML

The fabric is defined in `structured/fabric/fabric.yaml`. This file specifies:

#### Fabric Information

```yaml
fabric_info:
  technology: "sky130"
  site_dimensions_um:
    width: 0.46    # Standard cell site width
    height: 2.72   # Standard cell site height
  units:
    database_units_per_micron: 1000
```

#### Fabric Layout

```yaml
fabric_layout:
  tiles_x: 36      # 36 tiles horizontally
  tiles_y: 90      # 90 tiles vertically
  # Total: 3,240 tiles
```

#### Cell Definitions

Each cell type has a defined width in sites:

```yaml
cell_definitions:
  sky130_fd_sc_hd__nand2_2:       { width_sites: 5 }
  sky130_fd_sc_hd__or2_2:         { width_sites: 5 }
  sky130_fd_sc_hd__and2_2:        { width_sites: 6 }
  sky130_fd_sc_hd__clkinv_2:      { width_sites: 4 }
  sky130_fd_sc_hd__clkbuf_4:      { width_sites: 6 }
  sky130_fd_sc_hd__dfbbp_1:       { width_sites: 26 }  # Flip-flop
  sky130_fd_sc_hd__tapvpwrvgnd_1: { width_sites: 1 }   # Well tap
  sky130_fd_sc_hd__decap_4:       { width_sites: 4 }   # Decoupling cap
  sky130_fd_sc_hd__decap_3:       { width_sites: 3 }
  sky130_fd_sc_hd__conb_1:        { width_sites: 3 }   # Tie high/low
  sky130_fd_sc_hd__fill_1:        { width_sites: 1 }   # Filler
```

#### Tile Definition

Each tile is 60 sites wide × 4 rows high:

```yaml
tile_definition:
  dimensions_sites:
    width: 60
    height: 4

  cells:
    # Row 0 (Y=0, Orientation: N)
    - { template_name: "R0_TAP_0",  cell_type: "sky130_fd_sc_hd__tapvpwrvgnd_1",
        origin_sites: { x: 0, y: 0 } }
    - { template_name: "R0_NAND_0", cell_type: "sky130_fd_sc_hd__nand2_2",
        origin_sites: { x: 1, y: 0 } }
    # ... more cells ...

    # Row 1 (Y=1, Orientation: FS/MX)
    - { template_name: "R1_TAP_0",  cell_type: "sky130_fd_sc_hd__tapvpwrvgnd_1",
        origin_sites: { x: 0, y: 1 } }
    # ... more cells ...

    # Row 2 (Y=2, Orientation: N)
    # Row 3 (Y=3, Orientation: FS/MX)
```

**Key Points:**
- Rows alternate orientation: N (normal) and FS (flipped)
- Each tile has ~60-70 cells total
- ~47 functional cells (NAND, OR, INV, BUF, DFBBP, CONB)
- ~20 non-functional cells (TAP, DECAP, FILL)

### 1.2 Modifying the Fabric (Advanced)

If you need to customize the fabric:

1. **Edit `fabric.yaml`** to change cell types or positions
2. **Regenerate fabric files** (see Phase 1.3)
3. **Update `fabric.lib`** to match available cells
4. **Re-characterize timing** if needed

**Warning:** Modifying the fabric requires re-running all generation steps and may affect timing closure.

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
- **Use explicit flip-flops**: The fabric has DFBBP cells with set/reset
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
   a pin.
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

`tech/techmap_2.v` holds rules that map adders onto half-adder cells (`ha_2`) and an OR gate. Neither tile in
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
  sky130_fd_sc_hd__buf_2           : 717
  sky130_fd_sc_hd__conb_1          : 3
  sky130_fd_sc_hd__dfbbp_1         : 261
  sky130_fd_sc_hd__inv_2           : 2677
  sky130_fd_sc_hd__nand2_2         : 6465

Resources vs Capacity (excluding non-functional classes):
  sky130_fd_sc_hd__buf_2           : 717/5120 (14%)
  sky130_fd_sc_hd__dfbbp_1         : 261/8192 (3%)
  sky130_fd_sc_hd__inv_2           : 2677/19456 (14%)
  sky130_fd_sc_hd__nand2_2         : 6465/67584 (10%)

Functional area utilization (site-widths): 50010/647168 (7.7%)

Capacity check: OK
```

The capacity is that of the fabric the tile file describes, 32 × 32 tiles. A smaller fabric
(`sasic place --cols --rows`) has proportionally less, and `sasic place` checks the design against the fabric it
is given.

| Exit code | Meaning |
|-----------|---------|
| 0 | Synthesized, and it fits |
| 2 | Synthesized, but it needs more cells of some type than the fabric has |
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
2. It checks that the design fits: a fabric pin for every port, a fabric cell for every cell.
3. It makes a first placement, then shortens the wires by simulated annealing.
4. It writes the placement: which fabric cell each cell of the design is on.
5. `sasic clock` builds the clock tree from the fabric's clock buffers (section 4.8).
6. `sasic repair` repeats the nets with too many loads through the fabric's spare buffers (section 4.9).
7. `sasic def` writes the fabric with the placed design on it as a DEF, with its clock tree, its repaired nets
   and every open input tied (section 4.10).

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

`--clock`, `--repair`, `--hold` and `--tie` are each optional. Without `--clock`, the DEF has the clock as one net from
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

More effort gives shorter wires and takes longer in proportion. For the 6502 (3,240 cells) on 10 x 10 tiles,
on one laptop: 104.8 mm at 300 moves per cell (about 5 s), 83.0 mm at 1000 (16 s), 70.7 mm at 3000 (46 s).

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

### 4.7 Placement Quality Metrics

`sasic place` prints one line:

```
sasic_top on nand2_11x66_10x10: 553 cells placed, wirelength 15.21 mm (52.71 mm before annealing), 553000 moves, 2.3 s -> output/arith.place.json
```

A design that does not fit is refused, with what is short:

```
sasic: sasic_top does not fit on nand2_11x66_32x32: it needs 19569 sky130_fd_sc_hd__inv_2 (the fabric has 19456), 92715 sky130_fd_sc_hd__nand2_2 (the fabric has 67584)
```

### 4.8 Clock Tree

The fabric has clock buffers in every tile (the cell types with `role: clock` in the tile file; `nand2_11x66`
has two `clkbuf_4` a tile). A clock tree is a choice of which of them to use and what each drives:

```bash
sasic clock fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
    -o output/arith.clock.json [--fanout 16] [--max-skew UM] [--max-latency UM] [--buffer-delay UM]
```

```
sasic_top on nand2_11x66_10x10: clock clk to 11 cells through 1 buffer in 1 level, wire 0.62 mm, latency 330.5 um, skew 41.2 um -> output/arith.clock.json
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
capacitance estimated from the placement, typical corner, on the placements `sasic place` makes by default:

| Design | Fabric | Flip-flops | `--fanout` | Buffers | Levels | Clock latency (ns) | Skew (ps) |
|--------|--------|-----------:|-----------:|--------:|-------:|-------------------:|----------:|
| arith  | 10 × 10 |  11 | 16 |  1 | 1 | 0.20        |   1 |
| 6502   | 10 × 10 | 143 |  4 | 48 | 3 | 0.52 – 0.58 |  59 |
| 6502   | 10 × 10 | 143 |  8 | 21 | 2 | 0.43 – 0.55 | 120 |
| 6502   | 10 × 10 | 143 | 16 |  9 | 1 | 0.24 – 0.34 | 104 |
| z80    | 20 × 20 | 160 |  4 | 63 | 3 | 0.54 – 0.90 | 359 |
| z80    | 20 × 20 | 160 |  8 | 24 | 2 | 0.50 – 0.80 | 305 |
| z80    | 20 × 20 | 160 | 16 | 10 | 1 | 0.34 – 0.59 | 246 |

A fanout of 16 is the default: it uses the fewest buffers and gives the least latency, and its skew is close to
the smaller fanouts' or below. Designs with many more flip-flops than these have not been measured.

### 4.9 Fanout Repair

A driver with too many loads switches slowly: the transition at its output misses the library's slew limit, and
the paths through it lose time. `sasic repair` cuts such a net into a tree of the fabric's spare buffers:

```bash
sasic repair fabric/nand2_11x66.yaml designs/synth/6502_nand2_11x66_mapped.json output/6502.place.json \
    -o output/6502.repair.json [--max-fanout 16]
```

```
sasic_top on nand2_11x66_10x10: 22 nets over the fanout limit of 16, 19 repeated through 40 of the 446 free buffers, 3 constants left to sasic def --tie -> output/6502.repair.json
```

**Which nets.** Those with more loads than `--max-fanout` (16 by default), or than the `max_fanout` of the
driver's cell type in the tile file when that is lower: a flip-flop (`dfbbp_1`) drives 8 at most. The clock is
the clock tree's. A net a tie cell holds never switches and is left to tie-off, which spreads its loads over
the tie cells of their own tiles (section 4.10).

**The buffers.** The cells of the type marked `buffer: true` in the tile file (`buf_2`, five a tile) that the
placement did not use. The loads of a net are grouped by where they are, and each group's buffer goes to a free
buffer cell near it, by the same grouping and assignment that builds the clock tree. The driver then drives the
buffers, or a second level of buffers when there are more groups than it may drive; every load ends up behind
the same number of buffers.

**When buffers run out.** The widest nets are repaired first. A net that needs more buffers than are free is
left as it is and named in a warning; so is a net nothing drives.

**The file.** For each net that was cut, its pieces: the first keeps the net's name and starts at its driver,
the others are named after the net and their buffer's fabric cell. A term is `[cell, pin]`, or `[null, port]`.
The Z80's reset, 137 loads through nine buffers:

```json
{
 "design": "sasic_top",
 "max_fanout": 16,
 "nets": {
  "rst_n": {
   "rst_n": [[null, "rst_n"], ["T2Y5__R2_B2R", "A"], ["T3Y11__R2_B2R", "A"], "..."],
   "rst_n_T2Y5__R2_B2R": [["T2Y5__R2_B2R", "X"], ["$flatten\\CPU.\\uc.$auto$ff.cc:337:slice$184610", "RESET_B"], "..."],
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
placement and clock tree before and after `--repair`:

| Design | Fabric | Nets repeated | Buffers | Slew violations | Capacitance violations | Worst setup slack (ns) |
|--------|--------|--------------:|--------:|----------------:|-----------------------:|-----------------------:|
| 6502   | 10 × 10 | 19 |  40 |  26 → 0 | 1 → 0 | 12.92 → 13.24 |
| z80    | 20 × 20 | 47 | 122 | 537 → 0 | 6 → 0 |  2.52 → 6.86 |

`arith` has no net over the limit but two constants.

### 4.10 Tie-off

An input that nothing drives has no defined voltage. Its cell can then draw current through both its
transistors, and its output is unknown. On a fabric most cells are spare, so most inputs are open: 18,307 for
`arith` on 10 × 10 tiles, 13,378 for the 6502. `sasic def --tie` puts every one of them on a tie net:

```
- tie_hi_T0Y0__R0_CB1R ( T0Y0__R0_CB1R HI ) ( T0Y0__R0_DFR SET_B ) ( T0Y0__R0_CB A ) ;
- tie_lo_T0Y0__R0_CB1R ( T0Y0__R0_CB1R LO ) ( T0Y0__R0_I2L A ) ( T0Y0__R0_N2L_3 A ) ( T0Y0__R0_N2L_3 B ) ... ;
```

**Which inputs.** Every input pin (`pins` in the tile file) of every cell of the fabric that is on no net once
the clock tree and the repair are in: spare cells, clock buffers and buffers left unused, and any input of the
design's own cells that the netlist leaves open.

**The level.** `lo`, unless the cell type's `tie_off` says `hi`. The tile files give the level each cell leaks
least at when hot: inputs low for `nand2`, `nand3`, `inv` and `and2`, high for `nor2`, `buf_2` and `clkbuf_4`;
an unused flip-flop is held in reset (`RESET_B` low, `SET_B` high) with its clock and data low.

**The tie cells.** The cell types with a `hi` or a `lo` pin (`conb_1`, eleven a tile in both tiles). No tie
wire leaves its tile. Within a tile each input goes to the nearest tie output with room, 32 inputs an output,
so each tie cell collects the inputs around it. An output nothing uses yet is taken before one the design
already uses for a constant of its own; that net then takes the spare inputs at its end.

**The design's own constants.** Synthesis gives a design one tie cell for all its ones and one for all its
zeros, so a constant net can run all over the fabric: in the 6502 one tie cell holds 280 inputs. With `--tie`
every load of such a net that sits in another tile than its tie cell is taken off it and held, at the same
level, by a tie cell of its own tile. The design's tie cell keeps the loads in its own tile and the ports it
drives. The 6502 has 354 such loads and `arith` 66; afterwards no tie net of either leaves its tile and none
has more than 32 loads. The logic is the same; which tie cell holds an input is not what the netlist says.

**When it cannot be done.** A tile whose tie cells cannot hold its open inputs is an error and no DEF is
written. Both tiles in `fabric/` have enough for a tile with nothing placed on it.

**Measured.** In the same analysis, the inputs OpenROAD reports as unconnected go from 13,378 to 0 for the 6502
and from 56,499 to 0 for the Z80, and the timing figures do not change.

With clock tree, repair and ties together, `arith` and the 6502 on 10 × 10 tiles go through OpenROAD's global
and detailed routing with no violations. The Z80 on 20 × 20 has not been routed.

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
sasic_top on nand2_11x66_10x10: 73 endpoints with hold slack under 0 ns, 73 padded with 73 of the 406 free buffers -> output/6502.hold.json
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
the 6502 was timed with 0.75 ns of extra hold uncertainty: 73 endpoints fail, the worst by 0.089 ns. One pass
puts 73 buffers in front of them; timed again with the same uncertainty no endpoint fails (the worst has
0.004 ns), and setup slack is 13.243 ns before and after. That margin is thin: a padding sized with
`--margin 0.05` would have used two buffers on the worst endpoints.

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

### 5.3 Export to GDS (Optional)

If you have OpenROAD or similar tools:

```bash
# Convert DEF to GDS using your preferred tool
# Example with KLayout:
klayout -zz -r def_to_gds.rb your_design.def -o your_design.gds
```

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

```bash
python3 tools/synth.py \
    --design designs/simple_cpu.v \
    --top sasic_top \
    --liberty structured/fabric/fabric.lib \
    --techmap structured/tech/techmap_2.v \
    --fabric structured/fabric/fabric.yaml \
    --output simple_cpu \
    --flatten \
    --abc-mode area_basic \
    --clock-period 10.0 \
    --verbose
```

**Expected output:**
```
Synthesizing sasic_top...
Flattening hierarchy...
Running ABC...
Mapping to fabric cells...

Fabric capacity:  100000 site-widths
Design area:      1250 site-widths (1.25% utilization)

Output: simple_cpu.json
```

#### Step 3: Place

```bash
sasic place fabric/nand2_11x66.yaml simple_cpu_mapped.json --cols 10 --rows 10 -o simple_cpu.place.json
sasic clock  fabric/nand2_11x66.yaml simple_cpu_mapped.json simple_cpu.place.json -o simple_cpu.clock.json
sasic repair fabric/nand2_11x66.yaml simple_cpu_mapped.json simple_cpu.place.json -o simple_cpu.repair.json
sasic def    fabric/nand2_11x66.yaml simple_cpu_mapped.json simple_cpu.place.json \
    --clock simple_cpu.clock.json --repair simple_cpu.repair.json --tie -o simple_cpu.def
```

**Output** (these lines are `arith`'s; every design has its own numbers):
```
sasic_top on nand2_11x66_10x10: 553 cells placed, wirelength 15.21 mm (52.71 mm before annealing), 553000 moves, 2.3 s -> arith.place.json
sasic_top on nand2_11x66_10x10: clock clk to 11 cells through 1 buffer in 1 level, wire 0.62 mm, latency 330.5 um, skew 41.2 um -> arith.clock.json
sasic_top on nand2_11x66_10x10: 2 nets over the fanout limit of 16, 0 repeated through 0 of the 433 free buffers, 2 constants left to sasic def --tie -> arith.repair.json
sasic_top on nand2_11x66_10x10: 14500 cells, 553 of them the design's, 1 clock buffer, 0 buffers on 0 repeated nets, 18307 open inputs tied, 606 nets -> arith.def
```

---

## Troubleshooting

### Synthesis Issues

#### Problem: "Module 'sasic_top' not found"

**Cause:** Top module name mismatch

**Solution:**
```verilog
// Make sure your module is named exactly:
module sasic_top (...);
```

#### Problem: "Port count mismatch"

**Cause:** Missing or extra ports

**Solution:** Count your ports - must be exactly 122:
- 1 clk
- 1 rst_n
- 40 in_*
- 40 out_*
- 40 oeb_*

#### Problem: "Design exceeds fabric capacity"

**Cause:** Design too large

**Solution:**
1. Use `--abc-mode area_min`
2. Simplify logic
3. Reduce state bits
4. Add `--flatten` to remove hierarchy overhead

#### Problem: "$lut cells remain after mapping"

**Cause:** Complex logic not mappable

**Solution:**
```verilog
// Instead of:
case (sel)
    2'b00: y = a;
    2'b01: y = b;
    default: y = 1'bx;  // ❌ Don't use x
endcase

// Use:
case (sel)
    2'b00: y = a;
    2'b01: y = b;
    default: y = 1'b0;  // ✅ Use definite value
endcase
```

### Placement Issues

#### Problem: "No compatible cell found"

**Cause:** Netlist cell type not in fabric

**Solution:**
1. Check `fabric.lib` for available cells
2. Verify techmap rules in `techmap_2.v`
3. Use `--flatten` during synthesis

#### Problem: "High wirelength warning"

**Cause:** Poor placement quality

**Solution:**
1. Reduce design size
2. Use a different seed or more effort: `--seed 12345`, `--effort 3000`
3. Check for high-fanout nets
4. Add pipeline registers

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
sasic/
├── designs/                    # Your Verilog sources
│   ├── arith.v                # Example: arithmetic design
│   ├── 6502.v                 # Example: 6502 CPU
│   ├── z80.v                  # Example: Z80 CPU
│   └── soc.v                  # Example: SoC design
│
├── structured/                 # Structured ASIC files
│   ├── fabric/                # Fabric definition
│   │   ├── fabric.yaml        # Tile architecture
│   │   ├── fabric.lib         # Cell library
│   │   ├── pins.yaml          # I/O pin placement
│   │   └── fabric_cells.yaml  # All cell instances
│   │
│   ├── tech/                  # Technology files
│   │   ├── techmap_2.v        # Tech mapping rules
│   │   ├── sasic.lib          # Full timing library
│   │   ├── sky130_fd_sc_hd.lef
│   │   └── sky130_fd_sc_hd.tlef
│   │
│   └── designs/               # Synthesized designs
│       ├── arith_mapped.json
│       ├── 6502_mapped.json
│       ├── z80_mapped.json
│       └── soc_mapped.json
│
└── tools/                      # Python tools
    ├── synth.py               # Synthesis wrapper
    └── draw-fp.py
```

### Quick Reference Commands

```bash
# Generate the fabric (one-time setup)
sasic check  fabric/nand2_11x66.yaml
sasic fabric fabric/nand2_11x66.yaml -o output/fabric.def

# Synthesize design
python3 tools/synth.py \
    --design designs/your_design.v \
    --top sasic_top \
    --liberty structured/fabric/fabric.lib \
    --techmap structured/tech/techmap_2.v \
    --fabric structured/fabric/fabric.yaml \
    --output your_design \
    --flatten \
    --verbose

# Place design, build its clock tree, repeat its widest nets, then write the placed fabric as a DEF
sasic place  fabric/nand2_11x66.yaml your_design_mapped.json -o your_design.place.json
sasic clock  fabric/nand2_11x66.yaml your_design_mapped.json your_design.place.json -o your_design.clock.json
sasic repair fabric/nand2_11x66.yaml your_design_mapped.json your_design.place.json -o your_design.repair.json
sasic def    fabric/nand2_11x66.yaml your_design_mapped.json your_design.place.json \
    --clock your_design.clock.json --repair your_design.repair.json --tie -o your_design.def
```

### Fabric Specifications

| Parameter | Value |
|-----------|-------|
| Technology | SkyWater 130nm HD |
| Die Size | 1003.6µm × 989.2µm |
| Core Size | 993.6µm × 979.2µm |
| Tile Grid | 36 × 90 = 3,240 tiles |
| Tile Size | 27.6µm × 10.88µm |
| Site Size | 0.46µm × 2.72µm |
| Total Cells | ~220,000 |
| Functional Cells | ~100,000 |
| I/O Pins | 122 (40 tri-state groups + clk + rst_n) |
| Routing Layers | met2 (vertical), met3 (horizontal) |
| Maximum Design Size | ~70,000 cells (70% utilization) |
| Target Frequency | 50-200 MHz |

---

## Appendix: Tool Reference

### synth.py

**Purpose:** Yosys synthesis wrapper with techmap filtering

**Usage:**
```bash
python3 synth.py [OPTIONS]
```

**Key Options:**
- `--design`: Input Verilog file(s)
- `--top`: Top module name
- `--liberty`: Liberty library for ABC
- `--techmap`: Technology mapping file
- `--fabric`: Fabric YAML for capacity check
- `--output`: Output basename
- `--flatten`: Flatten hierarchy
- `--abc-mode`: ABC optimization mode
- `--clock-period`: Clock period in ns

### sasic

**Purpose:** Check a tile description, build a fabric DEF (rows, cells, pins) from it, place a synthesized
design on the fabric and write the placed fabric as a DEF

**Usage:**
```bash
sasic check  TILE.yaml
sasic fabric TILE.yaml -o FABRIC.def \
    [--cols N] [--rows M] \
    [--margin-sites 10] [--margin-rows 2] [--rings] \
    [--no-power] [--name NAME]
sasic place  TILE.yaml NETLIST.json -o PLACEMENT.json \
    [--cols N] [--rows M] [--margin-sites 10] [--margin-rows 2] [--rings] \
    [--top MODULE] [--seed 1] [--effort 1000 | --seconds S]
sasic clock  TILE.yaml NETLIST.json PLACEMENT.json -o CLOCK.json \
    [--fanout 16] [--max-skew UM] [--max-latency UM] [--buffer-delay UM] [--top MODULE]
sasic repair TILE.yaml NETLIST.json PLACEMENT.json -o REPAIR.json [--max-fanout 16] [--top MODULE]
sasic def    TILE.yaml NETLIST.json PLACEMENT.json -o PLACED.def \
    [--clock CLOCK.json] [--repair REPAIR.json] [--tie] [--no-power] [--top MODULE]
```

---

**Document Version:** 1.0
**Last Updated:** 2026-03-21
**Compatible with:** SASIC v7.2, SkyWater 130nm HD PDK
