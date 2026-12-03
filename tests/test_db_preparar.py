"""Fase 0 de la separación (docs/plan-separacion-repos.md):
- Solo el servicio dueño aplica schema.sql (env APLICAR_SCHEMA).
- La capa DB no importa código de bots (hooks registrados desde afuera).
- Propietarios no carga el panel para leer un flag.
"""
import re
import sys


class _ConnFalsa:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(sql)

        class _R:
            def fetchone(self_inner):
                return (1,)  # "datos_iniciales" ya cargados

            def fetchall(self_inner):
                return []
        return _R()

    def commit(self):
        pass

    def transaction(self):
        import contextlib
        return contextlib.nullcontext()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _PoolFalso:
    def __init__(self):
        self.conn = _ConnFalsa()

    def connection(self):
        return self.conn


def test_aplicar_schema_default_es_1(monkeypatch):
    from app import db
    monkeypatch.delenv("APLICAR_SCHEMA", raising=False)
    assert db.aplica_schema() is True
    monkeypatch.setenv("APLICAR_SCHEMA", "0")
    assert db.aplica_schema() is False


def test_aplicar_schema_0_no_corre_schema_pero_si_hooks(monkeypatch):
    from app import db
    monkeypatch.setenv("APLICAR_SCHEMA", "0")
    llamados = []
    monkeypatch.setattr(db, "_HOOKS_AL_PREPARAR", [lambda c: llamados.append(c)])
    pool = _PoolFalso()
    db._preparar(pool)
    assert llamados == [pool.conn]
    assert pool.conn.sql == []  # ni lock ni schema


def test_aplicar_schema_1_toma_lock_antes_del_schema(monkeypatch):
    from app import db
    monkeypatch.setenv("APLICAR_SCHEMA", "1")
    monkeypatch.setattr(db, "_HOOKS_AL_PREPARAR", [])
    pool = _PoolFalso()
    db._preparar(pool)
    assert "pg_advisory_xact_lock" in pool.conn.sql[0]
    assert "CREATE TABLE" in pool.conn.sql[1].upper()


def test_hook_que_falla_no_rompe_preparar(monkeypatch):
    from app import db
    monkeypatch.setenv("APLICAR_SCHEMA", "0")

    def _explota(conn):
        raise RuntimeError("boom")
    monkeypatch.setattr(db, "_HOOKS_AL_PREPARAR", [_explota])
    db._preparar(_PoolFalso())  # no lanza


def test_registrar_hook_es_idempotente(monkeypatch):
    from app import db
    monkeypatch.setattr(db, "_HOOKS_AL_PREPARAR", [])

    def h(conn):
        pass
    db.registrar_hook_preparar(h)
    db.registrar_hook_preparar(h)
    assert db._HOOKS_AL_PREPARAR == [h]


def test_bot_qr_registra_hook_de_conjuntos():
    from app import db
    from app.petra_visitante import router
    assert router._refrescar_conjuntos_cache in db._HOOKS_AL_PREPARAR


def test_db_no_importa_bots():
    src = open("app/db.py", encoding="utf-8").read()
    for prohibido in ("petra_visitante", "petra_agents", "petra_panel",
                      "petra_kapso"):
        assert not re.search(rf"^\s*(from|import)\s+app\.{prohibido}\b|import_module\(['\"]app\.{prohibido}",
                             src, re.M), f"db.py no debe importar {prohibido}"


def test_asistente_lee_flag_sin_cargar_panel(monkeypatch):
    from app import asistente
    from app.panel import flags
    monkeypatch.setitem(flags._FLAGS_CACHE, "data", {"asistente_borradores": True})
    monkeypatch.setitem(flags._FLAGS_CACHE, "ts", 1e18)
    monkeypatch.delitem(sys.modules, "app.petra_panel", raising=False)
    assert asistente._activo() is True
    assert "app.petra_panel" not in sys.modules
