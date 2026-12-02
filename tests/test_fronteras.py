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


# Tablas que ya viven en un schema de servicio (fase 1). El SQL debe
# nombrarlas con el schema: las vistas de compatibilidad en public se borran.
TABLAS_MOVIDAS = {
    "propietarios": ("asistente_borradores", "asistente_guia", "asistente_ignorados"),
}


def test_sql_usa_nombres_calificados():
    import re
    malos = []
    for base, _, archivos in os.walk(os.path.join(RAIZ, "app")):
        for nombre in archivos:
            if not nombre.endswith(".py"):
                continue
            ruta = os.path.join(base, nombre)
            texto = open(ruta, encoding="utf-8").read()
            for esquema, tablas in TABLAS_MOVIDAS.items():
                for t in tablas:
                    patron = rf"\b(FROM|INTO|UPDATE|JOIN)\s+(?!{esquema}\.){t}\b"
                    for m in re.finditer(patron, texto):
                        linea = texto.count("\n", 0, m.start()) + 1
                        malos.append(f"{os.path.relpath(ruta, RAIZ)}:{linea} {t}")
    assert not malos, "Usar el nombre con schema:\n" + "\n".join(malos)
