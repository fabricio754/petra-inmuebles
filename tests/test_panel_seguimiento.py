"""El panel lee las etapas del embudo desde propietarios.seguimiento (no de
las columnas viejas de inmuebles_visitante, que se van a borrar)."""
import os

import psycopg
import pytest

os.environ.setdefault("PANEL_TOKEN", "test-panel-token")

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")
TOK = {"token": os.environ["PANEL_TOKEN"]}
TEL = "570000031001"  # ficticio


@pytest.fixture
def datos():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        c.execute("DELETE FROM conjuntos_visitante WHERE codigo='TSEG1'")
        cid = c.execute("INSERT INTO conjuntos_visitante (codigo, nombre) "
                        "VALUES ('TSEG1', 'Seg') RETURNING id").fetchone()[0]
        iid = c.execute("INSERT INTO inmuebles_visitante (conjunto_id, operacion, nro, activo, "
                        "propietario_telefono, precio, m2) VALUES (%s,'venta','101',TRUE,%s,5,50) "
                        "RETURNING id", (cid, TEL)).fetchone()[0]
        # Solo en la tabla nueva: el panel tiene que verlo igual.
        c.execute("ALTER TABLE propietarios.seguimiento DISABLE TRIGGER USER")
        c.execute("UPDATE propietarios.seguimiento SET bienvenida_at=NOW(), "
                  "datos_confirmado_at=NOW() WHERE inmueble_id=%s", (iid,))
        c.execute("ALTER TABLE propietarios.seguimiento ENABLE TRIGGER USER")
        yield cid, iid
        c.execute("DELETE FROM inmuebles_visitante WHERE id=%s", (iid,))
        c.execute("DELETE FROM conjuntos_visitante WHERE id=%s", (cid,))


def test_funnel_y_detalle(datos):
    from app import petra_panel as pp
    cid, iid = datos
    d = next(r for g in pp._detalle_propietarios() for r in g[1] if r["id"] == iid)
    assert d["etapa"] == "bienvenida"
    assert pp._funnel_propietarios()  # la consulta corre


def test_pantallas(datos, caplog):
    import logging
    caplog.set_level(logging.WARNING)
    from app.panel_server import app
    cid, iid = datos
    cli = app.test_client()
    for url in ("/panel/petra/v2/inmuebles", f"/panel/petra/v2/inmuebles?cid={cid}",
                "/panel/petra/visitante", f"/panel/petra/visitante/conjuntos/{cid}/inmuebles",
                "/panel/petra/v2/oferta", "/panel/petra/v2/conjuntos",
                "/panel/petra/v2/activos",
                "/panel/petra/v2/difusiones/listado?etapa=con_bienvenida&dias=1",
                "/panel/petra/v2/difusiones/muestra?etapa=con_bienvenida&template=bienvenida_petra",
                "/panel/petra/v2/difusiones/preview?etapa=con_bienvenida"):
        sep = "&" if "?" in url else "?"
        r = cli.get(f"{url}{sep}token={TOK['token']}")
        assert r.status_code == 200, (url, r.status_code)
        j = r.get_json(silent=True)
        assert not (isinstance(j, dict) and j.get("error")), (url, j)
    malos = [r for r in caplog.records if r.exc_info]
    assert not malos, [(r.getMessage(), str(r.exc_info[1])[:200]) for r in malos]


def test_retroceder_usa_seguimiento(datos, monkeypatch):
    from app import petra_panel as pp
    from app.panel_server import app
    cid, iid = datos
    llamadas = []
    monkeypatch.setattr(pp._interno, "llamar",
                        lambda srv, ruta, datos=None, **kw: llamadas.append((ruta, datos)) or {})
    r = app.test_client().post(f"/panel/petra/v2/inmuebles/{iid}/retroceder-etapa",
                               data=TOK)
    # Etapa sale de seguimiento: datos confirmados → se limpia esa columna.
    assert r.get_json()["etapa_anterior"] == "confirmar_datos"
    assert llamadas == [(f"/seguimiento/{iid}/limpiar", {"campo": "datos_confirmado_at"})]
