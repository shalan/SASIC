import os
import shutil
import subprocess
import tempfile
import unittest

from sasic.netlist import NetlistError, load_netlist
from sasic.verilog import _const, load_verilog

from test_netlist import P, random_design


def save(text, name="design.v"):
    path = os.path.join(tempfile.mkdtemp(), name)
    with open(path, "w") as f:
        f.write(text)
    return path


SMALL = """
/* a block
   comment */
module m (a, b, y);   // as Yosys writes it
  input a;
  wire a;
  input [1:0] b;
  output y;
  wire n1, \\$abc$7 ;
  (* src = "m.v:3" *)
  inv u1 (.A(a), .Y(n1));
  nand2 \\u2.x  ( .A(n1), .B(b[1]), .Y(\\$abc$7 ) );
  nand2 u3 (.A(\\$abc$7 ), .B(b[0]), .Y(y));
endmodule
"""


class VerilogTest(unittest.TestCase):
    def test_cells_ports_and_nets(self):
        n = load_netlist(save(SMALL))
        self.assertEqual(n.name, "m")
        self.assertEqual(n.cells, {"u1": "inv", "u2.x": "nand2", "u3": "nand2"})
        self.assertEqual(n.ports, {"a": "INPUT", "b[0]": "INPUT", "b[1]": "INPUT", "y": "OUTPUT"})
        self.assertEqual(n.nets, {
            "a": [(None, "a"), ("u1", "A")],
            "b[0]": [(None, "b[0]"), ("u3", "B")],
            "b[1]": [(None, "b[1]"), ("u2.x", "B")],
            "y": [(None, "y"), ("u3", "Y")],
            "n1": [("u1", "Y"), ("u2.x", "A")],
            "$abc$7": [("u2.x", "Y"), ("u3", "A")],
        })

    def test_ports_in_the_header(self):
        n = load_netlist(save("""module m (input clk, input wire [2:1] d, e, output [0:1] q, inout pad);
            dff f0 (.CLK(clk), .D(d[1]), .Q(q[0]));
            dff f1 (.CLK(clk), .D(d[2]), .Q(q[1]));
        endmodule"""))
        self.assertEqual(n.ports, {"clk": "INPUT", "d[1]": "INPUT", "d[2]": "INPUT", "e[1]": "INPUT", "e[2]": "INPUT",
                                   "q[1]": "OUTPUT", "q[0]": "OUTPUT", "pad": "INOUT"})
        self.assertEqual(n.nets["q[0]"], [(None, "q[0]"), ("f0", "Q")])
        self.assertEqual(n.nets["clk"], [(None, "clk"), ("f0", "CLK"), ("f1", "CLK")])
        self.assertEqual(n.nets["pad"], [(None, "pad")])

    def test_assign_makes_one_net(self):
        n = load_netlist(save("""module m (a, y, z);
            input a; output y; output [1:0] z;
            wire \\$t1 , named, \\$t2 ;
            wire [1:0] w = {named, \\$t2 };
            assign \\$t1 = named, y = \\$t1 ;
            assign z = w;
            inv u1 (.A(a), .Y(\\$t1 ));
            inv u2 (.A(named), .Y(\\$t2 ));
            inv u3 (.A(y), .Y());
            inv u4 (.A(w[0]), .Y(undeclared));
            inv u5 (.A(undeclared));
        endmodule"""))
        # a port's name before one its author gave, and that before a tool's
        self.assertEqual(n.nets["y"], [(None, "y"), (None, "z[1]"), ("u1", "Y"), ("u2", "A"), ("u3", "A")])
        self.assertEqual(n.nets["z[0]"], [(None, "z[0]"), ("u2", "Y"), ("u4", "A")])
        self.assertEqual(n.nets["undeclared"], [("u4", "Y"), ("u5", "A")])
        self.assertEqual(sorted(n.nets), ["a", "undeclared", "y", "z[0]"])

    def test_vectors_on_pins(self):
        n = load_netlist(save("""module m (input [3:0] a, output [1:0] y);
            wire [0:2] up;
            wide u1 (.D({a[3:2], a[0], up[0]}), .Q(y), .E(up[1:2]), .Z(4'bzzxz), .N());
        endmodule"""))
        self.assertEqual(n.nets["a[3]"], [(None, "a[3]"), ("u1", "D[3]")])
        self.assertEqual(n.nets["a[0]"], [(None, "a[0]"), ("u1", "D[1]")])
        self.assertEqual(n.nets["up[0]"], [("u1", "D[0]")])
        self.assertEqual(n.nets["y[0]"], [(None, "y[0]"), ("u1", "Q[0]")])
        self.assertEqual((n.nets["up[1]"], n.nets["up[2]"]), ([("u1", "E[1]")], [("u1", "E[0]")]))
        self.assertNotIn("a[1]", [k for k, v in n.nets.items() if len(v) > 1])

    def test_numbers(self):
        self.assertEqual("".join(_const("4'b01xz")), "01xz")
        self.assertEqual("".join(_const("8'hA5")), "10100101")
        self.assertEqual("".join(_const("6'o17")), "001111")
        self.assertEqual("".join(_const("3'd5")), "101")
        self.assertEqual("".join(_const("2'hF")), "11")
        self.assertEqual("".join(_const("4'hz")), "zzzz")
        self.assertEqual("".join(_const("8'sb1")), "00000001")
        self.assertEqual("".join(_const("5")), "0" * 29 + "101")

    def test_the_top_module(self):
        two = "module a (input x); inv u (.A(x)); endmodule\nmodule b (input x); inv u (.A(x)); endmodule\n"
        self.assertEqual(load_netlist(save(two), top="b").name, "b")
        with self.assertRaisesRegex(NetlistError, "cannot tell which module is the design, name one of a, b"):
            load_netlist(save(two))
        with self.assertRaisesRegex(NetlistError, "no module c, it has a, b"):
            load_netlist(save(two), top="c")
        nested = "module leaf (input x); inv u (.A(x)); endmodule\nmodule top (input x); leaf l (.x(x)); endmodule\n"
        with self.assertRaisesRegex(NetlistError, r"design.v:2: l is an instance of the module leaf; flatten"):
            load_netlist(save(nested))
        self.assertEqual(load_netlist(save(nested), top="leaf").cells, {"u": "inv"})

    def test_what_is_refused(self):
        def bad(body, message, header="module m (input a, input [1:0] v, output y);"):
            with self.assertRaisesRegex(NetlistError, message):
                load_netlist(save(f"{header}\n{body}\nendmodule\n"))

        bad("inv u1 (.A(1'b0), .Y(y));", "pin A of u1 is the constant 0; constants have to come from tie cells")
        bad("wire k; assign k = 1'b1; inv u1 (.A(k), .Y(y));", "pin A of u1 is the constant 1; constants")
        bad("assign y = 1'b0;", "port y is the constant 0; constants have to come from tie cells")
        bad("inv u1 (a, y);", r"design.v:2: u1 is connected by position; connections have to name their pins")
        bad("assign y = ~a;", r"design.v:2: expected a net, not '~'; only a gate-level netlist can be read")
        bad("assign y = a & a;", r"design.v:2: '&' in an assign: only net = net is read")
        bad("inv u1 (.A(a | a), .Y(y));", r"design.v:2: expected '\)', not '\|'")
        bad("always @(posedge a) y <= a;", r"design.v:2: 'always': only a gate-level netlist can be read")
        bad("reg r;", r"design.v:2: 'reg': only a gate-level netlist can be read")
        bad("nand (y, a, a);", r"design.v:2: 'nand': only a gate-level netlist can be read")
        bad("inv u1 (.A(a), .Y(y));\ninv u1 (.A(a));", r"design.v:3: two cells are named u1")
        bad("inv u1 (.A(a), .A(y));", r"design.v:2: u1 has pin A twice")
        bad("inv u1 (.A(v[2]));", r"design.v:2: v\[1:0\] has no bit 2")
        bad("inv u1 (.A(a[0]));", r"design.v:2: a is one bit wide, so it has no bit 0")
        bad("inv u1 (.A(q[0]));", r"design.v:2: q is not declared, so it has no bit 0")
        bad("wide u1 (.A(v[0:1]));", r"design.v:2: v\[0:1\] runs the other way than v\[1:0\]")
        bad("assign v = a;", r"design.v:2: an assign of 1 bits to 2")
        bad("wire [3:0] v;", r"v is declared as \[3:0\] and as \[1:0\]")
        bad("inv u1 [1:0] (.A(v));", "u1 is an array of instances, which is not read")
        bad("wide u1 (.A({2{a}}));", "a replication")
        bad("", "port y of m is neither input, output nor inout", header="module m (a, y); input a;")
        bad("inv u1 (.A(a)", r"design.v:3: expected '\)', not 'endmodule'")
        with self.assertRaisesRegex(NetlistError, "the file ends in the middle of a module"):
            load_netlist(save("module m (input a);\ninv u1 (.A(a));\n"))
        for text, message in (("", "no module, is this a structural Verilog netlist"),
                              ("wire x;", "design.v:1: expected a module, not 'wire'"),
                              ("module m; endmodule module m; endmodule", "module m is there twice")):
            with self.assertRaisesRegex(NetlistError, message):
                load_netlist(save(text))

    def test_which_files_are_verilog(self):
        for name in ("d.v", "d.vg", "d.sv", "D.V"):
            self.assertEqual(load_netlist(save(SMALL, name)).name, "m")
        with self.assertRaisesRegex(NetlistError, "not JSON"):
            load_netlist(save(SMALL, "d.json"))
        self.assertEqual(load_verilog(save(SMALL, "d.txt")).name, "m")

    @unittest.skipUnless(shutil.which("yosys"), "needs yosys")
    def test_the_same_design_from_json_and_from_verilog(self):
        design = random_design(200, flops=30)
        out = os.path.join(os.path.dirname(design), "design.v")
        subprocess.run(["yosys", "-q", "-p", f"read_json {design}; write_verilog -noattr -norename {out}"], check=True)
        j, v = load_netlist(design), load_netlist(out)
        self.assertEqual((j.name, j.cells, j.ports), (v.name, v.cells, v.ports))
        # the JSON of the random design names no wires, so Yosys makes names up; what is joined is the same
        joined = lambda n: sorted((sorted(t, key=repr) for t in n.nets.values()), key=repr)
        self.assertEqual(joined(j), joined(v))
        self.assertEqual({k: sorted(t, key=repr) for k, t in j.nets.items() if k in j.ports},
                         {k: sorted(t, key=repr) for k, t in v.nets.items() if k in v.ports})


if __name__ == "__main__":
    unittest.main()
