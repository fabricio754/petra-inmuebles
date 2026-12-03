"""API interna del servicio propietarios: /interno/v1/* (Fase 2).

El panel la usa para cambiar datos de propietarios (hoy: las etapas del
seguimiento de cada inmueble) sin escribir en sus tablas.
"""
import logging

from flask import Blueprint, jsonify, request

from app import db
from app.interno import VERSION, requiere_token

log = logging.getLogger("petra")

interno_bp = Blueprint("propietarios_interno", __name__,
                       url_prefix=f"/interno/{VERSION}")

# Etapas del seguimiento que se marcan con fecha (propietarios.seguimiento).
CAMPOS_ETAPA = (
    "datos_confirmado_at", "datos_pedidos_a_propietario_at", "bienvenida_at",
    "ofrecer_petra_at", "ofrecer_credito_at", "mandato_at",
)


@interno_bp.get("/salud")
@requiere_token
def salud():
    return jsonify({"ok": True, "servicio": "propietarios"})


def _campo_valido():
    datos = request.get_json(silent=True) or {}
    campo = datos.get("campo")
    if campo not in CAMPOS_ETAPA:
        return None, datos
    return campo, datos


def _existe(conn, iid):
    return conn.execute("SELECT 1 FROM inmuebles_visitante WHERE id = %s",
                        (iid,)).fetchone() is not None


@interno_bp.post("/seguimiento/<int:iid>/marcar")
@requiere_token
def seguimiento_marcar(iid):
    """Marca una etapa con la fecha de ahora.
    Body: {"campo": "<etapa>_at", "solo_si_vacio": true}
    Con solo_si_vacio (default) no pisa una fecha que ya existe."""
    campo, datos = _campo_valido()
    if not campo:
        return jsonify({"error": "campo_invalido", "validos": CAMPOS_ETAPA}), 400
    solo_si_vacio = datos.get("solo_si_vacio", True) is not False
    with db._conexion_directa(timeout=10) as conn:
        if not _existe(conn, iid):
            return jsonify({"error": "inmueble_no_encontrado"}), 404
        cond = f"WHERE propietarios.seguimiento.{campo} IS NULL" if solo_si_vacio else ""
        fila = conn.execute(
            f"INSERT INTO propietarios.seguimiento (inmueble_id, {campo}, actualizado_en) "
            f"VALUES (%s, NOW(), NOW()) "
            f"ON CONFLICT (inmueble_id) DO UPDATE "
            f"   SET {campo} = NOW(), actualizado_en = NOW() {cond} "
            f"RETURNING {campo}", (iid,)).fetchone()
        conn.commit()
    log.info("[interno] seguimiento %s marcar %s (cambió=%s)", iid, campo, bool(fila))
    return jsonify({"ok": True, "cambio": bool(fila),
                    campo: fila[0].isoformat() if fila else None})


@interno_bp.post("/seguimiento/<int:iid>/limpiar")
@requiere_token
def seguimiento_limpiar(iid):
    """Borra la fecha de una etapa (deshacer / retroceder). Body: {"campo": ...}"""
    campo, _ = _campo_valido()
    if not campo:
        return jsonify({"error": "campo_invalido", "validos": CAMPOS_ETAPA}), 400
    with db._conexion_directa(timeout=10) as conn:
        if not _existe(conn, iid):
            return jsonify({"error": "inmueble_no_encontrado"}), 404
        conn.execute(
            f"UPDATE propietarios.seguimiento SET {campo} = NULL, actualizado_en = NOW() "
            f" WHERE inmueble_id = %s", (iid,))
        conn.commit()
    log.info("[interno] seguimiento %s limpiar %s", iid, campo)
    return jsonify({"ok": True})
