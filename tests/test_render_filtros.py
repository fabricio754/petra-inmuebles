"""Los Build Filters de Render (docs/render-filtros.json) no dejan afuera
código que el servicio importa: si un PR toca un archivo que el servicio usa,
ese servicio se vuelve a desplegar."""
import fnmatch
import json
import os

import grimp
import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILTROS = json.load(open(os.path.join(RAIZ, "docs", "render-filtros.json"), encoding="utf-8"))
ENTRADAS = {
    "petra-inmuebles-prod": ["app.server"],
    "petra-panel-prod": ["app.panel_server"],
    "petra-propietarios-prod": ["app.propietarios.server", "app.propietarios_server"],
}


@pytest.fixture(scope="module")
def grafo():
    return grimp.build_graph("app", cache_dir=None)


def _archivos(grafo, entradas):
    vistos, pila = set(entradas), list(entradas)
    while pila:
        m = pila.pop()
        for d in grafo.find_modules_directly_imported_by(m):
            if d not in vistos:
                vistos.add(d)
                pila.append(d)
    out = set()
    for m in vistos:
        base = os.path.join(*m.split("."))
        out.add(base + "/__init__.py" if os.path.isdir(os.path.join(RAIZ, base)) else base + ".py")
        partes = m.split(".")
        for i in range(1, len(partes)):  # paquetes padre
            out.add(os.path.join(*partes[:i]) + "/__init__.py")
    return out


def _coincide(ruta, globs):
    return any(fnmatch.fnmatch(ruta, g) for g in globs)


@pytest.mark.parametrize("servicio", sorted(ENTRADAS))
def test_filtros_cubren_lo_que_importa(grafo, servicio):
    f = FILTROS[servicio]
    archivos = _archivos(grafo, ENTRADAS[servicio]) | {"requirements.txt"}
    for a in archivos:
        assert os.path.exists(os.path.join(RAIZ, a)), a
    if "incluir" in f:
        fuera = sorted(a for a in archivos if not _coincide(a, f["incluir"]))
    else:
        fuera = sorted(a for a in archivos if _coincide(a, f["ignorar"]))
    assert not fuera, f"{servicio}: agregá a docs/render-filtros.json {fuera}"
