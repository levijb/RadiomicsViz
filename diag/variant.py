"""DIAGNOSTIC (scratch branch only): patch the installed panes.js with one candidate change.

Usage: python diag/variant.py <venv python> <base|hide|width|wrf>
"""

import subprocess
import sys
from pathlib import Path

python, variant = sys.argv[1:]
package = subprocess.run([python, "-c", "import radiomicviz, os; print(os.path.dirname(radiomicviz.__file__))"],
                         check=True, capture_output=True, text=True).stdout.strip()
panes = Path(package) / "viewer/static/panes.js"
pristine = panes.with_suffix(".js.pristine")
if not pristine.exists():
    pristine.write_bytes(panes.read_bytes())
text = pristine.read_text(encoding="utf-8")

CLEAR = "    context.clearRect(0, 0, overlay.width, overlay.height);\n"
EMPTY = "    if (!viewer.volumes.length || !canvas.clientWidth || !canvas.clientHeight) return;\n"
GET = 'const context = overlay.getContext("2d");'
changes = {
    "base": [],
    # Hide the overlay element while no volume is displayed.
    "hide": [(EMPTY, '    overlay.style.visibility = viewer.volumes.length ? "" : "hidden";\n' + EMPTY)],
    # Reset the bitmap by assigning width when the view is empty, instead of clearRect.
    "width": [(CLEAR, "    if (viewer.volumes.length) context.clearRect(0, 0, overlay.width, overlay.height);\n"
                      "    else overlay.width = canvas.width;\n")],
    # The candidate fix: hide the overlay element with the hidden attribute while no volume is displayed.
    "fix": [(EMPTY, "    overlay.hidden = !viewer.volumes.length;\n" + EMPTY)],
    # A software (non-accelerated) 2D canvas.
    "wrf": [(GET, 'const context = overlay.getContext("2d", {willReadFrequently: true});')],
}[variant]
for old, new in changes:
    assert text.count(old) == 1, old
    text = text.replace(old, new)
panes.write_text(text, encoding="utf-8")
print(f"panes.js variant {variant}: {len(changes)} change(s) at {panes}")
