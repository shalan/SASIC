"""Verilog output: the fabric with a design placed on it, as a structural netlist.

It is the netlist of the DEF that ``placed_def`` writes for the same arguments: one module with the fabric's
pins as its ports and every cell of the fabric as an instance, the ones the design uses under its instance
names, on the DEF's nets. A tool that wants a netlist beside a layout (a timer, a simulator, a flow that loads
a netlist and takes the placement from a DEF) reads this file.

A net takes the name of the port it is on. A name that is not a plain Verilog identifier is written escaped
(``\\name`` and a space), which is also how a bit of a design's bus is written: ``\\count[3]``. The cells'
supply pins are not connected, as in the netlists synthesis writes.
"""
from __future__ import annotations

import re

from .clock import ClockSpec, Tree
from .defout import bare, design_nets, placed_names, unused_pins
from .fabric import Fabric
from .hold import Hold
from .netlist import Netlist
from .pins import Pin
from .place import PlacementError
from .repair import Repair
from .treewires import Wires, unrouted

PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
# plain names that Verilog reads as something else
KEYWORDS = {"always", "and", "assign", "begin", "buf", "case", "else", "end", "endcase", "endmodule", "for",
            "function", "if", "initial", "inout", "input", "integer", "module", "nand", "nor", "not", "or",
            "output", "parameter", "reg", "signed", "supply0", "supply1", "task", "tri", "wire", "xnor", "xor"}
DIRECTIONS = {"INPUT": "input", "OUTPUT": "output", "INOUT": "inout"}


def identifier(name: str) -> str:
    """A name as Verilog spells it: as it is when it is a plain identifier, else escaped."""
    if PLAIN.fullmatch(name) and name not in KEYWORDS:
        return name
    if not name or any(c.isspace() for c in name):
        raise PlacementError(f"the name {name!r} cannot be written in Verilog: it is empty or has a space in it")
    return f"\\{name} "


def placed_verilog(fabric: Fabric, pins: list[Pin], netlist: Netlist, pl: dict[str, str],
                   clock: tuple[ClockSpec, Tree] | None = None, repair: Repair | None = None, tie: bool = False,
                   hold: Hold | None = None, wires: Wires | None = None) -> str:
    """The netlist of the fabric with the design on it, for the same clock tree, repair, tie-off, hold padding
    and wires of the fabric's clock tree as the DEF it goes with (see defout.placed_def)."""
    name_of, _, spare = placed_names(fabric, pins, netlist, pl)
    nets = design_nets(fabric, netlist, pl, clock, repair, tie, hold, wires)
    unused_pins(spare, nets, netlist.name)

    # a net is called by a port it is on, an input before an output; any other port on it is joined to that one
    direction = {p.name: p.direction for p in pins}
    wire_of: dict[str, str] = {}
    joined: list[tuple[str, str]] = []
    for net, terms in nets.items():
        ports = sorted((pin for inst, pin in terms if inst is None), key=lambda p: direction[p] != "INPUT")
        wire_of[net] = ports[0] if ports else net
        joined += [(port, ports[0]) for port in ports[1:]]
    port_names = set(direction)
    seen: dict[str, str] = {}
    for net, wire in wire_of.items():
        if wire in seen:
            raise PlacementError(f"{netlist.name}: the nets {seen[wire]} and {net} would both be called {wire} "
                                 "in the netlist")
        seen[wire] = net

    conn: dict[str, list[tuple[str, str]]] = {}
    for net, terms in nets.items():
        for inst, pin in terms:
            if inst is not None:
                conn.setdefault(inst, []).append((pin, wire_of[net]))

    out = [f"// {netlist.name} on {fabric.name}: {len(fabric.cells)} cells, {len(pl)} of them the design's",
           f"module {identifier(netlist.name)} ("]
    out += [f"  {identifier(p.name)}{',' if k < len(pins) - 1 else ''}" for k, p in enumerate(pins)]
    out.append(");")
    out += [f"  {DIRECTIONS[p.direction]} {identifier(p.name)};" for p in pins]
    out += [f"  wire {identifier(wire)};" for wire in wire_of.values() if wire not in port_names]
    out += [f"  assign {identifier(a)} = {identifier(b)};" for a, b in joined]
    for cell in fabric.cells.values():
        inst = name_of.get(cell.name, cell.name)
        pins_of = ", ".join(f".{identifier(pin)}({identifier(wire)})" for pin, wire in conn.get(inst, []))
        out.append(f"  {identifier(cell.type)} {identifier(inst)} ({pins_of});")
    out.append("endmodule")
    return "\n".join(out) + "\n"


def tree_verilog(fabric: Fabric, pins: list[Pin], name: str | None = None, tie: bool = True) -> str:
    """The netlist of the fabric with no design on it and the nets of its own clock tree (see defout.tree_def)."""
    return placed_verilog(fabric, pins, bare(name or fabric.name), {}, tie=tie, wires=unrouted(fabric, pins))
