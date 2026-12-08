"""Recorre el arbol de trabajo y falla si hay datos personales o secretos.

Permite direcciones de documentacion (RFC 5737), localhost y correos de
example.com, example.org y example.net.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
IGNORAR = {".git", "__pycache__", ".ruff_cache", ".venv", "beszel_data", "beszel_agent_data"}

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
IP = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
RAYAS = re.compile("[\u2012\u2013\u2014\u2015]")
DOMINIOS_OK = {"example.com", "example.org", "example.net"}
SECRETOS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}"),
    re.compile(r"xox[baprs]-"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b"),
)


def _ip_permitida(texto: str) -> bool:
    partes = texto.split(".")
    numeros = []
    for parte in partes:
        if not parte.isdigit():
            return True
        numero = int(parte)
        if numero > 255:
            return True
        numeros.append(numero)
    if numeros in ([127, 0, 0, 1], [0, 0, 0, 0]):
        return True
    if numeros[:3] == [192, 0, 2]:
        return True
    if numeros[:3] == [198, 51, 100]:
        return True
    if numeros[:3] == [203, 0, 113]:
        return True
    return False


def _archivos():
    for ruta in RAIZ.rglob("*"):
        if not ruta.is_file():
            continue
        if any(parte in IGNORAR for parte in ruta.parts):
            continue
        yield ruta


class Privacidad(unittest.TestCase):
    def test_sin_datos_personales_ni_rayas_largas(self) -> None:
        problemas: list[str] = []
        for ruta in _archivos():
            bruto = ruta.read_bytes()
            if b"\0" in bruto[:1024]:
                continue
            texto = bruto.decode("utf-8", errors="replace")
            relativa = str(ruta.relative_to(RAIZ))
            for match in EMAIL.finditer(texto):
                if match.group(1).lower() not in DOMINIOS_OK:
                    problemas.append(f"{relativa}: correo {match.group(0)}")
            for match in IP.finditer(texto):
                if not _ip_permitida(match.group(0)):
                    problemas.append(f"{relativa}: ip {match.group(0)}")
            for patron in SECRETOS:
                hallazgo = patron.search(texto)
                if hallazgo:
                    problemas.append(f"{relativa}: secreto {hallazgo.group(0)[:12]}")
            if RAYAS.search(texto):
                problemas.append(f"{relativa}: raya larga")
        self.assertEqual(problemas, [])


if __name__ == "__main__":
    unittest.main()
