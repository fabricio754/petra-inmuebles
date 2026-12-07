"""Fase 3.1: test de contrato de la API interna.

Lee (con AST) todas las llamadas del panel a otros servicios —`_qr_api`,
`_qr_ok`, `_interno.llamar(...)`— y verifica que cada ruta+método exista en
la app real del servicio destino (bot QR o propietarios). Si alguien borra o
renombra un endpoint del bot que el panel usa, falla acá y no en prod.
"""
import ast
import os
from pathlib import Path

import pytest
from werkzeug.exceptions import MethodNotAllowed, NotFound

os.environ.setdefault("DATABASE_URL", "postgresql://petra:petra@localhost:5432/petra_test")
os.environ.setdefault("PANEL_TOKEN", "test-panel-token")
os.environ.setdefault("SCHEDULER_ENABLED", "0")

RAIZ = Path(__file__).resolve().parent.parent / "app"
FUENTES_PANEL = [RAIZ / "petra_panel.py", *sorted((RAIZ / "panel").rglob("*.py"))]
PREFIJO = "/interno/v1"


def _ruta(nodo):
    """Texto de la ruta; las partes {x} de un f-string pasan a '1'."""
    if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str):
        return nodo.value
    if isinstance(nodo, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "1"
                       for v in nodo.values)
    return None


def _kw(call, nombre):
    for k in call.keywords:
        if k.arg == nombre and isinstance(k.value, ast.Constant):
            return k.value.value
    return None


def _llamadas():
    """[(servicio, metodo, ruta, origen)] de todas las llamadas literales."""
    out = []
    for f in FUENTES_PANEL:
        arbol = ast.parse(f.read_text(encoding="utf-8"))
        for n in ast.walk(arbol):
            if not isinstance(n, ast.Call):
                continue
            nombre = (n.func.id if isinstance(n.func, ast.Name)
                      else n.func.attr if isinstance(n.func, ast.Attribute) else None)
            origen = f"{f.name}:{n.lineno}"
            if nombre in ("_qr_api", "_qr_ok") and n.args:
                ruta = _ruta(n.args[0])
                metodo = _kw(n, "metodo")
                if metodo is None and nombre == "_qr_api" and len(n.args) >= 3:
                    a = n.args[2]
                    metodo = a.value if isinstance(a, ast.Constant) else None
                if ruta:
                    out.append(("qr", metodo or "POST", ruta, origen))
            elif nombre == "llamar" and len(n.args) >= 2:
                srv = n.args[0].value if isinstance(n.args[0], ast.Constant) else None
                ruta = _ruta(n.args[1])
                if srv and ruta:
                    out.append((srv, _kw(n, "metodo") or "POST", ruta, origen))
    return out


def _apps():
    from app.propietarios.server import app as prop
    from app.server import app as qr
    return {"qr": qr, "propietarios": prop}


def test_hay_llamadas():
    # Si el parser deja de encontrar llamadas, el contrato no prueba nada.
    assert len(_llamadas()) > 40


@pytest.mark.parametrize("srv,metodo,ruta,origen", _llamadas(),
                         ids=lambda v: v if isinstance(v, str) else None)
def test_ruta_existe(srv, metodo, ruta, origen):
    adapter = _apps()[srv].url_map.bind("localhost")
    try:
        adapter.match(PREFIJO + ruta, method=metodo)
    except NotFound:
        pytest.fail(f"{origen}: {metodo} {ruta} no existe en el servicio {srv}")
    except MethodNotAllowed:
        pytest.fail(f"{origen}: {ruta} existe en {srv} pero no acepta {metodo}")


# --- Contrato compartido entre repos (Fase 4) ---------------------------------
# contrato/interno_v1.json lista las rutas que usa el panel. Cada repo tiene
# una copia: el que sirve la ruta prueba que exista; el panel, que no use
# ninguna fuera del contrato.
import json  # noqa: E402

CONTRATO = Path(__file__).resolve().parent.parent / "contrato" / "interno_v1.json"


def _contrato():
    datos = json.loads(CONTRATO.read_text(encoding="utf-8"))
    return {(r["servicio"], r["metodo"], r["ruta"]) for r in datos["rutas"]}


def test_contrato_al_dia_con_el_panel():
    # El panel de este repo es código muerto desde la Fase 4 (el real está en
    # petra-panel). Las rutas nuevas se agregan primero acá, antes de que el
    # panel las use, así que el contrato puede tener rutas de más; nunca de menos.
    usadas = {(s, m, r) for s, m, r, _ in _llamadas()}
    faltan = sorted(usadas - _contrato())
    assert not faltan, f"Actualizá contrato/interno_v1.json. Faltan: {faltan}"


@pytest.mark.parametrize("srv,metodo,ruta", sorted(_contrato()))
def test_contrato_ruta_existe(srv, metodo, ruta):
    adapter = _apps()[srv].url_map.bind("localhost")
    adapter.match(PREFIJO + ruta, method=metodo)
