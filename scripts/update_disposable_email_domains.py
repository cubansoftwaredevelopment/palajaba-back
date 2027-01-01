"""Descarga las listas públicas de dominios de correo desechable."""

from __future__ import annotations

from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
TARGET_DIR = ROOT / "app" / "data" / "disposable_email"
SOURCES = {
    "domains.txt": "https://raw.githubusercontent.com/disposable/disposable-email-domains/master/domains.txt",
    "disposable_email_blocklist.conf": (
        "https://raw.githubusercontent.com/disposable-email-domains/"
        "disposable-email-domains/main/disposable_email_blocklist.conf"
    ),
}


def download(url: str) -> bytes:
    with urlopen(url, timeout=60) as response:
        data = response.read()
    if not data.strip():
        raise RuntimeError(f"La lista descargada está vacía: {url}")
    return data


def main() -> None:
    TARGET_DIR.mkdir(parents=True, exist_ok=True)
    for filename, url in SOURCES.items():
        path = TARGET_DIR / filename
        path.write_bytes(download(url))
        print(f"Actualizado {path.relative_to(ROOT)} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
