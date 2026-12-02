"""MCP: crear_conjunto, tipos de media nuevos e incentivos de agentes."""
import json
import os

import psycopg
import pytest
from flask import Flask

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")

TEL_AGENTE = "573009990011"
TEL_REFERIDA = "573009990012"


@pytest.fixture
def cliente(monkeypatch):
    from app.petra_mcp import petra_mcp_bp
    monkeypatch.setenv("PETRA_MCP_KEY", "llave-test")
    app = Flask(__name__)
    app.register_blueprint(petra_mcp_bp)
    url = os.environ["DATABASE_URL"]
    creados = []
    yield app.test_client(), creados
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("DELETE FROM qr.agente_incentivos WHERE telefono = %s", (TEL_AGENTE,))
        c.execute("DELETE FROM inmuebles_visitante WHERE conjunto_id IN "
                  "(SELECT id FROM conjuntos_visitante WHERE codigo = ANY(%s))", (creados,))
        c.execute("DELETE FROM conjuntos_visitante WHERE codigo = ANY(%s)", (creados,))
        c.execute("DELETE FROM petra_contacto_roles WHERE contacto_id IN "
                  "(SELECT id FROM petra_contactos WHERE telefono = %s)", (TEL_AGENTE,))
        c.execute("DELETE FROM petra_contactos WHERE telefono = %s", (TEL_AGENTE,))


def _llamar(cli, tool, args):
    r = cli.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": tool, "arguments": args}},
                 headers={"Authorization": "Bearer llave-test"})
    assert r.status_code == 200
    return json.loads(r.get_json()["result"]["content"][0]["text"])


def test_crear_conjunto_codigo_automatico_desde_1052(cliente):
    cli, creados = cliente
    r = _llamar(cli, "crear_conjunto", {"nombre": "Test MCP A", "ciudad": "Bogotá",
                                        "barrio": "Cedritos"})
    assert r["ok"] and r["qr_instalado"] is False
    creados.append(r["codigo"])
    assert int(r["codigo"]) >= 1052
    r2 = _llamar(cli, "crear_conjunto", {"nombre": "Test MCP B"})
    creados.append(r2["codigo"])
    assert int(r2["codigo"]) > int(r["codigo"])

    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        assert c.execute("SELECT barrio, qr_instalado FROM conjuntos_visitante WHERE codigo = %s",
                         (r["codigo"],)).fetchone() == ("Cedritos", False)


def test_crear_conjunto_con_codigo_y_duplicado(cliente):
    cli, creados = cliente
    r = _llamar(cli, "crear_conjunto", {"nombre": "Test MCP C", "codigo": "TESTMCPC"})
    creados.append("TESTMCPC")
    assert r["codigo"] == "TESTMCPC"
    assert _llamar(cli, "crear_conjunto", {"nombre": "Otro", "codigo": "TESTMCPC"}) \
        == {"error": "codigo_ya_existe:TESTMCPC"}
    assert _llamar(cli, "crear_conjunto", {"ciudad": "x"}) == {"error": "falta nombre"}


def test_agregar_media_acepta_tipos_nuevos():
    from app import petra_mcp
    for t in ("inventario", "qr_instalado", "zonas_comunes", "frente_conjunto"):
        assert t in petra_mcp._TIPOS_MEDIA_VALIDOS
    assert petra_mcp._TIPOS_MEDIA_VALIDOS == petra_mcp._MEDIA_TIPOS_VALIDOS


