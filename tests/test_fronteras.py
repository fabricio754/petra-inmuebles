"""Candado de fronteras entre servicios (fase 0, paso 0.7).

Corre import-linter con los contratos de `.importlinter`. Si este test
falla, alguien hizo que un servicio importe código de otro: en vez de
importar, usar la API interna o mover el código compartido a la capa base.
"""
import os
import subprocess
import sys

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_contratos_de_imports():
    exe = os.path.join(os.path.dirname(sys.executable), "lint-imports")
    out = subprocess.run([exe, "--no-cache"], cwd=RAIZ, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stdout[-4000:] + out.stderr[-2000:]
