"""Hold padding: spare buffers in front of every endpoint that a timer reports as failing hold.

A flip-flop fails hold when its data changes too soon after the clock edge. The cure is delay: the endpoint is
taken off its net and a chain of the fabric's spare buffers is put between the net and the endpoint. Only that
endpoint is slowed; the net's other loads see what they saw.

Which endpoints fail is a timer's to say, not this package's. ``read_slacks`` takes its answer as text, one
endpoint and its hold slack in ns to a line::

    $flatten\\CPU.$auto$ff.cc:337:slice$1215/D -0.0887

A log is fine too: when it has lines that begin ``@@ hold_violation``, those are read and the rest is skipped.
OpenROAD drops the backslashes of an instance name, so names are compared without them.

The padding is a list of endpoints and, for each, its buffers in the order the signal passes them. A buffer
keeps its fabric cell's name. Netlist and placement are not changed; ``sasic def --hold`` writes the chains.

What a buffer adds to a path is an estimate here (``PER_BUFFER``), so the timer has the last word: time the
padded design again, and give what still fails back to ``pad_hold`` with the padding so far, which it adds to.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass

from .fabric import Fabric
from .netlist import Netlist
from .pins import Pin
from .place import centre, clock_nets
from .repair import Repair, driver, free_buffers

# what one buffer and its wire add to a path, in ns, unless told otherwise (sky130_fd_sc_hd__buf_2, typical)
PER_BUFFER = 0.1
# buffers in front of one endpoint at most
MAX_PAD = 8

Term = tuple  # (instance or fabric cell, pin), or (None, port)


class HoldError(ValueError):
    """Slacks that cannot be read, or a padding that is not one of this design as placed."""


@dataclass(frozen=True)
class Hold:
    per_buffer: float
    # (instance, pin) -> the buffers in front of it, as fabric cells, in the order the signal passes them
    pads: dict[tuple[str, str], list[str]]

    def buffers(self) -> list[str]:
        return [b for chain in self.pads.values() for b in chain]


def read_slacks(path: str) -> dict[str, float]:
    """Endpoint -> hold slack in ns, the worst when an endpoint is named twice."""
    with open(path) as f:
        lines = [line.split() for line in f.read().splitlines()]
    tagged = [t[2:] for t in lines if t[:2] == ["@@", "hold_violation"]]
    if not tagged:
        tagged = [t for t in lines if t and not t[0].startswith("#")]
    out: dict[str, float] = {}
    for t in tagged:
        try:
            if len(t) != 2:
                raise ValueError
            slack = float(t[1])
        except ValueError:
            raise HoldError(f"{path}: expected an endpoint and its hold slack in ns, not {' '.join(t)!r}") from None
        out[t[0]] = min(slack, out.get(t[0], slack))
    return out


def _plain(name: str) -> str:
    return name.replace("\\", "")


def _free(fabric: Fabric, pl: dict[str, str], repair: Repair | None, netlist: Netlist) -> set[str]:
    return set(free_buffers(fabric, pl)) - (set(repair.buffers(netlist)) if repair else set())


def pad_hold(fabric: Fabric, pins: list[Pin], netlist: Netlist, pl: dict[str, str], slacks: dict[str, float],
             repair: Repair | None = None, per_buffer: float = PER_BUFFER, margin: float = 0.0,
             most: int = MAX_PAD, base: Hold | None = None) -> tuple[Hold, list[tuple[str, float, int | str]]]:
    """Pads every endpoint whose slack is under ``margin``, the worst first, with enough buffers to bring it up
    to the margin at ``per_buffer`` ns each (``most`` at most): the free buffer cells nearest the endpoint.

    Returns the padding and a report, one entry an endpoint under the margin: (endpoint, slack, buffers added),
    or (endpoint, slack, why it was left). A buffer a repair uses is not free. With ``base``, a padding made
    before, the slacks are those of the design as padded by it: the new buffers come on top of its own, and an
    endpoint it padded gets its new ones ahead of the ones it has."""
    if per_buffer <= 0 or most < 1:
        raise HoldError(f"a buffer's delay has to be above 0 ns and the most buffers at least 1, not {per_buffer} and {most}")
    types = fabric.tile.celltypes
    if fabric.tile.buffer is None:
        raise HoldError(f"{fabric.tile.path}: no cell type is marked buffer: true, so there is nothing to pad with")
    known: dict[str, list[str]] = {}
    for inst in netlist.cells:
        known.setdefault(_plain(inst), []).append(inst)
    net_of = {t: name for name, terms in netlist.nets.items() for t in terms}
    clocks = clock_nets(pins, netlist)
    pads: dict[tuple[str, str], list[str]] = {t: list(chain) for t, chain in base.pads.items()} if base else {}
    free = _free(fabric, pl, repair, netlist) - {b for chain in pads.values() for b in chain}
    seen: set[tuple[str, str]] = set()
    report: list[tuple[str, float, int | str]] = []
    for end, slack in sorted(slacks.items(), key=lambda kv: (kv[1], kv[0])):
        if slack >= margin:
            continue
        name, _, pin = end.rpartition("/")
        insts = known.get(_plain(name), [])
        if len(insts) != 1:
            report.append((end, slack, "it is not a pin of a cell of the design" if not insts
                           else "two cells of the design have that name without its backslashes"))
            continue
        term = (insts[0], pin)
        if pin not in types[netlist.cells[insts[0]]].inputs:
            report.append((end, slack, "it is not an input"))
        elif term in seen:
            continue
        elif term not in net_of or driver(fabric, netlist, netlist.nets[net_of[term]]) is None:
            report.append((end, slack, "nothing drives it"))
        elif net_of[term] in clocks:
            report.append((end, slack, "it is on the clock"))
        elif len(pads.get(term, ())) >= most:
            report.append((end, slack, f"it has {most} buffers in front of it already"))
        elif not free:
            report.append((end, slack, "no buffer is free"))
        else:
            seen.add(term)
            want = min(most - len(pads.get(term, ())), max(1, math.ceil((margin - slack) / per_buffer - 1e-9)))
            x, y = centre(fabric, fabric.cells[pl[insts[0]]])

            def far(b):
                bx, by = centre(fabric, fabric.cells[b])
                return (abs(bx - x) + abs(by - y), b)

            near = sorted(free, key=far)[:want]
            free -= set(near)
            # the signal passes the farthest first and enters the endpoint from the nearest
            pads[term] = near[::-1] + pads.get(term, [])
            report.append((end, slack, len(near)))
    return Hold(per_buffer, pads), report


def pad_nets(fabric: Fabric, nets: dict[str, list[Term]], hold: Hold) -> dict[str, list[Term]]:
    """The nets with every padded endpoint behind its buffers: it leaves its net, the first buffer takes its
    place there, and each buffer drives a net of its own, named after the net and the buffer, right after it."""
    buf = fabric.tile.buffer
    in_pin = next(p for p, kind in buf.pins.items() if kind == "input")
    out_pin = next(p for p, kind in buf.pins.items() if kind == "output")
    where = {t: name for name, terms in nets.items() for t in terms if t in hold.pads}
    taken = set(nets)
    out: dict[str, list[Term]] = {}
    for name, terms in nets.items():
        out[name] = [(hold.pads[t][0], in_pin) if where.get(t) == name else t for t in terms]
        for t in terms:
            if where.get(t) != name:
                continue
            chain = hold.pads[t]
            for k, b in enumerate(chain):
                piece, n = f"{name}_{b}", 0
                while piece in taken:
                    n += 1
                    piece = f"{name}_{b}_{n}"
                taken.add(piece)
                out[piece] = [(b, out_pin), (chain[k + 1], in_pin) if k + 1 < len(chain) else t]
    return out


def check_hold(fabric: Fabric, pins: list[Pin], netlist: Netlist, pl: dict[str, str], hold: Hold,
               repair: Repair | None = None) -> list[str]:
    """What is wrong with a padding, one line each. A sound one names driven inputs of the design's cells, none
    on the clock, each behind free buffer cells that nothing else uses."""
    if fabric.tile.buffer is None:
        return [f"the tile {fabric.tile.name} has no buffer cell type"]
    types = fabric.tile.celltypes
    free = _free(fabric, pl, repair, netlist)
    net_of = {t: name for name, terms in netlist.nets.items() for t in terms}
    clocks = clock_nets(pins, netlist)
    errs, used = [], set()
    for (inst, pin), chain in hold.pads.items():
        end = f"{inst}/{pin}"
        if inst not in netlist.cells or pin not in types[netlist.cells[inst]].inputs:
            errs.append(f"{end} is not an input of a cell of the design")
        elif (inst, pin) not in net_of or driver(fabric, netlist, netlist.nets[net_of[inst, pin]]) is None:
            errs.append(f"{end}: nothing drives it")
        elif net_of[inst, pin] in clocks:
            errs.append(f"{end} is on the clock")
        if not chain:
            errs.append(f"{end} has no buffer in front of it")
        for b in chain:
            if b in used:
                errs.append(f"{end}: {b} already pads another endpoint or comes twice")
            elif b not in free:
                errs.append(f"{end}: {b} is not a free buffer cell of the fabric")
            used.add(b)
    return errs


def write_hold(path: str, netlist: Netlist, hold: Hold) -> None:
    """The padding as JSON: each endpoint as cell and pin, with its buffers in the order the signal passes them."""
    doc = {"design": netlist.name, "per_buffer": hold.per_buffer,
           "pads": [{"cell": inst, "pin": pin, "buffers": chain} for (inst, pin), chain in hold.pads.items()]}
    with open(path, "w") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")


def read_hold(path: str, fabric: Fabric, pins: list[Pin], netlist: Netlist, pl: dict[str, str],
              repair: Repair | None = None) -> Hold:
    """The padding a file holds, checked against the fabric, the design, its placement and its repair."""
    with open(path) as f:
        try:
            doc = json.load(f)
        except ValueError as e:
            raise HoldError(f"{path}: not JSON ({e})") from None
    try:
        if doc["design"] != netlist.name:
            raise HoldError(f"{path}: made for {doc['design']}, not for {netlist.name}")
        hold = Hold(float(doc["per_buffer"]),
                    {(str(p["cell"]), str(p["pin"])): [str(b) for b in p["buffers"]] for p in doc["pads"]})
    except (KeyError, TypeError, ValueError) as e:
        if isinstance(e, HoldError):
            raise
        raise HoldError(f"{path}: not a padding written by sasic hold") from None
    if len(hold.pads) != len(doc["pads"]):
        raise HoldError(f"{path}: an endpoint is padded twice")
    errs = check_hold(fabric, pins, netlist, pl, hold, repair)
    if errs:
        raise HoldError(f"{path}: not a padding of {netlist.name} as placed: " + "; ".join(errs[:3]))
    return hold