def test_incentivos(cliente):
    cli, creados = cliente
    _llamar(cli, "crear_agente", {"nombre": "Agente Test", "telefono": TEL_AGENTE})
    cod = _llamar(cli, "crear_conjunto", {"nombre": "Test MCP inc", "codigo": "TESTMCPI"})["codigo"]
    creados.append(cod)
    inm = _llamar(cli, "crear_inmueble", {"codigo": cod, "operacion": "venta", "nro": "1"})

    # libro: uno por conjunto y mes, valor por defecto
    lib = _llamar(cli, "registrar_incentivo", {"telefono": "3009990011", "tipo": "libro_anuncios",
                                               "codigo_conjunto": cod, "fecha": "2026-12-05"})
    assert lib["ok"] and lib["valor"] == 20000 and lib["periodo"] == "2026-12-01"
    assert _llamar(cli, "registrar_incentivo", {"telefono": TEL_AGENTE, "tipo": "libro_anuncios",
                                                "codigo_conjunto": cod, "fecha": "2026-12-20"}) \
        == {"error": "ya_existe", "incentivo_id": lib["incentivo_id"]}
    assert _llamar(cli, "registrar_incentivo", {"telefono": TEL_AGENTE, "tipo": "libro_anuncios",
                                                "codigo_conjunto": cod, "fecha": "2027-01-03"})["ok"]

    # QR: aviso de duplicado, se puede forzar
    qr = _llamar(cli, "registrar_incentivo", {"telefono": TEL_AGENTE, "tipo": "instalacion_qr",
                                              "codigo_conjunto": cod})
    assert qr["valor"] == 50000
    assert _llamar(cli, "registrar_incentivo", {"telefono": TEL_AGENTE, "tipo": "instalacion_qr",
                                                "codigo_conjunto": cod})["error"] == "ya_existe"

    # visita: pide inmueble; referir: pide referida y la guarda
    assert _llamar(cli, "registrar_incentivo", {"telefono": TEL_AGENTE, "tipo": "visita_inmueble"}) \
        == {"error": "falta codigo_inmueble"}
    vis = _llamar(cli, "registrar_incentivo", {"telefono": TEL_AGENTE, "tipo": "visita_inmueble",
                                               "codigo_inmueble": inm["codigo_inmueble"],
                                               "valor": 45000, "nota": "visita sábado"})
    assert vis["codigo_inmueble"] == inm["codigo_inmueble"] and vis["valor"] == 45000
    ref = _llamar(cli, "registrar_incentivo", {"telefono": TEL_AGENTE, "tipo": "referir_agente",
                                               "telefono_referida": TEL_REFERIDA})
    assert ref["telefono_referida"] == TEL_REFERIDA
    assert _llamar(cli, "registrar_incentivo", {"telefono": TEL_AGENTE, "tipo": "referir_agente",
                                                "telefono_referida": TEL_REFERIDA})["error"] == "ya_existe"

    assert _llamar(cli, "registrar_incentivo", {"telefono": "573000000000", "tipo": "instalacion_qr",
                                                "codigo_conjunto": cod})["error"].startswith("agente_no_encontrada")
    assert _llamar(cli, "registrar_incentivo", {"telefono": TEL_AGENTE, "tipo": "otro"})["error"] \
        == "tipo_invalido:otro"

    # cuánto se le debe: 20.000 + 20.000 + 50.000 + 45.000 + 20.000
    lista = _llamar(cli, "listar_incentivos", {"telefono": TEL_AGENTE, "pagado": False})
    assert lista["count"] == 5 and lista["total_pendiente"] == 155000

    pago = _llamar(cli, "marcar_incentivo_pagado", {"incentivo_ids": [lib["incentivo_id"], qr["incentivo_id"]],
                                                    "fecha_pago": "2026-12-15"})
    assert pago["actualizados"] == sorted([lib["incentivo_id"], qr["incentivo_id"]])
    assert pago["valor_total"] == 70000

    todo = _llamar(cli, "listar_incentivos", {"telefono": TEL_AGENTE})
    agente = todo["por_agente"][0]
    assert (agente["total"], agente["pagado"], agente["pendiente"]) == (155000, 70000, 85000)
    pagados = _llamar(cli, "listar_incentivos", {"telefono": TEL_AGENTE, "pagado": True})
    assert {i["pagado_en"] for i in pagados["incentivos"]} == {"2026-12-15"}
    assert _llamar(cli, "listar_incentivos", {"telefono": TEL_AGENTE, "desde": "2027-01-01"})["count"] == 1

    # deshacer un pago
    assert _llamar(cli, "marcar_incentivo_pagado", {"incentivo_id": qr["incentivo_id"],
                                                    "fecha_pago": ""})["fecha_pago"] is None
