"""Controllo da fare prima di ogni push (il repository è pubblico).

Cerca, nei file che git pubblicherebbe (tracciati + nuovi non ignorati), token e chiavi, email, percorsi personali
(C:\\Users\\<nome>) e i termini riservati elencati in tools/sensitive_terms.local.txt (uno per riga: clienti, nomi,
percorsi del proprio PC). Quel file è escluso da git, così i termini non finiscono proprio nel repository.
Nei PNG controlla che non ci siano metadati (tEXt, iTXt, zTXt, eXIf); il contenuto delle immagini va guardato a occhio.

Uso: .venv\\Scripts\\python.exe tools\\check_sensitive.py      -> esce con 1 se trova qualcosa
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS_FILE = ROOT / "tools" / "sensitive_terms.local.txt"

PATTERNS = {
    "token Hugging Face": re.compile(r"hf_[A-Za-z0-9]{30,}"),
    "token GitHub": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"),
    "chiave API": re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16})"),
    "chiave privata": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    # il nome utente deve iniziare con lettera o cifra: così non contano i segnaposto (<nome>, %USERNAME%, …)
    # né il testo di questa stessa espressione
    "percorso utente": re.compile(r"(?i)\b[A-Z]:\\+Users\\+(?!Public\b)[A-Za-z0-9][^\\\s\"'`<>]*"
                                  r"|/c/Users/(?!Public\b)[A-Za-z0-9][^/\s\"'`]*"),
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
}
EMAIL_OK = ("@example.invalid", "@example.com", "@anthropic.com", "@users.noreply.github.com")


def published_files() -> list:
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                         capture_output=True, check=True).stdout
    return [ROOT / p for p in out.decode("utf-8").split("\0") if p]


def load_terms() -> list:
    if not TERMS_FILE.is_file():
        return []
    terms = []
    for line in TERMS_FILE.read_text(encoding="utf-8").splitlines():
        t = line.strip()
        if t and not t.startswith("#"):
            terms.append(t)
    return terms


def mask(s: str) -> str:
    return s if len(s) <= 8 else s[:6] + "…"


PNG_META = ("tEXt", "iTXt", "zTXt", "eXIf")


def png_metadata(data: bytes) -> list:
    """Blocchi di metadati di un PNG (autore, software, percorsi...): le immagini pubblicate non devono averne."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return []
    found, pos = [], 8
    while pos + 8 <= len(data):
        length = int.from_bytes(data[pos:pos + 4], "big")
        kind = data[pos + 4:pos + 8].decode("latin-1")
        if kind in PNG_META and kind not in found:
            found.append(kind)
        pos += 12 + length
    return found


def term_regex(term: str):
    """Termine come parola intera (senza distinguere maiuscole): «rossi» non scatta dentro «Rossini». Il confine
    vale solo sui lati che finiscono con lettera o cifra, così un percorso come «D:\\Lavori\\» trova anche
    «D:\\Lavori\\clip»."""
    rx = re.escape(term)
    if term[:1].isalnum():
        rx = r"(?<![A-Za-z0-9])" + rx
    if term[-1:].isalnum():
        rx += r"(?![A-Za-z0-9])"
    return re.compile(rx, re.I)


def main() -> int:
    terms = load_terms()
    term_res = [(t, term_regex(t)) for t in terms]
    files = published_files()
    hits = []
    for path in files:
        if not path.is_file():
            continue
        data = path.read_bytes()
        rel = path.relative_to(ROOT).as_posix()
        if rel.lower().endswith(".png"):
            meta = png_metadata(data)
            if meta:
                hits.append(f"{rel}: metadati nell'immagine ({', '.join(meta)}): risalvala senza")
            continue
        if b"\0" in data[:8192]:          # binario
            continue
        text = data.decode("utf-8", "replace")
        for n, line in enumerate(text.splitlines(), 1):
            for label, rx in PATTERNS.items():
                for m in rx.finditer(line):
                    val = m.group(0)
                    if label == "email" and val.lower().endswith(EMAIL_OK):
                        continue
                    hits.append(f"{rel}:{n}: {label}: {mask(val)}")
            for t, rx in term_res:
                if rx.search(line):
                    hits.append(f"{rel}:{n}: termine riservato: {mask(t)}")
    print(f"{len(files)} file controllati, {len(terms)} termini riservati da {TERMS_FILE.name}"
          + ("" if TERMS_FILE.is_file() else " (file assente: controllo solo token, email e percorsi)"))
    for h in hits:
        print("  " + h)
    print("Nessun dato sensibile trovato." if not hits else f"{len(hits)} occorrenze da controllare.")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
