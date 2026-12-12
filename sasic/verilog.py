"""A design's gate-level netlist, read from structural Verilog: what ``write_verilog`` of Yosys or OpenROAD
writes once a design is mapped to cells.

What is read is one flat module: its ports, its wires, cell instances with named connections
(``.A(n1)``), and ``assign`` between nets, which makes them one net. Vectors, bit and part selects,
concatenations and escaped names (``\\name``) are understood. Anything that is logic rather than wiring
(``always``, expressions, gate primitives, connections by position, instances of other modules) is refused with
its line.

Names come out as the Yosys JSON reader gives them, so a design reads the same from either file: a bit of a
vector is ``name[index]``, an escaped name loses its backslash, and a net with several names takes a port's
first, then one its author gave, then one a tool made up (a name that begins with ``$``).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .netlist import DIRECTIONS, Netlist, NetlistError

TOKEN = re.compile(r"""
    (?P<skip>\s+|//[^\n]*|/\*.*?\*/|\(\*(?!\s*\)).*?\*\))
  | (?P<esc>\\\S+)
  | (?P<str>"(?:[^"\\]|\\.)*")
  | (?P<num>\d*'[sS]?[bBoOdDhH][0-9a-fA-FxXzZ_?]+|\d+)
  | (?P<id>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<sym>[()\[\]{},;.:=\#-])
  | (?P<other>.)
""", re.S | re.X)

# words that begin something this reader does not take: logic, not wiring
LOGIC = {"always", "initial", "reg", "parameter", "localparam", "defparam", "specify", "function", "task",
         "generate", "genvar", "integer", "primitive", "and", "or", "not", "buf", "nand", "nor", "xor", "xnor",
         "supply0", "supply1"}
WIRES = {"wire", "tri"}
DIGIT_BITS = {"b": 1, "o": 3, "h": 4}
CONST = "\0"  # the nets 0 and 1, which no wire can be named as


@dataclass
class _Module:
    name: str
    line: int
    ports: list[str] = field(default_factory=list)
    direction: dict[str, str] = field(default_factory=dict)
    ranges: dict[str, tuple[int, int] | None] = field(default_factory=dict)  # in the order declared
    assigns: list[tuple[object, object, int]] = field(default_factory=list)
    insts: list[tuple[str, str, dict[str, object], int]] = field(default_factory=list)


class _Parser:
    def __init__(self, text: str, path: str):
        self.path = path
        self.toks: list[tuple[str, str, int]] = []
        pos, line = 0, 1
        while pos < len(text):
            m = TOKEN.match(text, pos)  # something always matches: any other character is a token of its own
            kind = m.lastgroup
            if kind == "esc":
                self.toks.append(("id", m.group()[1:], line))
            elif kind != "skip":
                self.toks.append((kind, m.group(), line))
            line += m.group().count("\n")
            pos = m.end()
        self.k = 0

    # ---- tokens
    def fail(self, what: str, line: int | None = None):
        if line is None:
            line = self.toks[min(self.k, len(self.toks) - 1)][2] if self.toks else 1
        raise NetlistError(f"{self.path}:{line}: {what}")

    def peek(self) -> str | None:
        return self.toks[self.k][1] if self.k < len(self.toks) else None

    def kind(self) -> str | None:
        return self.toks[self.k][0] if self.k < len(self.toks) else None

    def take(self) -> str:
        if self.k >= len(self.toks):
            self.fail("the file ends in the middle of a module")
        self.k += 1
        return self.toks[self.k - 1][1]

    def expect(self, sym: str):
        if self.peek() != sym:
            self.fail(f"expected {sym!r}, not {self.peek()!r}" if self.peek() is not None else f"expected {sym!r} at the end")
        self.k += 1

    def accept(self, sym: str) -> bool:
        if self.peek() == sym and self.kind() != "str":
            self.k += 1
            return True
        return False

    def name(self, what: str) -> str:
        if self.kind() != "id":
            self.fail(f"expected {what}, not {self.peek()!r}")
        return self.take()

    def integer(self) -> int:
        sign = -1 if self.accept("-") else 1
        if self.kind() != "num" or not self.peek().isdigit():
            self.fail(f"expected a number, not {self.peek()!r}")
        return sign * int(self.take())

    def skip_parens(self):
        """past a ( ... ) whatever is in it"""
        self.expect("(")
        depth = 1
        while depth:
            t = self.take()
            depth += (t == "(") - (t == ")")

    # ---- grammar
    def modules(self) -> dict[str, _Module]:
        out: dict[str, _Module] = {}
        while self.k < len(self.toks):
            line = self.toks[self.k][2]
            if self.take() != "module":
                self.fail(f"expected a module, not {self.toks[self.k - 1][1]!r}; is this a structural Verilog netlist?", line)
            m = self.module(line)
            if m.name in out:
                self.fail(f"module {m.name} is there twice", line)
            out[m.name] = m
        return out

    def net_type(self):
        """past the wire, tri or reg and the signed that may follow a direction"""
        if self.peek() in WIRES | {"reg"}:
            self.take()
        self.accept("signed")

    def vector(self) -> tuple[int, int] | None:
        if not self.accept("["):
            return None
        msb = self.integer()
        self.expect(":")
        lsb = self.integer()
        self.expect("]")
        return msb, lsb

    def declare(self, m: _Module, name: str, rng: tuple[int, int] | None):
        # a port may be declared again as a wire; a range, once given, stays
        if m.ranges.get(name) is None:
            m.ranges[name] = rng
        elif rng is not None and rng != m.ranges[name]:
            self.fail(f"{name} is declared as [{rng[0]}:{rng[1]}] and as [{m.ranges[name][0]}:{m.ranges[name][1]}]")

    def module(self, line: int) -> _Module:
        m = _Module(self.name("the module's name"), line)
        if self.accept("#"):
            self.skip_parens()
        if self.accept("("):
            direction, rng = None, None
            while not self.accept(")"):
                if self.peek() in DIRECTIONS:
                    direction = self.take()
                    self.net_type()
                    rng = self.vector()
                port = self.name("a port")
                m.ports.append(port)
                if direction:
                    m.direction[port] = direction
                    self.declare(m, port, rng)
                if not self.accept(","):
                    self.expect(")")
                    break
        self.expect(";")
        while not self.accept("endmodule"):
            word = self.peek()
            if word is None:
                self.fail(f"the file ends in the middle of a module: {m.name} has no endmodule")
            if word in DIRECTIONS or word in WIRES:
                self.take()
                if word in DIRECTIONS:
                    self.net_type()
                else:
                    self.accept("signed")
                rng = self.vector()
                while True:
                    at = self.toks[self.k][2]
                    name = self.name("a name")
                    self.declare(m, name, rng)
                    if word in DIRECTIONS:
                        m.direction[name] = word
                    if self.accept("="):
                        m.assigns.append((("id", name), self.expr(), at))
                    if not self.accept(","):
                        break
                self.expect(";")
            elif word == "assign":
                self.take()
                while True:
                    at = self.toks[self.k][2]
                    lhs = self.expr()
                    self.expect("=")
                    m.assigns.append((lhs, self.expr(), at))
                    if not self.accept(","):
                        break
                if self.peek() != ";":
                    self.fail(f"{self.peek()!r} in an assign: only net = net is read, a gate-level netlist has its "
                              "logic in cells")
                self.expect(";")
            elif word in LOGIC or self.kind() != "id":
                self.fail(f"{word!r}: only a gate-level netlist can be read (cells with named connections, wires "
                          "and assigns between nets)")
            else:
                self.instances(m)
        return m

    def instances(self, m: _Module):
        typ = self.take()
        if self.accept("#"):
            self.skip_parens()
        while True:
            at = self.toks[self.k][2]
            inst = self.name(f"the name of an instance of {typ}")
            if self.peek() == "[":
                self.fail(f"{inst} is an array of instances, which is not read")
            self.expect("(")
            conn: dict[str, object] = {}
            while not self.accept(")"):
                if not self.accept("."):
                    self.fail(f"{inst} is connected by position; connections have to name their pins, as in .A(n1)")
                pin = self.name("a pin")
                if pin in conn:
                    self.fail(f"{inst} has pin {pin} twice")
                self.expect("(")
                conn[pin] = None if self.peek() == ")" else self.expr()
                self.expect(")")
                if not self.accept(","):
                    self.expect(")")
                    break
            m.insts.append((typ, inst, conn, at))
            if not self.accept(","):
                break
        self.expect(";")

    def expr(self):
        if self.accept("{"):
            parts = [self.expr()]
            if self.peek() == "{":
                self.fail("a replication {n{...}} is not read")
            while self.accept(","):
                parts.append(self.expr())
            self.expect("}")
            return ("cat", parts)
        if self.kind() == "num":
            return ("const", _const(self.take()))
        if self.kind() != "id":
            self.fail(f"expected a net, not {self.peek()!r}; only a gate-level netlist can be read, with its logic "
                      "in cells")
        name = self.take()
        if self.accept("["):
            msb = self.integer()
            lsb = self.integer() if self.accept(":") else None
            self.expect("]")
            return ("bit", name, msb) if lsb is None else ("part", name, msb, lsb)
        return ("id", name)


def _const(text: str) -> list[str]:
    """the bits of a Verilog number, the highest first"""
    if "'" not in text:
        return list(format(int(text), "032b"))
    size, rest = text.split("'")
    rest = rest.lstrip("sS")
    base, digits = rest[0].lower(), rest[1:].replace("_", "").lower().replace("?", "z")
    if base == "d":
        bits = list(format(int(digits), "b")) if digits.isdigit() else ["x"]
    else:
        n = DIGIT_BITS[base]
        bits = [b for d in digits for b in ([d] * n if d in "xz" else format(int(d, 16), f"0{n}b"))]
    width = int(size) if size else max(32, len(bits))
    pad = bits[0] if bits[0] in "xz" else "0"
    return ([pad] * (width - len(bits)) + bits)[-width:]


def _span(msb: int, lsb: int) -> range:
    return range(msb, lsb - 1, -1) if msb >= lsb else range(msb, lsb + 1)


def _bit(name: str, index: int | None) -> str:
    return name if index is None else f"{name}[{index}]"


def _top(modules: dict[str, _Module], top: str | None, path: str) -> str:
    if top is not None:
        if top not in modules:
            raise NetlistError(f"{path}: no module {top}, it has {', '.join(sorted(modules))}")
        return top
    used = {typ for m in modules.values() for typ, _, _, _ in m.insts}
    roots = [name for name in modules if name not in used]
    if len(roots) != 1:
        raise NetlistError(f"{path}: cannot tell which module is the design, name one of {', '.join(sorted(modules))}")
    return roots[0]


def load_verilog(path: str, top: str | None = None) -> Netlist:
    """The module ``top`` of a structural Verilog netlist: the one no other module uses when ``top`` is not
    given."""
    with open(path) as f:
        parser = _Parser(f.read(), path)
    modules = parser.modules()
    if not modules:
        raise NetlistError(f"{path}: no module, is this a structural Verilog netlist?")
    m = modules[_top(modules, top, path)]
    where = lambda line, what: NetlistError(f"{path}:{line}: {what}")

    def expand(e, line: int) -> list[str]:
        """the bits of an expression, the highest first: net bits by name, constants as CONST + 0, 1, x or z"""
        if e[0] == "const":
            return [CONST + b for b in e[1]]
        if e[0] == "cat":
            return [b for part in e[1] for b in expand(part, line)]
        name = e[1]
        if name not in m.ranges:
            if e[0] != "id":
                raise where(line, f"{name} is not declared, so it has no bit {e[2]}")
            m.ranges[name] = None  # a net nothing declares is one bit wide
        rng = m.ranges[name]
        if e[0] == "id":
            return [name] if rng is None else [_bit(name, i) for i in _span(*rng)]
        if rng is None:
            raise where(line, f"{name} is one bit wide, so it has no bit {e[2]}")
        wanted = [e[2]] if e[0] == "bit" else list(_span(e[2], e[3]))
        if e[0] == "part" and (e[2] >= e[3]) != (rng[0] >= rng[1]) and e[2] != e[3]:
            raise where(line, f"{name}[{e[2]}:{e[3]}] runs the other way than {name}[{rng[0]}:{rng[1]}]")
        for i in wanted:
            if i not in _span(*rng):
                raise where(line, f"{name}[{rng[0]}:{rng[1]}] has no bit {i}")
        return [_bit(name, i) for i in wanted]

    for port in m.ports:
        if port not in m.direction:
            raise where(m.line, f"port {port} of {m.name} is neither input, output nor inout")
    for typ, inst, _, line in m.insts:
        if typ in modules:
            raise where(line, f"{inst} is an instance of the module {typ}; flatten the design first (yosys flatten)")

    # nets that an assign joins are one net, named by the best of their names
    parent: dict[str, str] = {}
    rank: dict[str, tuple[int, int]] = {CONST + "0": (-1, 0), CONST + "1": (-1, 1)}

    def find(b: str) -> str:
        parent.setdefault(b, b)
        while parent[b] != b:
            parent[b] = parent[parent[b]]
            b = parent[b]
        return b

    def rate(name: str, base: int):
        for b in expand(("id", name), m.line):
            rank.setdefault(b, (base, len(rank)))

    for port in m.ports:
        rate(port, 0)
    for name in list(m.ranges):
        rate(name, 2 if name.startswith("$") else 1)
    expanded = []
    for lhs, rhs, line in m.assigns:
        left, right = expand(lhs, line), expand(rhs, line)
        if any(b.startswith(CONST) for b in left):
            raise where(line, "an assign to a constant")
        if len(left) != len(right):
            raise where(line, f"an assign of {len(right)} bits to {len(left)}")
        expanded.append((left, right))
    conns = [(typ, inst, {pin: None if e is None else expand(e, line) for pin, e in conn.items()}, line)
             for typ, inst, conn, line in m.insts]
    for name in list(m.ranges):
        rate(name, 2 if name.startswith("$") else 1)  # the nets nothing declared, which expand found
    for left, right in expanded:
        for a, b in zip(left, right):
            if b in (CONST + "x", CONST + "z"):
                continue
            a, b = find(a), find(b)
            if a != b:
                keep, drop = sorted((a, b), key=lambda n: rank[n])
                parent[drop] = keep

    ports: dict[str, str] = {}
    nets: dict[str, list[tuple[str | None, str]]] = {}
    for port in m.ports:
        for b in reversed(expand(("id", port), m.line)):
            ports[b] = DIRECTIONS[m.direction[port]]
            net = find(b)
            if net.startswith(CONST):
                raise NetlistError(f"{path}: port {b} is the constant {net[1]}; "
                                   "constants have to come from tie cells (yosys hilomap)")
            nets.setdefault(net, []).append((None, b))
    cells: dict[str, str] = {}
    for typ, inst, conn, line in conns:
        if inst in cells:
            raise where(line, f"two cells are named {inst}")
        cells[inst] = typ
        for pin, bits in conn.items():
            if bits is None:
                continue
            for i, b in enumerate(reversed(bits)):
                pin_name = pin if len(bits) == 1 else f"{pin}[{i}]"
                if b in (CONST + "x", CONST + "z"):
                    continue  # the pin is left open
                net = find(b)
                if net.startswith(CONST):
                    raise NetlistError(f"{path}: pin {pin_name} of {inst} is the constant {net[1]}; "
                                       "constants have to come from tie cells (yosys hilomap)")
                nets.setdefault(net, []).append((inst, pin_name))
    return Netlist(name=m.name, path=path, cells=cells, ports=ports, nets=nets)
