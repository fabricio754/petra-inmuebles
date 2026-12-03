"""MCP: una persona = una ficha. crear_agente reutiliza la ficha existente y
cambiar_telefono_agente fusiona si el número nuevo ya es de otra ficha."""
import json
import os

import psycopg
import pytest
from flask import Flask

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")

PROV = "570000009901"          # teléfono provisional de la agente
REAL = "573009990031"          # número real (ya existe como interesada)
OTRA = "573009990032"
TELS = (PROV, REAL, OTRA)
COD = "TESTFICHA"


def _q(sql, args=()):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture
def c(monkeypatch):
    from app.petra_mcp import petra_mcp_bp
    monkeypatch.setenv("PETRA_MCP_KEY", "llave-test")
    app = Flask(__name__)
    app.register_blueprint(petra_mcp_bp)
    _limpiar()
    yield app.test_client()
    _limpiar()


def _limpiar():
    _q("DELETE FROM petra_contactos WHERE telefono = ANY(%s)", (list(TELS),))
    _q("DELETE FROM conjuntos_visitante WHERE codigo = %s", (COD,))


def _llamar(c, tool, args):
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": tool, "arguments": args}},
               headers={"Authorization": "Bearer llave-test"})
    assert r.status_code == 200, r.get_json()
    return json.loads(r.get_json()["result"]["content"][0]["text"])


def _contacto(tel, nombre="X", meta=None):
    return _q("INSERT INTO petra_contactos (telefono, nombre, meta) VALUES (%s, %s, %s::jsonb) "
              "RETURNING id", (tel, nombre, json.dumps(meta or {})))[0][0]


def _ids(tel):
    return [r[0] for r in _q("SELECT id FROM petra_contactos WHERE telefono = %s", (tel,))]


def test_crear_agente_reutiliza_ficha_aunque_falte_el_57(c):
    cid = _contacto(REAL, "Ana😃")
    _q("INSERT INTO petra_contacto_roles (contacto_id, rol) VALUES (%s, 'interesado')", (cid,))
    r = _llamar(c, "crear_agente", {"nombre": "Ana Pérez", "telefono": REAL[2:]})
    assert r["ok"] and r["telefono"] == REAL
    assert r["ficha_existente"] and r["otros_roles"] == ["interesado"]
    assert _ids(REAL) == [cid]
    roles = {x[0] for x in _q("SELECT rol FROM petra_contacto_roles WHERE contacto_id = %s", (cid,))}
    assert roles == {"interesado", "agente_petra"}


def test_crear_agente_nueva(c):
    r = _llamar(c, "crear_agente", {"nombre": "Nueva", "telefono": OTRA})
    assert r["ok"] and "ficha_existente" not in r


def test_cambiar_telefono_fusiona_fichas(c):
    _llamar(c, "crear_agente", {"nombre": "Ana Pérez", "telefono": PROV})
    agente = _ids(PROV)[0]
    vieja = _contacto(REAL, "Ana😃", {"visitante_estado": "venta_flow"})
    _q("INSERT INTO petra_contacto_roles (contacto_id, rol) VALUES (%s, 'interesado')", (vieja,))

    r = _llamar(c, "cambiar_telefono_agente", {"telefono_actual": PROV,
                                               "telefono_nuevo": REAL[2:]})
    assert r["ok"] and r["fusionada_con_ficha"] == vieja
    assert _ids(REAL) == [agente] and _ids(PROV) == []
    meta, nombre = _q("SELECT meta, nombre FROM petra_contactos WHERE id = %s", (agente,))[0]
    assert meta["visitante_estado"] == "venta_flow" and nombre == "Ana Pérez"
    roles = {x[0] for x in _q("SELECT rol FROM petra_contacto_roles WHERE contacto_id = %s", (agente,))}
    assert roles == {"interesado", "agente_petra"}


def test_no_fusiona_dos_agentes(c):
    _llamar(c, "crear_agente", {"nombre": "A", "telefono": PROV})
    _llamar(c, "crear_agente", {"nombre": "B", "telefono": REAL})
    r = _llamar(c, "cambiar_telefono_agente", {"telefono_actual": PROV, "telefono_nuevo": REAL})
    assert r["error"].startswith("telefono_nuevo_es_de_otra_agente")
    assert len(_ids(PROV)) == 1 and len(_ids(REAL)) == 1


def test_si_los_datos_chocan_no_cambia_nada(c):
    _llamar(c, "crear_agente", {"nombre": "A", "telefono": PROV})
    agente = _ids(PROV)[0]
    vieja = _contacto(REAL)
    conj = _q("INSERT INTO conjuntos_visitante (codigo, nombre) VALUES (%s, 'Test') "
              "RETURNING id", (COD,))[0][0]
    tabla = _q("SELECT COALESCE(to_regclass('qr.petra_agente_conjuntos'), "
               "to_regclass('public.petra_agente_conjuntos'))::text")[0][0]
    if not tabla:
        pytest.skip("DB sin petra_agente_conjuntos")
    for cid in (agente, vieja):   # las dos fichas ligadas al mismo conjunto
        _q(f"INSERT INTO {tabla} (contacto_id, conjunto_id) VALUES (%s, %s)",
           (cid, conj))
    r = _llamar(c, "cambiar_telefono_agente", {"telefono_actual": PROV, "telefono_nuevo": REAL})
    assert r["error"] == "no_se_puede_fusionar" and "petra_agente_conjuntos" in r["detalle"]
    assert _ids(PROV) == [agente] and _ids(REAL) == [vieja]
    assert _q(f"SELECT count(*) FROM {tabla} WHERE conjunto_id = %s", (conj,))[0][0] == 2


def test_cambiar_telefono_actualiza_incentivos(c):
    if not _q("SELECT to_regclass('qr.agente_incentivos')")[0][0]:
        pytest.skip("DB sin qr.agente_incentivos")
    _llamar(c, "crear_agente", {"nombre": "A", "telefono": PROV})
    agente = _ids(PROV)[0]
    _q("INSERT INTO qr.agente_incentivos (contacto_id, telefono, tipo, valor, fecha) "
       "VALUES (%s, %s, 'instalacion_qr', 20000, CURRENT_DATE)", (agente, PROV))
    _contacto(REAL)
    assert _llamar(c, "cambiar_telefono_agente", {"telefono_actual": PROV,
                                                  "telefono_nuevo": REAL})["ok"]
    assert _q("SELECT telefono FROM qr.agente_incentivos WHERE contacto_id = %s",
              (agente,)) == [(REAL,)]
    _q("DELETE FROM qr.agente_incentivos WHERE contacto_id = %s", (agente,))
