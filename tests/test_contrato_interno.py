"""Contrato de la API interna (Fase 3.1 / 4).

contrato/interno_v1.json lista las rutas /interno/v1 que usa el panel
(repo petra-panel). Cada repo tiene una copia: el que sirve la ruta prueba
que exista; el panel, que no use ninguna fuera del contrato. Este repo sirve
las rutas del bot QR; las de propietarios las prueba petra-propietarios.
"""
import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://petra:petra@localhost:5432/petra_test")
os.environ.setdefault("PANEL_TOKEN", "test-panel-token")
os.environ.setdefault("SCHEDULER_ENABLED", "0")

PREFIJO = "/interno/v1"
CONTRATO = Path(__file__).resolve().parent.parent / "contrato" / "interno_v1.json"


def _contrato():
    datos = json.loads(CONTRATO.read_text(encoding="utf-8"))
    return {(r["servicio"], r["metodo"], r["ruta"]) for r in datos["rutas"]}


def test_contrato_tiene_rutas_del_bot():
    assert sum(1 for s, _, _ in _contrato() if s == "qr") > 40


@pytest.mark.parametrize("metodo,ruta",
                         sorted((m, r) for s, m, r in _contrato() if s == "qr"))
def test_contrato_ruta_existe(metodo, ruta):
    from app.server import app
    app.url_map.bind("localhost").match(PREFIJO + ruta, method=metodo)


def test_bot_qr_registra_hook_de_conjuntos():
    from app import db
    from app.petra_visitante import router
    assert router._refrescar_conjuntos_cache in db._HOOKS_AL_PREPARAR
