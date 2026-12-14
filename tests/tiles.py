"""Tiles the tests make out of the repository's."""
import atexit
import os
import re
import shutil
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
NAND2H = os.path.join(HERE, "..", "fabric", "nand2h_11x66.yaml")
_made: dict[str, str] = {}


def unwired() -> str:
    """nand2h_11x66 without ``clock_tree.loads``: the same tile and the same tree, whose leaf buffers drive what
    each design has on the clock, and on which a design may have a tree built for it instead. The path of a
    copy under the same file name, so the fabrics have the same names; it is removed when the tests end."""
    if "unwired" not in _made:
        d = tempfile.mkdtemp()
        atexit.register(shutil.rmtree, d, True)
        with open(NAND2H) as f:
            text, n = re.subn(r"\n  loads: \{[^\n]*\}\n", "\n", f.read())
        assert n == 1, "nand2h_11x66.yaml has no clock_tree.loads line to leave out"
        _made["unwired"] = os.path.join(d, os.path.basename(NAND2H))
        with open(_made["unwired"], "w") as f:
            f.write(text)
    return _made["unwired"]
