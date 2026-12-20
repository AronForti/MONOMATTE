"""Estrae VIEWER_ZOOM_JS da app.py via AST e verifica la sintassi con node --check."""
import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
src = (ROOT / "app.py").read_text(encoding="utf-8")
tree = ast.parse(src, filename="app.py")
js = None
for node in tree.body:
    if isinstance(node, ast.Assign):
        for t in node.targets:
            if isinstance(t, ast.Name) and t.id == "VIEWER_ZOOM_JS":
                js = ast.literal_eval(node.value)
if not js:
    print("VIEWER_ZOOM_JS non trovato")
    sys.exit(2)
out = ROOT / "temp" / "viewer_zoom_check.js"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(js, encoding="utf-8")
r = subprocess.run(["node", "--check", str(out)], capture_output=True, text=True)
print(f"node --check rc={r.returncode}")
if r.stderr:
    print(r.stderr)
sys.exit(r.returncode)
