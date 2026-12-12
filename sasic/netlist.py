"""A design's gate-level netlist, read from the JSON Yosys writes (``write_json``; the ``*_mapped.json`` of
tools/synth.py), or from structural Verilog when the file's name ends in .v, .vg or .sv (see verilog.py).

Every bit of a net gets one name: the port it is on if any, else the wire Yosys names it by, a name the design's
author gave before one Yosys made up. A bit of a wider port or wire is ``name[index]``.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

DIRECTIONS = {"input": "INPUT", "output": "OUTPUT", "inout": "INOUT"}
# the endings of a file that is read as structural Verilog; any other file is read as Yosys JSON
VERILOG = (".v", ".vg", ".sv")


class NetlistError(ValueError):
    """A netlist that cannot be used; the message names the file and what is wrong in it."""


@dataclass(frozen=True)
class Netlist:
    name: str  # the top module
    path: str
    cells: dict[str, str]  # instance -> cell type
    ports: dict[str, str]  # port -> INPUT, OUTPUT or INOUT
    # net -> what it joins: (instance, pin) for a pin of a cell, (None, port) for one of the design's own ports
    nets: dict[str, list[tuple[str | None, str]]]


def _bit_names(name: str, node: dict) -> list[str]:
    """The name of each bit of a port or wire, in the order of its ``bits``."""
    n = len(node["bits"])
    if n == 1 and "offset" not in node:
        return [name]
    first = node.get("offset", 0)
    index = range(first + n - 1, first - 1, -1) if node.get("upto") else range(first, first + n)
    return [f"{name}[{i}]" for i in index]


def _top(doc: dict, top: str | None, path: str) -> str:
    modules = doc.get("modules")
    if not isinstance(modules, dict) or not modules:
        raise NetlistError(f"{path}: no modules, is this a Yosys JSON netlist (write_json)?")
    if top is not None:
        if top not in modules:
            raise NetlistError(f"{path}: no module {top}, it has {', '.join(sorted(modules))}")
        return top
    marked = [m for m, node in modules.items() if int(str(node.get("attributes", {}).get("top", 0)), 2)]
    with_cells = [m for m, node in modules.items() if node.get("cells")]
    for found in (marked, with_cells):
        if len(found) == 1:
            return found[0]
    raise NetlistError(f"{path}: cannot tell which module is the design, name one of {', '.join(sorted(modules))}")


def load_netlist(path: str, top: str | None = None) -> Netlist:
    """The module ``top`` of a netlist, Yosys JSON or structural Verilog by the file's name: the one Yosys marked
    as top, or the one no other module uses, when ``top`` is not given."""
    if path.lower().endswith(VERILOG):
        from .verilog import load_verilog
        return load_verilog(path, top)
    with open(path) as f:
        try:
            doc = json.load(f)
        except json.JSONDecodeError as e:
            raise NetlistError(f"{path}: not JSON ({e})") from None
    name = _top(doc, top, path)
    mod = doc["modules"][name]

    # one name per bit: ports first, then wires the author named, then Yosys's own
    net_of: dict[int, str] = {}
    taken: set[str] = set()

    def name_bits(wire: str, node: dict):
        for bit, bit_name in zip(node["bits"], _bit_names(wire, node)):
            if isinstance(bit, int) and bit not in net_of:
                if bit_name in taken:
                    bit_name = f"{bit_name}${bit}"
                net_of[bit] = bit_name
                taken.add(bit_name)

    ports: dict[str, str] = {}
    nets: dict[str, list[tuple[str | None, str]]] = {}
    for port, node in mod.get("ports", {}).items():
        if node.get("direction") not in DIRECTIONS:
            raise NetlistError(f"{path}: port {port} has direction {node.get('direction')!r}")
        name_bits(port, node)
        for bit, bit_name in zip(node["bits"], _bit_names(port, node)):
            ports[bit_name] = DIRECTIONS[node["direction"]]
            if not isinstance(bit, int):
                raise NetlistError(f"{path}: port {bit_name} is the constant {bit}; "
                                   "constants have to come from tie cells (yosys hilomap)")
            nets.setdefault(net_of[bit], []).append((None, bit_name))
    wires = mod.get("netnames", {})
    for hidden in (0, 1):
        for wire, node in wires.items():
            if bool(node.get("hide_name", 0)) == bool(hidden):
                name_bits(wire, node)

    cells: dict[str, str] = {}
    for inst, node in mod.get("cells", {}).items():
        cells[inst] = node["type"]
        for pin, bits in node.get("connections", {}).items():
            for bit, pin_name in zip(bits, _bit_names(pin, {"bits": bits})):
                if bit in ("0", "1"):
                    raise NetlistError(f"{path}: pin {pin_name} of {inst} is the constant {bit}; "
                                       "constants have to come from tie cells (yosys hilomap)")
                if not isinstance(bit, int):
                    # x or z: the pin is left open
                    continue
                if bit not in net_of:
                    net_of[bit] = f"$net${bit}"
                nets.setdefault(net_of[bit], []).append((inst, pin_name))
    return Netlist(name=name, path=path, cells=cells, ports=ports, nets=nets)
