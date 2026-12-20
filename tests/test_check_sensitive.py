"""Collaudo di tools/check_sensitive.py: termini come parole intere, percorsi utente veri sì, segnaposto no.

Uso: .venv\\Scripts\\python.exe tests\\test_check_sensitive.py
Gli esempi di percorsi ed email sono composti a pezzi, così questo file non fa scattare il controllo vero.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import check_sensitive as cs  # noqa: E402

U = "Us" + "ers"
OK = 0
FAIL = 0


def win(*parts: str, sep: str = "\\") -> str:
    return sep.join(parts)


def check(name: str, cond: bool) -> None:
    global OK, FAIL
    if cond:
        OK += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}")


def main() -> int:
    t = cs.term_regex
    check("termine intero", bool(t("rossi").search("Mario Rossi ha scritto")))
    check("termine dentro una parola: no", not t("rossi").search("Gioachino Rossini"))
    check("termine dentro un percorso", bool(t("rossi").search(win("D:", "Clienti", "rossi", "clip.mov"))))
    check("termine con trattino basso", bool(t("studio_x").search("clip STUDIO_X_D")))
    check("percorso come termine", bool(t(win("D:", "Lavori", "")).search(win("D:", "Lavori", "clip.mov"))))
    check("percorso come termine: altra cartella no",
          not t(win("D:", "Lavori", "")).search(win("D:", "Lavori2", "clip.mov")))

    p = cs.PATTERNS["percorso utente"]
    check("percorso utente Windows", bool(p.search(win("C:", U, "mario", "Videos"))))
    check("percorso utente Git Bash", bool(p.search(win("", "c", U, "mario", "Videos", sep="/"))))
    check("percorso utente con barre doppie", bool(p.search(win("C:", U, "mario", "x", sep="\\\\"))))
    for s in (win("C:", U, "<nome>"), win("C:", U, "\u2026"), win("C:", U, "Public", "x"),
              win("C:", U, "%USERNAME%")):
        check(f"segnaposto ignorato: {s}", not p.search(s))

    e = cs.PATTERNS["email"]
    check("email trovata", bool(e.search("scrivi a mario" + "@" + "azienda.it")))
    check("email di esempio ammessa",
          e.search("x" + "@" + "example.invalid").group(0).lower().endswith(cs.EMAIL_OK))
    check("token HF trovato", bool(cs.PATTERNS["token Hugging Face"].search("hf_" + "a1" * 17)))

    import io
    from PIL import Image, PngImagePlugin
    img = Image.new("RGB", (4, 4))
    plain, tagged = io.BytesIO(), io.BytesIO()
    img.save(plain, "PNG")
    info = PngImagePlugin.PngInfo()
    info.add_text("Author", "prova")
    img.save(tagged, "PNG", pnginfo=info)
    check("PNG senza metadati", cs.png_metadata(plain.getvalue()) == [])
    check("PNG con metadati trovato", cs.png_metadata(tagged.getvalue()) == ["tEXt"])

    for f in (ROOT / "tools" / "check_sensitive.py", Path(__file__)):
        lines = f.read_text(encoding="utf-8").splitlines()
        found = [n for n, line in enumerate(lines, 1) for rx in cs.PATTERNS.values() if rx.search(line)]
        check(f"{f.name} non fa scattare il controllo", not found)

    print(f"{OK}/{OK + FAIL} ok")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
