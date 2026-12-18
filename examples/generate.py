"""Generate self-contained example GDSII, OASIS, and SPICE inputs."""
from pathlib import Path
import klayout.db as db

out = Path(__file__).parent / "generated"
out.mkdir(exist_ok=True)
layout = db.Layout()
layout.dbu = 0.001
top = layout.create_cell("TOP")
# 1 x 5 um resistor with contacts on either end (five squares).
top.shapes(layout.layer(1, 0)).insert(db.Box(0, 0, 5000, 1000))
contact = top.shapes(layout.layer(2, 0))
contact.insert(db.Box(-1000, 0, 0, 1000))
contact.insert(db.Box(5000, 0, 6000, 1000))
labels = top.shapes(layout.layer(2, 1))
labels.insert(db.Text("A", db.Trans(-500, 500)))
labels.insert(db.Text("B", db.Trans(5500, 500)))
layout.write(str(out / "candidate.gds"))
layout.write(str(out / "reference.oas"))
(out / "reference.spi").write_text(".SUBCKT TOP A B\nR1 A B 50\n.ENDS TOP\n")
