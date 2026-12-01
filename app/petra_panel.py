"""Panel UI para operar la plataforma Petra (oportunidades, casos, visitas,
agentes, errores de integración). Reutiliza el mismo token del panel
productivo (?token=<PANEL_TOKEN>)."""
import os
import logging
from flask import Blueprint, render_template, request, redirect, url_for, abort

from app import db as _db

petra_panel_bp = Blueprint("petra_panel", __name__, url_prefix="/panel/petra")


def _check_token():
    expected = (os.environ.get("PANEL_TOKEN") or "").strip()
    if not expected:
        return True  # dev mode: sin token
    got = (request.args.get("token") or request.form.get("token") or "").strip()
    if got != expected:
        abort(403)
    return True


def _detect_role():
    """Devuelve 'fabricio' | 'sebastian' | None según el token enviado.
    - PANEL_TOKEN           → fabricio (admin, ve todo)
    - PANEL_TOKEN_HERMANO   → sebastian (solo /panel/petra/hermano)
    Si ninguno está configurado (dev local), devuelve 'fabricio'.
    """
    token = (request.args.get("token") or request.form.get("token") or "").strip()
    fab = (os.environ.get("PANEL_TOKEN") or "").strip()
    seb = (os.environ.get("PANEL_TOKEN_HERMANO") or "").strip()
    if not fab and not seb:
        return 'fabricio'  # dev
    if fab and token == fab:
        return 'fabricio'
    if seb and token == seb:
        return 'sebastian'
    return None


def _require_hermano():
    """Solo acepta PANEL_TOKEN_HERMANO."""
    expected = (os.environ.get("PANEL_TOKEN_HERMANO") or "").strip()
    if not expected:
        abort(403)
    got = (request.args.get("token") or request.form.get("token") or "").strip()
    if got != expected:
        abort(403)
    return True


def _rows(conn, sql, params=()):
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# =============================================================================
# Vista principal
# =============================================================================


def _metricas_piloto(conn):
    """KPIs del piloto Petra para el dashboard."""
    def scalar(sql, params=()):
        try:
            r = conn.execute(sql, params).fetchone()
            return (r[0] if r else 0) or 0
        except Exception:
            return 0

    kpis = {}
    # ---- Red Petra (tablas reales en uso: conjuntos_visitante,
    #     inmuebles_visitante, petra_contacto_roles) --------------------
    kpis["conjuntos_total"] = scalar("SELECT COUNT(*) FROM conjuntos_visitante")
    kpis["conjuntos_7d"] = scalar(
        "SELECT COUNT(*) FROM conjuntos_visitante "
        "WHERE creado_en > NOW() - interval '7 days'")
    kpis["inmuebles_vis_activos"] = scalar(
        "SELECT COUNT(*) FROM inmuebles_visitante WHERE activo=TRUE")
    kpis["inmuebles_vis_arr"] = scalar(
        "SELECT COUNT(*) FROM inmuebles_visitante "
        "WHERE activo=TRUE AND operacion='arriendo'")
    kpis["inmuebles_vis_ven"] = scalar(
        "SELECT COUNT(*) FROM inmuebles_visitante "
        "WHERE activo=TRUE AND operacion='venta'")
    kpis["inmuebles_vis_7d"] = scalar(
        "SELECT COUNT(*) FROM inmuebles_visitante "
        "WHERE creado_en > NOW() - interval '7 days'")
    kpis["inmuebles_vis_petra"] = scalar(
        "SELECT COUNT(*) FROM inmuebles_visitante "
        "WHERE activo=TRUE AND gestionado_por_petra=TRUE")

    # ---- Agentes Petra ---------------------------------------------------
    kpis["agentes_total"] = scalar(
        "SELECT COUNT(*) FROM petra_contacto_roles WHERE rol='agente_petra'")
    kpis["agentes_activas"] = scalar(
        "SELECT COUNT(*) FROM petra_contacto_roles "
        "WHERE rol='agente_petra' AND metadata->>'estado_agente'='activa'")
    kpis["agentes_recolectando"] = scalar(
        "SELECT COUNT(*) FROM petra_contacto_roles "
        "WHERE rol='agente_petra' AND metadata->>'estado_agente'='recolectando'")
    kpis["agentes_capacitacion"] = scalar(
        "SELECT COUNT(*) FROM petra_contacto_roles "
        "WHERE rol='agente_petra' "
        "AND metadata->>'estado_agente' IN "
        "   ('inscrito','bienvenida_enviada','esperando_capacitacion_dia1',"
        "    'en_capacitacion')")
    kpis["agentes_autorizando"] = scalar(
        "SELECT COUNT(*) FROM petra_contacto_roles "
        "WHERE rol='agente_petra' "
        "AND metadata->>'estado_agente' IN "
        "   ('capacitacion_completa','autorizacion_pendiente','kit_pendiente',"
        "    'kit_enviado')")
    kpis["agentes_pausadas"] = scalar(
        "SELECT COUNT(*) FROM petra_contacto_roles "
        "WHERE rol='agente_petra' AND metadata->>'estado_agente' IN "
        "('pausada','autorizacion_rechazada')")
    kpis["agentes_7d"] = scalar(
        "SELECT COUNT(*) FROM petra_contacto_roles "
        "WHERE rol='agente_petra' AND created_at > NOW() - interval '7 days'")
    # Tasa de inscripción = agentes con estado >= 'inscrito' / total
    completadas = (kpis["agentes_total"] - kpis["agentes_recolectando"])
    kpis["tasa_inscripcion_pct"] = int(
        round(100 * completadas / kpis["agentes_total"])
    ) if kpis["agentes_total"] else 0

    # ---- Visitantes QR / Interesados -------------------------------------
    kpis["interesados_qr_total"] = scalar(
        "SELECT COUNT(*) FROM petra_interesados_qr")
    kpis["interesados_qr_7d"] = scalar(
        "SELECT COUNT(*) FROM petra_interesados_qr "
        "WHERE creado_en > NOW() - interval '7 days'")
    kpis["interesados_qr_24h"] = scalar(
        "SELECT COUNT(*) FROM petra_interesados_qr "
        "WHERE creado_en > NOW() - interval '24 hours'")
    # Promedio de inmuebles por solicitud (señal multi-select).
    try:
        r = conn.execute(
            "SELECT ROUND(AVG(COALESCE(ARRAY_LENGTH(inmueble_ids, 1), 0))::numeric, 1) "
            "FROM petra_interesados_qr "
            "WHERE creado_en > NOW() - interval '30 days'"
        ).fetchone()
        kpis["interesados_avg_items"] = float(r[0]) if r and r[0] is not None else 0.0
    except Exception:
        kpis["interesados_avg_items"] = 0.0
    kpis["visitante_contactos_7d"] = scalar(
        "SELECT COUNT(DISTINCT telefono) FROM visitante_contactos "
        "WHERE created_at > NOW() - interval '7 days'")

    # ---- Conversaciones (salud WhatsApp) ---------------------------------
    kpis["msgs_in_24h"] = scalar(
        "SELECT COUNT(*) FROM mensajes "
        "WHERE direccion='in' AND fecha > NOW() - interval '24 hours'")
    kpis["msgs_out_24h"] = scalar(
        "SELECT COUNT(*) FROM mensajes "
        "WHERE direccion='out' AND fecha > NOW() - interval '24 hours'")
    kpis["msgs_failed_24h"] = scalar(
        "SELECT COUNT(*) FROM mensajes "
        "WHERE direccion='out' AND estado_entrega='failed' "
        "AND fecha > NOW() - interval '24 hours'")
    out24 = kpis["msgs_out_24h"] or 0
    kpis["msgs_failed_24h_pct"] = int(
        round(100 * kpis["msgs_failed_24h"] / out24)) if out24 else 0

    # ---- Legacy "pipeline comercial" (tablas que casi no se usan todavía)
    # Conservado por si en un futuro arrancan las oportunidades formales.
    kpis["edificios_activos"] = scalar("SELECT COUNT(*) FROM petra_edificios WHERE activo=TRUE")
    kpis["agentes_operativos"] = kpis["agentes_activas"]  # alias por compat con template
    kpis["inmuebles_activos"] = kpis["inmuebles_vis_activos"]  # alias
    kpis["inmuebles_borrador"] = 0  # tabla legacy
    kpis["inmuebles_cerrados_7d"] = scalar(
        "SELECT COUNT(*) FROM petra_inmuebles "
        "WHERE estado IN ('vendido','arrendado') "
        "AND updated_at > NOW() - interval '7 days'")
    # Oportunidades (pipeline)
    kpis["ops_abiertas"] = scalar(
        "SELECT COUNT(*) FROM petra_oportunidades "
        "WHERE estado NOT IN ('cerrado_ganado','cerrado_perdido')")
    kpis["ops_ganadas_30d"] = scalar(
        "SELECT COUNT(*) FROM petra_oportunidades "
        "WHERE estado='cerrado_ganado' AND cerrado_at > NOW() - interval '30 days'")
    kpis["ops_perdidas_30d"] = scalar(
        "SELECT COUNT(*) FROM petra_oportunidades "
        "WHERE estado='cerrado_perdido' AND cerrado_at > NOW() - interval '30 days'")
    cerradas = kpis["ops_ganadas_30d"] + kpis["ops_perdidas_30d"]
    kpis["conversion_30d_pct"] = int(
        round(100 * kpis["ops_ganadas_30d"] / cerradas)) if cerradas else 0
    # Casos de soporte
    kpis["casos_abiertos"] = scalar(
        "SELECT COUNT(*) FROM petra_casos_soporte "
        "WHERE estado IN ('abierto','en_gestion','pendiente_cliente')")
    kpis["casos_escalados"] = scalar(
        "SELECT COUNT(*) FROM petra_casos_soporte WHERE estado='escalado'")
    kpis["casos_sla_vencido"] = scalar(
        "SELECT COUNT(*) FROM petra_casos_soporte "
        "WHERE primera_respuesta_at IS NULL "
        "AND sla_primera_respuesta_at < NOW() "
        "AND estado IN ('abierto','en_gestion','escalado')")
    # Visitas
    kpis["visitas_proximas_7d"] = scalar(
        "SELECT COUNT(*) FROM petra_visitas "
        "WHERE estado IN ('programada','confirmada') "
        "AND programada_at BETWEEN NOW() AND NOW() + interval '7 days'")
    kpis["visitas_realizadas_30d"] = scalar(
        "SELECT COUNT(*) FROM petra_visitas "
        "WHERE estado='realizada' AND updated_at > NOW() - interval '30 days'")
    # Integraciones (salud)
    kpis["dead_letters"] = scalar(
        "SELECT COUNT(*) FROM petra_integracion_errores WHERE estado='dead_letter'")
    kpis["errores_pendientes"] = scalar(
        "SELECT COUNT(*) FROM petra_integracion_errores "
        "WHERE estado IN ('pendiente_retry','reintentando')")
    # LLM / observabilidad (últimas 24h)
    kpis["llm_requests_24h"] = scalar(
        "SELECT COUNT(*) FROM petra_llm_logs WHERE created_at > NOW() - interval '24 hours'")
    kpis["llm_latencia_promedio_ms"] = scalar(
        "SELECT COALESCE(AVG(latencia_ms)::int, 0) FROM petra_llm_logs "
        "WHERE created_at > NOW() - interval '24 hours' AND error IS NULL OR error = ''")
    kpis["llm_errores_24h"] = scalar(
        "SELECT COUNT(*) FROM petra_llm_logs "
        "WHERE created_at > NOW() - interval '24 hours' "
        "AND error IS NOT NULL AND error != ''")
    # Oportunidades por tipo (para pie chart conceptual, hoy solo números)
    try:
        rows = conn.execute(
            "SELECT tipo, COUNT(*) FROM petra_oportunidades "
            "WHERE estado NOT IN ('cerrado_ganado','cerrado_perdido') "
            "GROUP BY tipo ORDER BY COUNT(*) DESC"
        ).fetchall()
        kpis["ops_por_tipo"] = [{"tipo": r[0], "count": r[1]} for r in rows]
    except Exception:
        kpis["ops_por_tipo"] = []
    return kpis


_ESTADOS_AGENTE_ORDEN = [
    "pendiente",
    "recolectando", "inscrito", "bienvenida_enviada",
    "esperando_capacitacion_dia1", "en_capacitacion",
    "capacitacion_completa", "autorizacion_pendiente",
    "autorizacion_rechazada", "kit_pendiente", "kit_enviado",
    "activa", "pausada", "certificado",
]

_ESTADOS_LABEL = {
    "pendiente": "Pendiente (re-contactar)",
    "recolectando": "Recolectando datos",
    "inscrito": "Inscrito",
    "bienvenida_enviada": "Bienvenida enviada",
    "esperando_capacitacion_dia1": "Esperando día 1",
    "en_capacitacion": "En capacitación",
    "capacitacion_completa": "Capacitación OK",
    "autorizacion_pendiente": "Autorización pendiente",
    "autorizacion_rechazada": "Autorización rechazada",
    "kit_pendiente": "Kit pendiente",
    "kit_enviado": "Kit enviado",
    "activa": "Activa",
    "pausada": "Pausada",
    "certificado": "Certificada",
}


def _cargar_agentes(conn, estado=None, q=None):
    """Lista enriquecida de agentes con filtros opcionales:
      - estado: filtra por metadata.estado_agente exacto
      - q: substring (case-insensitive) de nombre o teléfono
    Trae conteos de edificios/inmuebles y última actividad IN.
    """
    where = ["r.rol = 'agente_petra'"]
    params = []
    if estado:
        where.append("r.metadata->>'estado_agente' = %s")
        params.append(estado)
    if q:
        where.append("(LOWER(c.nombre) LIKE %s OR c.telefono LIKE %s)")
        qlike = f"%{q.lower()}%"
        params.extend([qlike, f"%{q}%"])
    where_sql = " AND ".join(where)
    sql = f"""
        SELECT r.contacto_id, c.telefono, c.nombre, c.username,
               r.metadata->>'estado_agente' AS estado_agente,
               r.metadata->>'ciudad'       AS ciudad,
               COALESCE((r.metadata->>'videos_vistos')::int, 0) AS videos_vistos,
               r.metadata->>'origen'       AS origen,
               r.metadata->>'bot_pausado'  AS bot_pausado,
               r.metadata->>'inscrito_at'  AS inscrito_at,
               r.updated_at,
               (SELECT MAX(fecha) FROM mensajes
                 WHERE telefono = c.telefono AND direccion = 'in') AS ultimo_in,
               (SELECT COUNT(*) FROM conjuntos_visitante
                 WHERE creado_por_cid = c.id)                      AS n_edificios,
               (SELECT COUNT(*) FROM inmuebles_visitante iv
                  JOIN conjuntos_visitante cv ON cv.id = iv.conjunto_id
                 WHERE cv.creado_por_cid = c.id
                   AND iv.activo = TRUE)                            AS n_inmuebles
          FROM petra_contacto_roles r
          JOIN petra_contactos c ON c.id = r.contacto_id
         WHERE {where_sql}
         ORDER BY r.updated_at DESC
         LIMIT 200
    """
    return _rows(conn, sql, tuple(params))


def _resumen_estados_agentes(conn):
    """Devuelve {estado: count} para pills tipo kanban arriba del listado."""
    try:
        rows = conn.execute(
            "SELECT COALESCE(r.metadata->>'estado_agente', '—') AS estado, "
            "       COUNT(*) "
            "FROM petra_contacto_roles r "
            "WHERE r.rol = 'agente_petra' "
            "GROUP BY COALESCE(r.metadata->>'estado_agente', '—')"
        ).fetchall()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return []
    conteo = {r[0] or "—": r[1] for r in rows}
    # Orden consistente: estados conocidos en el orden del flow, resto al final.
    conocidos = [(e, conteo.pop(e, 0)) for e in _ESTADOS_AGENTE_ORDEN]
    extras = sorted(conteo.items(), key=lambda x: -x[1])
    out = []
    for e, n in conocidos + extras:
        if n == 0:
            continue
        out.append({
            "estado": e,
            "label": _ESTADOS_LABEL.get(e, e),
            "count": n,
        })
    return out


@petra_panel_bp.get("")
def panel_home():
    _check_token()
    tab = request.args.get("tab", "oportunidades")
    token = request.args.get("token", "")
    with _db._conexion_directa(timeout=15) as conn:
        contexto = {
            "tab": tab,
            "token": token,
            "oportunidades": _rows(conn,
                """SELECT o.id, o.tipo, o.estado, o.valor_cop, o.origen,
                          o.updated_at, c.telefono, c.nombre,
                          o.inmueble_id
                   FROM petra_oportunidades o
                   JOIN petra_contactos c ON c.id = o.contacto_id
                   ORDER BY o.updated_at DESC LIMIT 100"""),
            "casos": _rows(conn,
                """SELECT k.id, k.categoria, k.prioridad, k.estado,
                          k.descripcion, k.responsable_humano,
                          k.sla_primera_respuesta_at, k.primera_respuesta_at,
                          k.created_at, c.telefono, c.nombre
                   FROM petra_casos_soporte k
                   JOIN petra_contactos c ON c.id = k.contacto_id
                   ORDER BY
                     CASE k.prioridad WHEN 'critica' THEN 0 WHEN 'alta' THEN 1
                                      WHEN 'media' THEN 2 ELSE 3 END,
                     k.created_at ASC LIMIT 100"""),
            "visitas": _rows(conn,
                """SELECT v.id, v.tipo, v.estado, v.programada_at,
                          v.inmueble_id, v.observaciones,
                          ca.nombre AS agente_nombre, ca.telefono AS agente_tel,
                          ci.nombre AS interesado_nombre, ci.telefono AS interesado_tel
                   FROM petra_visitas v
                   LEFT JOIN petra_contactos ca ON ca.id = v.agente_id
                   LEFT JOIN petra_contactos ci ON ci.id = v.interesado_id
                   ORDER BY v.programada_at DESC NULLS LAST LIMIT 100"""),
            "agentes": _cargar_agentes(
                conn,
                estado=request.args.get("estado_f", "").strip(),
                q=request.args.get("q", "").strip(),
            ),
            "agentes_resumen": _resumen_estados_agentes(conn),
            "errores": _rows(conn,
                """SELECT id, proveedor, operacion, entidad_tipo, entidad_id,
                          error_mensaje, error_codigo, intentos, max_intentos,
                          estado, proximo_intento_at, created_at
                   FROM petra_integracion_errores
                   WHERE estado IN ('pendiente_retry','reintentando','dead_letter')
                   ORDER BY
                     CASE estado WHEN 'dead_letter' THEN 0 ELSE 1 END,
                     created_at DESC LIMIT 100"""),
            "contenidos": _rows(conn,
                """SELECT id, tipo, orden, titulo, url, texto, duracion_seg,
                          descripcion, activo, created_at, updated_at
                   FROM petra_contenidos
                   ORDER BY tipo ASC, orden ASC, created_at ASC"""),
            "autorizaciones": _rows(conn,
                """SELECT a.id, a.conjunto_nombre, a.estado, a.kit_enviado_at,
                          a.aprobada_at, a.nota, a.updated_at, a.edificio_id,
                          c.telefono AS agente_tel, c.nombre AS agente_nombre
                   FROM petra_autorizaciones_admin a
                   JOIN petra_contactos c ON c.id = a.agente_id
                   ORDER BY a.updated_at DESC LIMIT 100"""),
            "anuncios_pendientes": _rows(conn,
                """SELECT a.id, a.url_anuncio, a.foto_url, a.portal, a.estado,
                          a.nota, a.cargado_at, a.created_at,
                          c.telefono AS agente_tel, c.nombre AS agente_nombre,
                          e.nombre AS edificio_nombre
                   FROM petra_anuncios_detectados a
                   JOIN petra_contactos c ON c.id = a.agente_id
                   LEFT JOIN petra_edificios e ON e.id = a.edificio_id
                   ORDER BY a.created_at DESC LIMIT 100"""),
            "mandatos": _rows(conn,
                """SELECT m.id, m.tipo, m.estado, m.comision_pct,
                          m.canon_acordado, m.exclusivo, m.plazo_meses,
                          m.firmado_at, m.updated_at, m.inmueble_id,
                          c.telefono, c.nombre
                   FROM petra_mandatos m
                   JOIN petra_contactos c ON c.id = m.contacto_id
                   ORDER BY m.updated_at DESC LIMIT 100"""),
            "ofertas": _rows(conn,
                """SELECT o.id, o.oportunidad_id, o.monto, o.estado,
                          o.condiciones, o.respuesta_propietario,
                          o.respondida_at, o.created_at,
                          c.telefono, c.nombre
                   FROM petra_ofertas o
                   LEFT JOIN petra_contactos c ON c.id = o.interesado_id
                   ORDER BY o.created_at DESC LIMIT 100"""),
            "postulaciones": _rows(conn,
                """SELECT p.id, p.inmueble_id, p.oportunidad_id, p.estado,
                          p.codeudor_nombre, p.codeudor_tel, p.ingresos_decl,
                          p.nota, p.created_at,
                          c.telefono, c.nombre
                   FROM petra_postulaciones_arriendo p
                   LEFT JOIN petra_contactos c ON c.id = p.interesado_id
                   ORDER BY p.created_at DESC LIMIT 100"""),
            "pagos_arriendo": _rows(conn,
                """SELECT pa.id, pa.mes_anio, pa.monto_esperado,
                          pa.monto_pagado, pa.estado, pa.pagado_at,
                          pa.comprobante_url, pa.updated_at,
                          c.telefono, c.nombre, aa.canon
                   FROM petra_pagos_arriendo pa
                   JOIN petra_administraciones_arriendo aa ON aa.id = pa.administracion_id
                   JOIN petra_contactos c ON c.id = aa.propietario_id
                   ORDER BY pa.mes_anio DESC, pa.updated_at DESC LIMIT 100"""),
            "kpis": _metricas_piloto(conn),
        }
    # Textos editables (FASE A). Se cargan por categoría para el panel.
    from app.petra_agents import textos as _textos_mod
    textos_lista = _textos_mod.listar_textos()
    contexto["textos"] = textos_lista
    contexto["textos_por_categoria"] = _agrupar_textos(textos_lista)
    # Simulador — presets + textos relacionados de cada estación
    from app.petra_agents import simulador as _sim_mod
    from app.petra_agents import textos as _textos_mod
    todos_textos = _textos_mod.listar_textos()
    textos_por_clave = {t["clave"]: t for t in todos_textos}
    # Carga toda la media_estacion de una vez. Las agrupa por estado (fallback
    # cuando clave_texto es NULL) y por clave de mensaje puntual.
    media_por_estado = {}
    media_por_clave = {}
    try:
        with _db._conexion_directa(timeout=10) as conn:
            rows = conn.execute(
                "SELECT id, estado_key, clave_texto, titulo, url, activo, created_at "
                "FROM petra_media_estacion ORDER BY estado_key, orden, id"
            ).fetchall()
        for r in rows:
            item = {
                "id": r[0], "titulo": r[3], "url": r[4],
                "activo": r[5], "created_at": r[6],
                "clave_texto": r[2],
            }
            if r[2]:
                media_por_clave.setdefault(r[2], []).append(item)
            else:
                media_por_estado.setdefault(r[1], []).append(item)
    except Exception:
        pass
    # Mensajes extra agrupados por parent_clave
    extras_por_clave = {}
    try:
        with _db._conexion_directa(timeout=10) as conn:
            rows = conn.execute(
                "SELECT id, parent_clave, orden, contenido, activo "
                "FROM petra_mensajes_extra "
                "ORDER BY parent_clave, orden, id"
            ).fetchall()
        for r in rows:
            extras_por_clave.setdefault(r[1], []).append({
                "id": r[0], "orden": r[2], "contenido": r[3], "activo": r[4],
            })
    except Exception:
        pass
    # Botones editables por estación. Default = los que el flow envía hoy
    # hardcodeados; override permite ocultarlos. Custom = agregados aquí.
    DEFAULTS_BOTONES_POR_ESTADO = {
        "registro_pendiente_confirmacion": [
            {"id": "ONBAG_CONFIRM", "titulo": "✅ Registrarme"},
            {"id": "ONBAG_CORREGIR", "titulo": "✏️ Corregir"},
            {"id": "ONBAG_CANCELAR", "titulo": "❌ Cancelar"},
        ],
        "inscrito": [
            {"id": "ONBAG_VER_JOURNEY", "titulo": "Ver próximos pasos"},
        ],
        "bienvenida_enviada": [
            {"id": "ONBAG_EMPEZAR_AHORA", "titulo": "Empezar ahora"},
        ],
        "en_capacitacion": [
            {"id": "ONBAG_LISTO", "titulo": "✅ Listo"},
        ],
        "autorizacion_pendiente": [
            {"id": "ONBAG_INICIAR_AUTORIZACION", "titulo": "🚀 Iniciar"},
            {"id": "ONBAG_VER_MATERIAL", "titulo": "📎 Ver material"},
            {"id": "ONBAG_TENGO_DUDA", "titulo": "❓ Tengo una duda"},
            {"id": "ONBAG_YA_TENGO_AUTORIZACION", "titulo": "✅ Ya tengo autorización"},
        ],
    }
    botones_por_estado = {}
    botones_por_clave = {}
    try:
        with _db._conexion_directa(timeout=10) as conn:
            rows = conn.execute(
                "SELECT id, estado_key, tipo, boton_id, titulo, "
                "texto_respuesta, orden, activo, clave_texto "
                "FROM petra_botones_estacion ORDER BY estado_key, tipo, orden, id"
            ).fetchall()
        for r in rows:
            item = {
                "id": r[0], "tipo": r[2], "boton_id": r[3],
                "titulo": r[4], "texto_respuesta": r[5],
                "orden": r[6], "activo": r[7],
                "clave_texto": r[8],
            }
            if r[8]:
                botones_por_clave.setdefault(r[8], []).append(item)
            else:
                botones_por_estado.setdefault(r[1], []).append(item)
    except Exception:
        pass
    presets_extended = []
    for k, v in _sim_mod.PRESETS.items():
        textos_resueltos = []
        for clave in v.get("textos_claves", []):
            t = textos_por_clave.get(clave)
            textos_resueltos.append({
                "clave": clave,
                "contenido": (t["contenido"] if t else None),
                "descripcion": (t["descripcion"] if t else None),
                "cargado": bool(t),
                "activo": (t.get("activo", True) if t else True),
                "media": media_por_clave.get(clave, []),
                "botones": botones_por_clave.get(clave, []),
                "extras": extras_por_clave.get(clave, []),
            })
        estado_real = _sim_mod.estado_real_del_preset(k)
        defaults_est = DEFAULTS_BOTONES_POR_ESTADO.get(estado_real, []) if estado_real else []
        reglas_est = botones_por_estado.get(estado_real, []) if estado_real else []
        ocultos_set = {
            r["boton_id"] for r in reglas_est
            if r["tipo"] == "override" and not r["activo"]
        }
        defaults_decorados = [
            {**b, "oculto": b["id"] in ocultos_set} for b in defaults_est
        ]
        customs = [r for r in reglas_est if r["tipo"] == "custom"]
        presets_extended.append({
            "key": k, "label": v["label"], "contexto": v.get("contexto", ""),
            "grupo": v.get("grupo", "otros"),
            "categoria": v.get("categoria", "otros"),
            "textos": textos_resueltos,
            "transiciones": v.get("transiciones", []),
            "estado_real": estado_real,
            "media": media_por_estado.get(estado_real, []) if estado_real else [],
            "botones_default": defaults_decorados,
            "botones_custom": customs,
        })
    contexto["sim_presets"] = presets_extended
    contexto["sim_preset_actual"] = request.args.get("preset") or "nuevo"
    contexto["sim_estado"] = _sim_mod.estado_actual()
    # Nudges — reglas de remarketing (FASE F)
    from app.petra_agents import nudges as _nudges_mod
    contexto["nudges"] = _nudges_mod.listar_reglas(solo_activas=False)
    # Inmuebles capturados por agentes (FASE E)
    with _db._conexion_directa(timeout=10) as conn:
        contexto["inmuebles"] = _rows(conn,
            """SELECT i.id, i.modalidad, i.tipo, i.torre, i.piso,
                      i.area_m2, i.habitaciones, i.banos, i.parqueadero,
                      i.precio_millones, i.precio_arriendo_mensual_millones,
                      i.nombre_anunciante, i.telefono_contacto,
                      i.estado, i.fotos, i.notas, i.created_at,
                      e.nombre AS edificio_nombre, e.ciudad,
                      c.nombre AS agente_nombre, c.telefono AS agente_tel
               FROM petra_inmuebles i
               LEFT JOIN petra_edificios e ON e.id = i.edificio_id
               LEFT JOIN petra_contactos c ON c.id = i.capturado_por_agente_id
               ORDER BY i.created_at DESC LIMIT 100""")
    # Agentes activas (FASE D) — para el dropdown de alta de citas
    with _db._conexion_directa(timeout=10) as conn:
        contexto["agentes_activas"] = _rows(conn,
            """SELECT c.id AS cid, c.telefono, c.nombre,
                      r.metadata->>'conjunto' AS conjunto
               FROM petra_contacto_roles r
               JOIN petra_contactos c ON c.id = r.contacto_id
               WHERE r.rol = 'agente_petra'
                 AND r.metadata->>'estado_agente' = 'activa'
               ORDER BY c.nombre ASC NULLS LAST""")
    # Kits a enviar (FASE C) — agentes con estado kit_pendiente que ya
    # capturaron dirección completa y esperan despacho humano.
    with _db._conexion_directa(timeout=10) as conn:
        contexto["kits_a_enviar"] = _rows(conn,
            """SELECT c.id AS cid, c.telefono, c.nombre,
                      r.metadata->>'conjunto' AS conjunto,
                      r.metadata->'direccion' AS direccion,
                      r.metadata->>'direccion_capturada_at' AS capturada_at,
                      r.updated_at
               FROM petra_contacto_roles r
               JOIN petra_contactos c ON c.id = r.contacto_id
               WHERE r.rol = 'agente_petra'
                 AND r.metadata->>'estado_agente' = 'kit_pendiente'
                 AND (r.metadata->'direccion'->>'ciudad') IS NOT NULL
               ORDER BY r.updated_at ASC""")
        contexto["kits_enviados"] = _rows(conn,
            """SELECT c.id AS cid, c.telefono, c.nombre,
                      r.metadata->>'conjunto' AS conjunto,
                      r.metadata->>'kit_enviado_at' AS enviado_at,
                      r.updated_at
               FROM petra_contacto_roles r
               JOIN petra_contactos c ON c.id = r.contacto_id
               WHERE r.rol = 'agente_petra'
                 AND r.metadata->>'estado_agente' = 'kit_enviado'
               ORDER BY r.updated_at DESC LIMIT 30""")
    # FAQ (knowledge base del LLM) — tipo 'faq' o 'otro' legacy
    with _db._conexion_directa(timeout=10) as conn:
        contexto["faqs"] = _rows(conn,
            """SELECT id, tipo, titulo, texto, descripcion, activo,
                      created_at, updated_at
               FROM petra_contenidos
               WHERE tipo IN ('faq', 'otro')
                 AND texto IS NOT NULL
                 AND LENGTH(TRIM(texto)) > 0
               ORDER BY tipo DESC, created_at DESC""")
    contexto["modo_staging"] = (os.environ.get("MODO_STAGING") or "").strip() == "1"
    return render_template("petra_panel.html", **contexto)


def _agrupar_textos(textos):
    """Agrupa la lista plana de textos por categoría (dict ordenado)."""
    orden_categorias = [
        "inscripcion", "capacitacion", "autorizacion", "activacion",
        "citas", "inventario", "nudges", "fallback", "otro",
    ]
    agrupado = {cat: [] for cat in orden_categorias}
    for t in textos:
        cat = t.get("categoria") or "otro"
        agrupado.setdefault(cat, []).append(t)
    # Quita categorías vacías para no mostrar secciones huecas
    return {k: v for k, v in agrupado.items() if v}


# =============================================================================
# Contenidos (videos, PDFs, scripts, plantillas) — subida desde el panel
# =============================================================================
_TIPOS_CONTENIDO = {
    "bienvenida": "🎬 Video de bienvenida (día 1 cap v2 — al pulsar 'Empezar ahora')",
    "proximos_pasos": "🗺 Video de próximos pasos (día 1 cap v2 — va con el de bienvenida)",
    "video_capacitacion": "📚 Video de capacitación (días 2-7 cap v2, 2 por día)",
    "video_autorizacion": "🎬 Video 'Cómo pedir autorización al administrador' (al terminar capacitación)",
    "video_recordatorio_autorizacion": "🎓 Video a recordar antes de la autorización (ej. el día de capacitación que explica cómo abordar al admin)",
    "video_como_usar_qr": "📲 Video 'Cómo usar el QR' (al activar — después de recibir el kit)",
    "video_citas": "📅 Video 'Cómo manejar las citas' (al pasar a estado=activa, una vez)",
    "video_inventario": "🏠 Video 'Cómo registrar un inmueble' (se envía al arrancar la captura)",
    "demo_autorizacion": "📱 Demo del producto (al terminar capacitación)",
    "pieza_grafica_autorizacion": "🖼 Pieza gráfica para mostrarle al admin (hasta 2, en orden)",
    "documento_pdf": "📄 Documento PDF",
    "kit_autorizacion": "📋 Kit autorización administrador",
    "script_mensaje": "✍️ Script / plantilla de mensaje",
    "plantilla_whatsapp": "📱 Plantilla WhatsApp aprobada",
    "faq": "❓ FAQ (knowledge base del LLM — responde dudas de agentes)",
    "otro": "📦 Otro",
}


_MEDIA_DIR_ENV = os.environ.get("MEDIA_DIR")
_MEDIA_DIR_FALLBACK = "/tmp/petra_media"
_MEDIA_DIR_PREFERIDO = _MEDIA_DIR_ENV or "/var/data/media"
# Referencia global para que el resto del código la lea. Se puede cambiar
# en runtime si el preferido deja de ser writable.
_MEDIA_DIR = _MEDIA_DIR_PREFERIDO

def _media_dir_runtime():
    """Devuelve el dir donde escribir AHORA. Si el preferido falla, cae a /tmp."""
    global _MEDIA_DIR
    try:
        os.makedirs(_MEDIA_DIR_PREFERIDO, exist_ok=True)
        _MEDIA_DIR = _MEDIA_DIR_PREFERIDO
        return _MEDIA_DIR
    except Exception:
        try:
            os.makedirs(_MEDIA_DIR_FALLBACK, exist_ok=True)
            _MEDIA_DIR = _MEDIA_DIR_FALLBACK
            return _MEDIA_DIR
        except Exception:
            return _MEDIA_DIR_FALLBACK  # se intentará, fallará con log claro
_MEDIA_MAX_BYTES = 16 * 1024 * 1024  # 16MB (límite WhatsApp)
_MEDIA_ALLOWED_EXT = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp",  # imágenes
    ".mp4", ".mov", ".avi", ".webm", ".mkv",   # videos
    ".pdf",                                     # documentos
}


def _subir_media_a_github(contenido_bytes, filename, folder=None):
    """Sube un archivo al repo de GitHub configurado y devuelve la URL raw
    pública. Devuelve None si falta configuración o la API falla.

    Requiere env vars:
      MEDIA_BACKEND=github
      GITHUB_MEDIA_REPO=owner/repo
      GITHUB_MEDIA_BRANCH=nombre_rama
      GITHUB_MEDIA_TOKEN=github_pat_...

    Si se pasa `folder`, se usa ese en vez del env default.
    """
    import base64 as _b64
    import requests as _rq
    repo = os.environ.get("GITHUB_MEDIA_REPO", "").strip()
    branch = os.environ.get("GITHUB_MEDIA_BRANCH", "").strip() or "main"
    token = os.environ.get("GITHUB_MEDIA_TOKEN", "").strip()
    if not (repo and token):
        logging.getLogger(__name__).error(
            "[media] backend=github pero falta GITHUB_MEDIA_REPO o _TOKEN")
        return None
    if folder:
        folder = folder.strip("/")
    else:
        folder = os.environ.get("GITHUB_MEDIA_FOLDER", "media-templates").strip("/") or "media-templates"
    path = f"{folder}/{filename}"
    url_api = f"https://api.github.com/repos/{repo}/contents/{path}"
    payload = {
        "message": f"upload media: {filename}",
        "content": _b64.b64encode(contenido_bytes).decode("ascii"),
        "branch": branch,
    }
    try:
        r = _rq.put(
            url_api,
            json=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=30,
        )
    except Exception as e:
        logging.getLogger(__name__).exception("[media] github PUT fallo: %s", e)
        return None
    if r.status_code not in (200, 201):
        logging.getLogger(__name__).error(
            "[media] github PUT status=%s body=%s", r.status_code, r.text[:500])
        return None
    # La URL raw sirve el archivo directamente, sin pasar por la app.
    return f"https://raw.githubusercontent.com/{repo}/{branch}/{path}"


def _guardar_archivo_media(file_storage, public_base_url=""):
    """Guarda un archivo subido y devuelve URL pública (GitHub raw, disco
    local, o None). No propaga excepciones."""
    import os as _os
    import uuid as _uuid
    nombre = (file_storage.filename or "").strip()
    if not nombre:
        return None
    _, ext = _os.path.splitext(nombre.lower())
    if ext not in _MEDIA_ALLOWED_EXT:
        return None
    # Chequear tamaño leyendo el stream (werkzeug ya tiene content_length)
    try:
        file_storage.stream.seek(0, 2)  # SEEK_END
        size = file_storage.stream.tell()
        file_storage.stream.seek(0)
    except Exception:
        size = 0
    if size > _MEDIA_MAX_BYTES:
        return None
    nuevo = f"{_uuid.uuid4().hex}{ext}"

    # Backend GitHub: commitea al repo y devuelve raw URL.
    backend = (os.environ.get("MEDIA_BACKEND") or "").strip().lower()
    if backend == "github":
        try:
            contenido = file_storage.stream.read()
            file_storage.stream.seek(0)
        except Exception as e:
            logging.getLogger(__name__).exception(
                "[media] no se pudo leer stream: %s", e)
            return None
        url_raw = _subir_media_a_github(contenido, nuevo)
        if url_raw:
            return url_raw
        logging.getLogger(__name__).warning(
            "[media] backend=github fallo; cayendo a disco local")

    # Backend disco: guarda en _MEDIA_DIR runtime.
    media_dir = _media_dir_runtime()
    try:
        _os.makedirs(media_dir, exist_ok=True)
    except Exception as e:
        logging.getLogger(__name__).exception(
            "[media] no se pudo crear %s: %s", media_dir, e)
        return None
    destino = _os.path.join(media_dir, nuevo)
    try:
        file_storage.save(destino)
    except Exception as e:
        logging.getLogger(__name__).exception(
            "[media] save fallo destino=%s err=%s", destino, e)
        return None
    # URL pública relativa (el blueprint tiene url_prefix=/panel/petra, y la
    # ruta `servir_media` responde en /media/<name> → ruta real /panel/petra/media/<name>).
    base = (public_base_url or os.environ.get("PUBLIC_BASE_URL") or "").rstrip("/")
    return f"{base}/panel/petra/media/{nuevo}" if base else f"/panel/petra/media/{nuevo}"


@petra_panel_bp.get("/media/<name>")
def servir_media(name):
    """Sirve un archivo subido desde /var/data/media. Público sin token para
    que Meta/WhatsApp pueda hacer fetch de la URL al enviar como preview."""
    import os as _os
    from flask import send_from_directory
    # Sanitize: solo nombre simple sin paths
    if "/" in name or ".." in name:
        abort(404)
    full = _os.path.join(_MEDIA_DIR, name)
    if not _os.path.exists(full):
        abort(404)
    return send_from_directory(_MEDIA_DIR, name)


@petra_panel_bp.post("/contenido/crear")
def contenido_crear():
    _check_token()
    tipo = (request.form.get("tipo") or "").strip()
    titulo = (request.form.get("titulo") or "").strip()
    url = (request.form.get("url") or "").strip() or None
    texto = (request.form.get("texto") or "").strip() or None
    descripcion = (request.form.get("descripcion") or "").strip() or None
    try:
        orden = int(request.form.get("orden") or 0)
    except ValueError:
        orden = 0
    try:
        duracion = int(request.form.get("duracion_seg")) if request.form.get("duracion_seg") else None
    except ValueError:
        duracion = None
    # Si subieron archivo, lo guardamos y usamos su URL como url del contenido
    archivo = request.files.get("archivo")
    if archivo and archivo.filename:
        url_archivo = _guardar_archivo_media(archivo)
        if url_archivo:
            url = url_archivo
    token = request.form.get("token", "")
    if tipo not in _TIPOS_CONTENIDO or not titulo:
        return _contenido_redirect(token)
    if not url and not texto:
        return _contenido_redirect(token)
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            """INSERT INTO petra_contenidos
               (tipo, orden, titulo, url, texto, duracion_seg, descripcion)
               VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (tipo, orden, titulo, url, texto, duracion, descripcion),
        )
    return _contenido_redirect(token, "contenido_creado")


def _contenido_redirect(token, flash=""):
    """Vuelve a /v2/contenidos si venimos de ahí; si no, al v1."""
    ref = (request.headers.get("Referer") or "")
    if "/v2/contenidos" in ref:
        return redirect(url_for("petra_panel.panel_v2_contenidos",
                                token=token, flash=flash))
    return redirect(url_for("petra_panel.panel_home", tab="contenidos",
                            token=token, flash=flash))


@petra_panel_bp.post("/contenido/<int:cid>/toggle")
def contenido_toggle(cid):
    _check_token()
    token = request.form.get("token", "")
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE petra_contenidos SET activo = NOT activo, updated_at=NOW() WHERE id=%s",
            (cid,),
        )
    return _contenido_redirect(token, "contenido_toggled")


@petra_panel_bp.post("/contenido/<int:cid>/eliminar")
def contenido_eliminar(cid):
    _check_token()
    token = request.form.get("token", "")
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute("DELETE FROM petra_contenidos WHERE id=%s", (cid,))
    return _contenido_redirect(token, "contenido_eliminado")


# =============================================================================
# Acciones (form POST)
# =============================================================================


@petra_panel_bp.post("/oportunidad/<int:oid>/estado")
def accion_estado_oportunidad(oid):
    _check_token()
    from app import petra_core
    nuevo = request.form.get("estado", "").strip()
    motivo = request.form.get("motivo") or None
    with _db._conexion_directa(timeout=10) as conn:
        petra_core.cambiar_estado_oportunidad(conn, oid, nuevo, motivo=motivo,
                                              actor="panel")
    return redirect(url_for("petra_panel.panel_home", tab="oportunidades",
                            token=request.form.get("token", "")))


@petra_panel_bp.post("/caso/<int:cid>/accion")
def accion_caso(cid):
    _check_token()
    from app import petra_core
    accion = request.form.get("accion", "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        if accion == "primera_respuesta":
            conn.execute(
                """UPDATE petra_casos_soporte
                   SET primera_respuesta_at=NOW(), estado='en_gestion',
                       responsable_humano=COALESCE(responsable_humano, %s),
                       updated_at=NOW()
                   WHERE id=%s AND primera_respuesta_at IS NULL""",
                (request.form.get("responsable", "panel"), cid),
            )
        elif accion == "resolver":
            row = conn.execute("SELECT estado FROM petra_casos_soporte WHERE id=%s", (cid,)).fetchone()
            if row and petra_core.transicion_permitida(petra_core.CASO_TRANSICIONES, row[0], "resuelto"):
                conn.execute(
                    """UPDATE petra_casos_soporte
                       SET estado='resuelto', resuelto_at=NOW(),
                           resolucion_nota=%s, updated_at=NOW()
                       WHERE id=%s""",
                    (request.form.get("nota"), cid),
                )
        elif accion == "escalar":
            conn.execute(
                "UPDATE petra_casos_soporte SET estado='escalado', updated_at=NOW() WHERE id=%s", (cid,),
            )
    return redirect(url_for("petra_panel.panel_home", tab="casos",
                            token=request.form.get("token", "")))


@petra_panel_bp.post("/visita/<int:vid>/estado")
def accion_estado_visita(vid):
    _check_token()
    nuevo = request.form.get("estado", "").strip()
    valid = {"confirmada", "realizada", "cancelada", "no_show"}
    if nuevo in valid:
        with _db._conexion_directa(timeout=10) as conn:
            conn.execute(
                "UPDATE petra_visitas SET estado=%s, updated_at=NOW() WHERE id=%s",
                (nuevo, vid),
            )
    token = request.form.get("token", "")
    ref = (request.headers.get("Referer") or "")
    if "/v2/visitas" in ref:
        return redirect(url_for("petra_panel.panel_v2_visitas", token=token))
    return redirect(url_for("petra_panel.panel_home", tab="visitas", token=token))


@petra_panel_bp.post("/agente/<int:cid>/avanzar")
def accion_agente_avanzar(cid):
    _check_token()
    from app import petra_core
    nuevo = request.form.get("estado", "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        petra_core.avanzar_estado_agente(conn, cid, nuevo)
    return redirect(url_for("petra_panel.panel_home", tab="agentes",
                            token=request.form.get("token", "")))


@petra_panel_bp.post("/agente/<int:cid>/eliminar")
def accion_agente_eliminar(cid):
    """Elimina el rol agente_petra de un contacto y su progreso de
    capacitación. El contacto en sí NO se borra — solo deja de ser agente.

    Útil cuando una persona ya no quiere ser agente, o para re-arrancar el
    flujo de inscripción desde cero durante testing. Idempotente."""
    _check_token()
    with _db._conexion_directa(timeout=10) as conn:
        tel_row = conn.execute(
            "SELECT telefono FROM petra_contactos WHERE id=%s", (cid,)
        ).fetchone()
        tel = tel_row[0] if tel_row else None
        conn.execute(
            "DELETE FROM petra_contacto_roles "
            "WHERE contacto_id=%s AND rol='agente_petra'",
            (cid,),
        )
        try:
            conn.execute(
                "DELETE FROM petra_capacitacion_progreso WHERE contacto_id=%s",
                (cid,),
            )
        except Exception:
            pass
        # Cerrar el intent activo en el router multi-agent: si el
        # contacto estaba siendo atendido por agente_petra, el próximo
        # mensaje debe volver al router para re-clasificar.
        if tel:
            try:
                conn.execute(
                    "DELETE FROM petra_intent_activo WHERE telefono=%s", (tel,)
                )
            except Exception:
                pass
        # Nota deliberada: NO borramos petra_llm_logs. El historial del
        # chat se preserva — es contexto conversacional válido. El rol del
        # contacto es responsabilidad del campo petra_contacto_roles y el
        # orchestrator lo inyecta en el system prompt al iniciar cada
        # conversación. La fuente de verdad es la DB, no el chat.
    return redirect(url_for("petra_panel.panel_home", tab="agentes",
                            token=request.form.get("token", "")))


@petra_panel_bp.post("/error/<int:eid>/resolver")
def accion_error_resolver(eid):
    _check_token()
    from app import petra_core
    with _db._conexion_directa(timeout=10) as conn:
        petra_core.resolver_error_integracion(conn, eid, nota=request.form.get("nota"))
    return redirect(url_for("petra_panel.panel_home", tab="errores",
                            token=request.form.get("token", "")))


# =============================================================================
# Acciones Fase A-D (POST desde el panel)
# =============================================================================

@petra_panel_bp.post("/autorizacion/<int:aid>/estado")
def accion_autorizacion_estado(aid):
    _check_token()
    from app import petra_core
    estado = (request.form.get("estado") or "").strip()
    nota = request.form.get("nota") or None
    with _db._conexion_directa(timeout=10) as conn:
        petra_core.actualizar_estado_autorizacion(conn, aid, estado, nota=nota)
    return redirect(url_for("petra_panel.panel_home", tab="autorizaciones",
                            token=request.form.get("token", "")))


@petra_panel_bp.post("/anuncio/<int:aid>/qr_cargado")
def accion_anuncio_qr_cargado(aid):
    _check_token()
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            """UPDATE petra_anuncios_detectados
               SET estado='qr_cargado', cargado_at=NOW(), updated_at=NOW()
               WHERE id=%s""",
            (aid,),
        )
    return redirect(url_for("petra_panel.panel_home", tab="anuncios",
                            token=request.form.get("token", "")))


@petra_panel_bp.post("/anuncio/<int:aid>/descartar")
def accion_anuncio_descartar(aid):
    _check_token()
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE petra_anuncios_detectados SET estado='descartado', updated_at=NOW() WHERE id=%s",
            (aid,),
        )
    return redirect(url_for("petra_panel.panel_home", tab="anuncios",
                            token=request.form.get("token", "")))


@petra_panel_bp.post("/mandato/<int:mid>/firmado")
def accion_mandato_firmado(mid):
    _check_token()
    from app import petra_core
    with _db._conexion_directa(timeout=10) as conn:
        petra_core.firmar_mandato(conn, mid, auco_doc_id=request.form.get("auco_doc_id"))
    token = request.form.get("token", "")
    ref = (request.headers.get("Referer") or "")
    if "/v2/mandatos" in ref:
        return redirect(url_for("petra_panel.panel_v2_mandatos", token=token))
    return redirect(url_for("petra_panel.panel_home", tab="mandatos", token=token))


@petra_panel_bp.post("/oferta/<int:oid>/responder")
def accion_oferta_responder(oid):
    _check_token()
    from app import petra_core
    estado = (request.form.get("estado") or "").strip()
    respuesta = request.form.get("respuesta") or None
    with _db._conexion_directa(timeout=10) as conn:
        petra_core.responder_oferta(conn, oid, estado, respuesta=respuesta)
    return redirect(url_for("petra_panel.panel_home", tab="ofertas",
                            token=request.form.get("token", "")))


@petra_panel_bp.post("/pago/<int:pid>/reportar")
def accion_pago_reportar(pid):
    _check_token()
    from app import petra_core
    try:
        monto = int(request.form.get("monto_pagado") or 0)
    except ValueError:
        monto = 0
    with _db._conexion_directa(timeout=10) as conn:
        petra_core.reportar_pago(conn, pid, monto,
                                   comprobante_url=request.form.get("comprobante_url") or None,
                                   nota=request.form.get("nota") or None)
    return redirect(url_for("petra_panel.panel_home", tab="pagos",
                            token=request.form.get("token", "")))


# =============================================================================
# Ficha de agente Petra: vista detallada con chat, datos, progreso, timeline.
# Reconstruida desde cero (NO reusa panel_detalle.html legacy, pero sí la
# tabla `mensajes` para el chat con chulos ✓✓).
# =============================================================================

import datetime as _dt


def _cargar_ficha_agente(conn, cid):
    """Trae todo lo que la ficha necesita en un dict. Ordenado para render."""
    cur = conn.execute(
        "SELECT c.id, c.telefono, c.nombre, c.email, c.opt_out, "
        "       c.username, c.created_at AS contacto_desde, "
        "       r.rol, r.estado, r.metadata, r.estado_desde, "
        "       r.proximo_contacto_at, r.updated_at AS rol_updated_at "
        "FROM petra_contactos c "
        "LEFT JOIN petra_contacto_roles r "
        "  ON r.contacto_id = c.id AND r.rol = 'agente_petra' "
        "WHERE c.id = %s", (cid,))
    row = cur.fetchone()
    if not row:
        return None
    cols = [d[0] for d in cur.description]
    agente = dict(zip(cols, row))
    tel = agente["telefono"]

    mensajes = _rows(conn,
        "SELECT id, direccion, tipo, resumen, fecha, wa_msg_id, "
        "       estado_entrega, estado_entrega_at, estado_entrega_error "
        "FROM mensajes WHERE telefono = %s "
        "ORDER BY fecha ASC LIMIT 500", (tel,))

    # Agrupa por día para el separador en el chat
    ultimo_dia = None
    for m in mensajes:
        f = m.get("fecha")
        dia = f.date() if f else None
        m["nuevo_dia"] = dia != ultimo_dia
        if m["nuevo_dia"] and dia:
            m["etiqueta_dia"] = dia.strftime("%d/%m/%Y")
        m["hora_hm"] = f.strftime("%H:%M") if f else "—"
        ultimo_dia = dia

    ultimo_in = conn.execute(
        "SELECT MAX(fecha) FROM mensajes WHERE telefono = %s AND direccion = 'in'",
        (tel,)).fetchone()
    ultimo_in_at = ultimo_in[0] if ultimo_in else None
    puede_responder = False
    if ultimo_in_at:
        delta = _dt.datetime.now(tz=ultimo_in_at.tzinfo or _dt.timezone.utc) - ultimo_in_at
        puede_responder = delta.total_seconds() < 24 * 3600

    progreso = _rows(conn,
        "SELECT p.contenido_id, p.visto_at, ct.titulo, ct.tipo AS tipo_contenido "
        "FROM petra_capacitacion_progreso p "
        "LEFT JOIN petra_contenidos ct ON ct.id = p.contenido_id "
        "WHERE p.contacto_id = %s ORDER BY p.visto_at ASC", (cid,))
    videos_vistos = len([p for p in progreso if (p.get("tipo_contenido") or "").startswith("capacitacion")])

    timeline = _rows(conn,
        "SELECT accion, actor_tipo, actor_label, metadata, created_at "
        "FROM petra_auditoria_eventos "
        "WHERE entidad_tipo = 'contacto' AND entidad_id = %s "
        "ORDER BY created_at DESC LIMIT 50", (cid,))

    meta = agente.get("metadata") or {}
    bot_pausado = str(meta.get("bot_pausado", "")).lower() == "true"

    # Conjuntos de la agente — por asignación de QR (petra_agente_conjuntos)
    # con todos los campos operativos del conjunto. Contamos inmuebles activos.
    edificios = _rows(conn,
        """SELECT cv.id, cv.codigo, cv.nombre, cv.ciudad, cv.creado_en,
                  cv.barrio, cv.direccion, cv.ubicacion_maps,
                  cv.fecha_activacion,
                  cv.envio_fotos_inventario, cv.envio_videos_conjunto,
                  cv.envio_inventario_inmueble,
                  cv.envio_qr_instalado, cv.envio_zonas_comunes,
                  cv.envio_frente_conjunto,
                  cv.notas AS notas_conjunto,
                  ac.asignado_at AS fecha_envio_qr,
                  COALESCE(SUM(CASE WHEN iv.activo AND iv.operacion='arriendo'
                                    THEN 1 ELSE 0 END), 0) AS arr_activos,
                  COALESCE(SUM(CASE WHEN iv.activo AND iv.operacion='venta'
                                    THEN 1 ELSE 0 END), 0) AS ven_activos,
                  COALESCE(SUM(CASE WHEN iv.activo AND iv.gestionado_por_petra
                                    THEN 1 ELSE 0 END), 0) AS petra_gestiona
             FROM petra_agente_conjuntos ac
             JOIN conjuntos_visitante cv ON cv.id = ac.conjunto_id
             LEFT JOIN inmuebles_visitante iv ON iv.conjunto_id = cv.id
            WHERE ac.contacto_id = %s
            GROUP BY cv.id, ac.asignado_at
            ORDER BY cv.codigo ASC""",
        (cid,))

    # Media por conjunto (fotos, videos, documentos) para mostrar galería.
    if edificios:
        cids = [e["id"] for e in edificios]
        media_rows = _rows(conn,
            """SELECT conjunto_id, id, tipo, url, mime, nota, created_at
                 FROM petra_conjunto_media
                WHERE conjunto_id = ANY(%s)
                ORDER BY created_at DESC""", (cids,))
        media_por_conj = {}
        for m in media_rows:
            media_por_conj.setdefault(m["conjunto_id"], []).append(m)
        for e in edificios:
            e["media"] = media_por_conj.get(e["id"], [])
    else:
        for e in edificios:
            e["media"] = []

    # "¿Qué sigue?" — call-to-action humano del paso actual del flow.
    estado_actual = (meta.get("estado_agente") or "").strip()
    sig = _SIGUIENTE_PASO.get(estado_actual) or {
        "titulo": "— sin estado —",
        "texto": "La agente todavía no está en el flow determinístico.",
        "accion": None,
    }

    return {
        "agente": agente,
        "meta": meta,
        "mensajes": mensajes,
        "ultimo_in_at": ultimo_in_at,
        "puede_responder": puede_responder,
        "progreso": progreso,
        "videos_vistos": videos_vistos,
        "timeline": timeline,
        "bot_pausado": bot_pausado,
        "edificios": edificios,
        "estado_actual": estado_actual,
        "siguiente_paso": sig,
    }


# Mapa estado→descripción humana + call-to-action para el panel admin.
# Usado por la ficha /agente/<cid> para mostrar "¿Qué le falta?" sin que
# el humano tenga que recordar en qué fase cae cada estado.
_SIGUIENTE_PASO = {
    "recolectando": {
        "titulo": "Recolectando datos de inscripción",
        "texto": "Le estamos pidiendo nombre/cédula/ciudad/barrio/conjunto. Si lleva mucho parada acá, revisá si abandonó.",
        "accion": "Reenviar último paso",
    },
    "inscrito": {
        "titulo": "Inscrita — esperando empezar capacitación",
        "texto": "Ya terminó inscripción. Le mostramos los próximos pasos; falta que pulse 'Empezar ahora'.",
        "accion": "Reenviar último paso",
    },
    "bienvenida_enviada": {
        "titulo": "Bienvenida enviada — esperando 'Empezar ahora'",
        "texto": "Vio el journey. Tiene que pulsar 'Empezar ahora' para arrancar los videos del día 1.",
        "accion": "Reenviar último paso",
    },
    "esperando_capacitacion_dia1": {
        "titulo": "Esperando día 1 de capacitación",
        "texto": "El cron de las 11am Bogotá le va a mandar el día 1. Si no quiere esperar, forzá con 'Reenviar último paso'.",
        "accion": "Reenviar último paso",
    },
    "en_capacitacion": {
        "titulo": "En capacitación",
        "texto": "Está viendo los videos. El cron sigue avanzando los días. 'Reenviar' manda otra vez el día actual si quedó parada.",
        "accion": "Reenviar último paso",
    },
    "capacitacion_completa": {
        "titulo": "Capacitación completa — falta activar edificio",
        "texto": "Terminó los 14 videos. Ahora tiene que agregar su edificio para que arranque la autorización.",
        "accion": "Reenviar último paso",
    },
    "autorizacion_pendiente": {
        "titulo": "Autorización pendiente del administrador",
        "texto": "Está hablando con el admin del edificio para pegar el QR. Esperamos foto del QR instalado.",
        "accion": "Reenviar último paso",
    },
    "autorizacion_rechazada": {
        "titulo": "Autorización rechazada por admin",
        "texto": "El admin dijo que no. Decidimos si re-intentamos en otro momento o pausamos la agente.",
        "accion": None,
    },
    "kit_pendiente": {
        "titulo": "Esperando dirección para enviar kit",
        "texto": "Tiene que mandar su dirección completa (torre, apto, barrio, ciudad).",
        "accion": "Reenviar último paso",
    },
    "kit_enviado": {
        "titulo": "Kit en camino — esperando foto del QR instalado",
        "texto": "El kit salió. Cuando reciba, tiene que pegar el QR y mandar foto.",
        "accion": "Reenviar último paso",
    },
    "activa": {
        "titulo": "Activa — operativa 🎉",
        "texto": "Ya está recibiendo citas y gestionando inventario. Panel operativo disponible desde WA.",
        "accion": None,
    },
    "pausada": {
        "titulo": "Pausada",
        "texto": "Pausada manualmente desde panel. Reactivá cuando corresponda.",
        "accion": None,
    },
    "certificado": {
        "titulo": "Certificada",
        "texto": "Capacitación cerrada con certificación formal.",
        "accion": None,
    },
}


@petra_panel_bp.get("/agente/<int:cid>")
def ficha_agente(cid):
    _check_token()
    token = (request.args.get("token") or "").strip()
    flash = request.args.get("flash", "")
    with _db._conexion_directa(timeout=10) as conn:
        ctx = _cargar_ficha_agente(conn, cid)
    if not ctx:
        abort(404)
    ctx["token"] = token
    ctx["flash"] = flash
    return render_template("petra_agente_detalle.html", **ctx)


@petra_panel_bp.post("/agente/<int:cid>/responder")
def accion_agente_responder(cid):
    _check_token()
    texto = (request.form.get("texto") or "").strip()
    token = request.form.get("token", "")
    ref = (request.headers.get("Referer") or "")
    use_v2 = "/v2/agente/" in ref
    dest = "petra_panel.panel_v2_agente_ficha" if use_v2 else "petra_panel.ficha_agente"
    if not texto:
        return redirect(url_for(dest, cid=cid, token=token, flash="vacio"))
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT telefono FROM petra_contactos WHERE id = %s", (cid,)
        ).fetchone()
    if not row:
        abort(404)
    tel = row[0]
    from app import petra_wa
    r = petra_wa.send_text(tel, texto)
    flash = "enviado" if r.get("ok") else f"error:{str(r)[:80]}"
    return redirect(url_for(dest, cid=cid, token=token, flash=flash))


def _set_bot_pausado(cid, pausado):
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE petra_contacto_roles "
            "SET metadata = jsonb_set(COALESCE(metadata, '{}'::jsonb), "
            "                         '{bot_pausado}', to_jsonb(%s::boolean)) "
            "WHERE contacto_id = %s AND rol = 'agente_petra'",
            (pausado, cid))


@petra_panel_bp.post("/agente/<int:cid>/pausar_bot")
def accion_agente_pausar_bot(cid):
    _check_token()
    _set_bot_pausado(cid, True)
    return redirect(url_for("petra_panel.ficha_agente", cid=cid,
                            token=request.form.get("token", ""),
                            flash="bot_pausado"))


@petra_panel_bp.post("/agente/<int:cid>/reactivar_bot")
def accion_agente_reactivar_bot(cid):
    _check_token()
    _set_bot_pausado(cid, False)
    return redirect(url_for("petra_panel.ficha_agente", cid=cid,
                            token=request.form.get("token", ""),
                            flash="bot_reactivado"))


@petra_panel_bp.post("/agente/<int:cid>/reenviar_ultimo_paso")
def accion_agente_reenviar_ultimo_paso(cid):
    """Dispara _enviar_recordatorio_retorno del router: manda a la agente
    el call-to-action del paso del flow en el que está, para destrabarla
    si quedó parada sin saber qué hacer."""
    _check_token()
    token = request.form.get("token", "")
    volver = (request.form.get("volver") or "detalle").strip()
    try:
        with _db._conexion_directa(timeout=5) as conn:
            row = conn.execute(
                "SELECT telefono FROM petra_contactos WHERE id = %s", (cid,)
            ).fetchone()
    except Exception:
        row = None
    if row and row[0]:
        try:
            from app.petra_agents.router import _enviar_recordatorio_retorno
            _enviar_recordatorio_retorno(row[0])
        except Exception as exc:  # noqa: BLE001
            import logging as _lg
            _lg.getLogger("petra").exception(
                "[panel] reenviar_ultimo_paso cid=%s fallo", cid)
    if volver == "home":
        return redirect(url_for("petra_panel.panel_home",
                                tab="agentes", token=token,
                                flash="recordatorio_enviado"))
    return redirect(url_for("petra_panel.ficha_agente", cid=cid,
                            token=token, flash="recordatorio_enviado"))


# =============================================================================
# Corregir dato de agente: resetea el campo + estado=recolectando + mensaje
# proactivo. El flow determinístico vuelve a capturar la respuesta y avanza.
# =============================================================================

_CAMPOS_CORREGIBLES = {"nombre", "cedula", "ciudad", "barrio", "conjunto"}

_MSG_PEDIR_CAMPO = {
    "nombre":   "Hola! 👋 ¿Me podrías decir tu nombre completo?",
    "cedula":   "Hola {nombre}! Me faltó tu cédula. ¿Me la mandás? (solo números)",
    "ciudad":   "Hola {nombre}! ¿En qué ciudad vivís?",
    "barrio":   "Hola {nombre}! ¿En qué barrio vivís?",
    "conjunto": "Hola {nombre}! ¿Cómo se llama el conjunto o edificio donde vivís?",
}


@petra_panel_bp.post("/agente/<int:cid>/pedir_corregir/<campo>")
def accion_agente_pedir_corregir(cid, campo):
    """Resetea un campo específico de la agente, cierra la sesión activa
    para que el flow arranque limpio, y manda un mensaje proactivo
    pidiendo ese dato. Cuando la agente responda, el handler determinístico
    vuelve a capturar el valor y avanza al resumen de confirmación."""
    _check_token()
    token = request.form.get("token", "")
    if campo not in _CAMPOS_CORREGIBLES:
        return redirect(url_for("petra_panel.ficha_agente", cid=cid,
                                token=token, flash=f"error:campo invalido"))

    import json as _json
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT c.telefono, r.metadata "
            "FROM petra_contactos c "
            "JOIN petra_contacto_roles r ON r.contacto_id = c.id "
            "WHERE c.id = %s AND r.rol = 'agente_petra'",
            (cid,)
        ).fetchone()
        if not row:
            abort(404)
        tel, meta = row[0], (row[1] or {})
        nombre_actual = str(meta.get("nombre") or "").split(" ")[0] or ""
        # Reset del campo + volver a estado recolectando
        meta.pop(campo, None)
        meta["estado_agente"] = "recolectando"
        conn.execute(
            "UPDATE petra_contacto_roles SET metadata = %s::jsonb "
            "WHERE contacto_id = %s AND rol = 'agente_petra'",
            (_json.dumps(meta), cid),
        )
        # Cerrar sesión activa para que la próxima respuesta arranque limpia
        conn.execute(
            "UPDATE petra_sesion_chat SET cerrada_at = NOW(), "
            "razon_cierre = 'correccion_manual_panel' "
            "WHERE telefono = %s AND cerrada_at IS NULL",
            (tel,),
        )

    # Mensaje proactivo
    plantilla = _MSG_PEDIR_CAMPO[campo]
    mensaje = plantilla.format(nombre=nombre_actual) if "{nombre}" in plantilla else plantilla
    # Si no tenemos nombre y la plantilla lo pide, limpiar los dobles espacios
    mensaje = mensaje.replace("Hola ! ", "Hola! ").replace("Hola !", "Hola!")
    from app import petra_wa
    r = petra_wa.send_text(tel, mensaje)
    flash = f"correccion_{campo}_ok" if r.get("ok") else f"error:{str(r)[:80]}"
    return redirect(url_for("petra_panel.ficha_agente", cid=cid,
                            token=token, flash=flash))


# =============================================================================
# Admin: ejecutar manualmente el cron de capacitación.
# Útil para pruebas o cuando se cargan videos nuevos y no se quiere esperar
# hasta las 8am del día siguiente. Respeta PETRA_CRON_CAPACITACION_OFF y
# PETRA_PILOTO_WHITELIST, igual que el cron automático.
# =============================================================================


@petra_panel_bp.post("/admin/run_capacitacion")
def accion_admin_run_capacitacion():
    _check_token()
    token = request.form.get("token", "")
    ignore_date = (request.form.get("ignore_date") or "").strip().lower() in ("1", "true", "on", "yes")
    try:
        from app.scheduler import _petra_enviar_capacitacion_diaria
        _petra_enviar_capacitacion_diaria(ignorar_dedup_fecha=ignore_date)
        flash = "cap_cron_ok"
    except Exception as exc:
        flash = f"error:{str(exc)[:80]}"
    return _contenido_redirect(token, flash)


@petra_panel_bp.post("/admin/revertir_cap_hoy")
def accion_admin_revertir_cap_hoy():
    """Resetea cap_dia_enviado y cap_ultimo_envio_fecha de todos los agentes
    cuyo cap_ultimo_envio_fecha es HOY (zona Bogotá) EXCEPTO los que están
    en PETRA_PILOTO_WHITELIST (ellos sí recibieron). Útil para deshacer el
    efecto de un disparo del cron hecho mientras la whitelist estaba
    activa (los demás agentes quedaron con cap_dia_enviado incrementado
    pero sin haber recibido nada)."""
    _check_token()
    token = request.form.get("token", "")
    import datetime as _dt, json as _json
    try:
        from zoneinfo import ZoneInfo
        hoy = _dt.datetime.now(ZoneInfo("America/Bogota")).date().isoformat()
    except Exception:
        hoy = _dt.datetime.utcnow().date().isoformat()
    wl = (os.environ.get("PETRA_PILOTO_WHITELIST") or "").strip()
    whitelist = {s.strip() for s in wl.split(",") if s.strip()}
    revertidos = []
    try:
        with _db._conexion_directa(timeout=15) as conn:
            cur = conn.execute(
                "SELECT c.id, c.telefono, r.metadata "
                "FROM petra_contactos c "
                "JOIN petra_contacto_roles r ON r.contacto_id=c.id "
                "WHERE r.rol='agente_petra' "
                "AND r.metadata->>'cap_ultimo_envio_fecha' = %s", (hoy,)
            )
            filas = cur.fetchall()
            for cid, tel, meta in filas:
                if tel in whitelist:
                    continue  # a esta sí le llegó realmente
                m = meta or {}
                m.pop("cap_dia_enviado", None)
                m.pop("cap_ultimo_envio_fecha", None)
                # Si el envío la había promovido de esperando_capacitacion_dia1,
                # también revertimos el estado.
                if m.get("estado_agente") == "en_capacitacion" and not m.get("videos_vistos"):
                    m["estado_agente"] = "esperando_capacitacion_dia1"
                conn.execute(
                    "UPDATE petra_contacto_roles SET metadata = %s::jsonb "
                    "WHERE contacto_id=%s AND rol='agente_petra'",
                    (_json.dumps(m), cid),
                )
                revertidos.append(tel)
        flash = f"revertidos_{len(revertidos)}"
    except Exception as exc:
        flash = f"error:{str(exc)[:80]}"
    return _contenido_redirect(token, flash)


@petra_panel_bp.post("/agente/<int:cid>/revertir_cap")
def accion_agente_revertir_cap(cid):
    """Resetea el progreso de capacitación de UNA agente: cap_dia_enviado,
    cap_ultimo_envio_fecha, videos_vistos. Si estaba en 'en_capacitacion'
    vuelve a 'esperando_capacitacion_dia1'. Útil cuando un envío falló
    (ventana 24h de Meta) pero el metadata quedó avanzado, o para
    reiniciar la capacitación."""
    _check_token()
    token = request.form.get("token", "")
    import json as _json
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT r.metadata FROM petra_contacto_roles r "
            "WHERE r.contacto_id=%s AND r.rol='agente_petra'", (cid,)
        ).fetchone()
        if not row:
            abort(404)
        m = row[0] or {}
        m.pop("cap_dia_enviado", None)
        m.pop("cap_ultimo_envio_fecha", None)
        m.pop("videos_vistos", None)
        if m.get("estado_agente") == "en_capacitacion":
            m["estado_agente"] = "esperando_capacitacion_dia1"
        conn.execute(
            "UPDATE petra_contacto_roles SET metadata=%s::jsonb "
            "WHERE contacto_id=%s AND rol='agente_petra'",
            (_json.dumps(m), cid),
        )
    return redirect(url_for("petra_panel.ficha_agente", cid=cid,
                            token=token, flash="cap_reseteada"))


# =============================================================================
# FASE A — Textos editables desde panel
# =============================================================================

@petra_panel_bp.post("/textos/upsert")
def textos_upsert():
    """Crea o actualiza un texto editable del bot."""
    _check_token()
    token = request.form.get("token", "")
    clave = (request.form.get("clave") or "").strip()
    contenido = request.form.get("contenido") or ""
    descripcion = request.form.get("descripcion") or None
    categoria = (request.form.get("categoria") or "otro").strip()
    variables_raw = (request.form.get("variables") or "").strip()
    variables = [v.strip() for v in variables_raw.split(",") if v.strip()]
    if not clave or not contenido:
        abort(400, "clave y contenido son obligatorios")
    from app.petra_agents import textos as _textos_mod
    ok = _textos_mod.upsert_texto(
        clave=clave, contenido=contenido, descripcion=descripcion,
        variables=variables, categoria=categoria, updated_by="panel",
    )
    return redirect(url_for(
        "petra_panel.panel_home", tab="textos", token=token,
        flash=("texto_guardado" if ok else "texto_error"),
    ))


@petra_panel_bp.post("/textos/eliminar")
def textos_eliminar():
    """Borra una clave. El flow volverá a usar su fallback hardcodeado."""
    _check_token()
    token = request.form.get("token", "")
    clave = (request.form.get("clave") or "").strip()
    if not clave:
        abort(400)
    from app.petra_agents import textos as _textos_mod
    _textos_mod.eliminar_texto(clave)
    return redirect(url_for(
        "petra_panel.panel_home", tab="textos", token=token,
        flash="texto_eliminado",
    ))


@petra_panel_bp.post("/textos/toggle_activo")
def textos_toggle_activo():
    """Oculta (activo=false) o re-activa un mensaje. Más suave que eliminar
    porque la config queda guardada."""
    _check_token()
    token = request.form.get("token", "")
    clave = (request.form.get("clave") or "").strip()
    activo = request.form.get("activo", "0") in ("1", "true", "on")
    preset = (request.form.get("preset") or "").strip()
    if not clave:
        abort(400)
    from app.petra_agents import textos as _textos_mod
    _textos_mod.set_activo(clave, activo)
    return redirect(url_for(
        "petra_panel.panel_home", tab="simulador", token=token,
        preset=preset,
        flash=("texto_activado" if activo else "texto_ocultado"),
    ))


@petra_panel_bp.post("/mensajes_extra/crear")
def mensajes_extra_crear():
    """Agrega un mensaje extra que el bot envía DESPUÉS del mensaje padre."""
    _check_token()
    token = request.form.get("token", "")
    parent_clave = (request.form.get("parent_clave") or "").strip()
    contenido = (request.form.get("contenido") or "").strip()
    preset = (request.form.get("preset") or "").strip()
    from app.petra_agents import mensajes_extra as _mex
    try:
        _mex.crear(parent_clave, contenido)
    except ValueError as e:
        abort(400, str(e))
    return redirect(url_for(
        "petra_panel.panel_home", tab="simulador", token=token,
        preset=preset, flash="extra_agregado",
    ))


@petra_panel_bp.post("/mensajes_extra/<int:mid>/eliminar")
def mensajes_extra_eliminar(mid):
    _check_token()
    token = request.form.get("token", "")
    preset = (request.form.get("preset") or "").strip()
    from app.petra_agents import mensajes_extra as _mex
    _mex.eliminar(mid)
    return redirect(url_for(
        "petra_panel.panel_home", tab="simulador", token=token,
        preset=preset, flash="extra_eliminado",
    ))


@petra_panel_bp.post("/textos/seed")
def textos_seed():
    """Carga los textos baseline (idempotente: no sobrescribe lo editado)."""
    _check_token()
    token = request.form.get("token", "")
    forzar = request.form.get("forzar") == "1"
    from app.petra_agents import textos as _textos_mod
    ins, upd, omi = _textos_mod.seed_textos(forzar_sobrescribir=forzar)
    return redirect(url_for(
        "petra_panel.panel_home", tab="textos", token=token,
        flash=f"seed_{ins}_{upd}_{omi}",
    ))


# =============================================================================
# FASE A — FAQ dedicada (knowledge base del LLM)
# =============================================================================

def _faq_redirect(token, flash):
    """Vuelve a /v2/faq si venimos de ahí; si no, al home v1 tab=faq."""
    ref = (request.headers.get("Referer") or "")
    if "/v2/faq" in ref:
        return redirect(url_for("petra_panel.panel_v2_faq", token=token))
    return redirect(url_for(
        "petra_panel.panel_home", tab="faq", token=token, flash=flash,
    ))


@petra_panel_bp.post("/faq/crear")
def faq_crear():
    """Crea una nueva entrada FAQ. Internamente es petra_contenidos tipo='faq'."""
    _check_token()
    token = request.form.get("token", "")
    titulo = (request.form.get("titulo") or "").strip()
    texto = (request.form.get("texto") or "").strip()
    descripcion = (request.form.get("descripcion") or "").strip() or None
    if not titulo or not texto:
        abort(400, "titulo y texto son obligatorios")
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "INSERT INTO petra_contenidos "
            "(tipo, titulo, texto, descripcion, activo) "
            "VALUES ('faq', %s, %s, %s, TRUE)",
            (titulo, texto, descripcion),
        )
    return _faq_redirect(token, "faq_creada")


@petra_panel_bp.post("/faq/<int:fid>/editar")
def faq_editar(fid):
    """Edita una FAQ existente."""
    _check_token()
    token = request.form.get("token", "")
    titulo = (request.form.get("titulo") or "").strip()
    texto = (request.form.get("texto") or "").strip()
    descripcion = (request.form.get("descripcion") or "").strip() or None
    if not titulo or not texto:
        abort(400)
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE petra_contenidos "
            "SET titulo=%s, texto=%s, descripcion=%s, updated_at=NOW() "
            "WHERE id=%s AND tipo IN ('faq','otro')",
            (titulo, texto, descripcion, fid),
        )
    return _faq_redirect(token, "faq_actualizada")


@petra_panel_bp.post("/faq/<int:fid>/toggle")
def faq_toggle(fid):
    """Activa/desactiva una FAQ sin borrarla."""
    _check_token()
    token = request.form.get("token", "")
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE petra_contenidos SET activo = NOT activo, updated_at=NOW() "
            "WHERE id=%s AND tipo IN ('faq','otro')", (fid,),
        )
    return _faq_redirect(token, "faq_toggled")


@petra_panel_bp.post("/faq/<int:fid>/eliminar")
def faq_eliminar(fid):
    """Borra una FAQ definitivamente."""
    _check_token()
    token = request.form.get("token", "")
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "DELETE FROM petra_contenidos "
            "WHERE id=%s AND tipo IN ('faq','otro')", (fid,),
        )
    return _faq_redirect(token, "faq_eliminada")


# =============================================================================
# FASE C — Activación: envío manual del kit
# =============================================================================

@petra_panel_bp.post("/kit/<int:cid>/marcar_enviado")
def kit_marcar_enviado(cid):
    """Humano confirma que el kit físico fue despachado. Dispara envío
    del QR + video 'cómo usar' + botón 'Ya instalé el QR' por WhatsApp."""
    import datetime as _dt
    import json as _json
    _check_token()
    token = request.form.get("token", "")
    with _db._conexion_directa(timeout=15) as conn:
        row = conn.execute(
            "SELECT c.telefono, r.metadata "
            "FROM petra_contactos c "
            "JOIN petra_contacto_roles r "
            "  ON r.contacto_id=c.id AND r.rol='agente_petra' "
            "WHERE c.id=%s", (cid,),
        ).fetchone()
        if not row:
            abort(404)
        telefono, meta = row[0], (row[1] or {})
        if meta.get("estado_agente") != "kit_pendiente":
            return redirect(url_for(
                "petra_panel.panel_home", tab="kits", token=token,
                flash="kit_estado_invalido",
            ))
        meta["estado_agente"] = "kit_enviado"
        meta["kit_enviado_at"] = _dt.datetime.utcnow().isoformat()
        conn.execute(
            "UPDATE petra_contacto_roles SET metadata=%s::jsonb, "
            "updated_at=NOW() WHERE contacto_id=%s AND rol='agente_petra'",
            (_json.dumps(meta), cid),
        )
        # QR del edificio (si está asignado). URL público (QR → WhatsApp agente)
        qr_url = None
        try:
            qr_row = conn.execute(
                "SELECT e.qr_slug FROM petra_edificios e "
                "JOIN petra_contacto_roles r "
                "  ON r.edificio_id = e.id AND r.contacto_id = %s "
                "  AND r.rol = 'agente_petra' "
                "WHERE e.qr_slug IS NOT NULL LIMIT 1",
                (cid,),
            ).fetchone()
            if qr_row and qr_row[0]:
                _base = os.environ.get("PUBLIC_BASE_URL", "https://panel.soypetra.com").rstrip("/")
                qr_url = f"{_base}/qr/{qr_row[0]}"
        except Exception:
            pass
        # Video "cómo usar QR" si está cargado
        vid_row = conn.execute(
            "SELECT titulo, url FROM petra_contenidos "
            "WHERE tipo='video_como_usar_qr' AND activo=TRUE "
            "ORDER BY orden LIMIT 1"
        ).fetchone()

    # Envío fuera de la transacción
    from app import petra_wa as _pwa
    from app.petra_agents.textos import t as _t
    import time as _tm
    from app.petra_agents.flow_onboarding_agente import _sm as _sm_flow
    _sm_flow(telefono,
        "activacion.msg_kit_enviado",
        fallback=(
            "📦 *¡Tu kit ya está en camino!*\n\n"
            "Dentro vas a encontrar tu QR + un regalito 💜. "
            "Cuando lo recibas, instalá el QR en la cartelera del conjunto "
            "o donde lo autorizó el administrador.\n\n"
            "Te paso un video rápido con el paso a paso 👇"
        ),
    )
    _tm.sleep(1)
    if vid_row:
        _pwa.send_text(telefono, f"📲 *{vid_row[0]}*\n\n{vid_row[1]}")
        _tm.sleep(2)
    if qr_url:
        _pwa.send_text(telefono, f"🔗 Tu QR único: {qr_url}")
        _tm.sleep(1)
    _pwa.send_buttons(telefono, _t(
        "activacion.msg_qr_boton",
        fallback="Cuando lo tengas instalado, pulsá el botón 👇",
    ), [{"id": "ONBAG_QR_INSTALADO", "title": "✅ Ya instalé el QR"}])

    return redirect(url_for(
        "petra_panel.panel_home", tab="kits", token=token,
        flash="kit_marcado_enviado",
    ))


# =============================================================================
# FASE D — Citas (reutiliza petra_visitas)
# =============================================================================

@petra_panel_bp.post("/cita/crear")
def cita_crear():
    """Crea una cita (petra_visitas tipo='comercial') y notifica a la
    agente por WhatsApp con botones. Hoy se usa manualmente desde el
    panel; mañana el flujo del interesado puede llamar al mismo endpoint
    internamente para enganchar sin re-trabajo."""
    import datetime as _dt
    _check_token()
    token = request.form.get("token", "")
    agente_cid = int(request.form.get("agente_cid") or 0)
    interesado_nombre = (request.form.get("interesado_nombre") or "").strip()
    interesado_tel = (request.form.get("interesado_tel") or "").strip() or None
    inmueble_desc = (request.form.get("inmueble_desc") or "").strip()
    fecha_hora = (request.form.get("fecha_hora") or "").strip()
    nota = (request.form.get("nota") or "").strip() or None
    if not agente_cid or not interesado_nombre or not fecha_hora:
        abort(400, "agente, interesado y fecha son obligatorios")
    try:
        programada_at = _dt.datetime.fromisoformat(fecha_hora)
    except Exception:
        abort(400, "fecha inválida (formato esperado: YYYY-MM-DDTHH:MM)")
    with _db._conexion_directa(timeout=15) as conn:
        # Agente debe estar en estado activa
        row = conn.execute(
            "SELECT c.telefono, c.nombre, r.metadata->>'estado_agente' "
            "FROM petra_contactos c "
            "JOIN petra_contacto_roles r "
            "  ON r.contacto_id=c.id AND r.rol='agente_petra' "
            "WHERE c.id=%s", (agente_cid,),
        ).fetchone()
        if not row:
            abort(404, "agente no encontrada")
        agente_tel, agente_nombre, estado = row
        if estado not in ("activa",):
            return redirect(url_for(
                "petra_panel.panel_home", tab="visitas", token=token,
                flash="cita_agente_no_activa",
            ))
        # Interesado: crea contacto si trae tel, si no deja NULL
        interesado_id = None
        if interesado_tel:
            r2 = conn.execute(
                "INSERT INTO petra_contactos (telefono, nombre) "
                "VALUES (%s, %s) "
                "ON CONFLICT (telefono) DO UPDATE SET "
                "  nombre = COALESCE(petra_contactos.nombre, EXCLUDED.nombre) "
                "RETURNING id",
                (interesado_tel, interesado_nombre),
            ).fetchone()
            interesado_id = r2[0] if r2 else None
        # Insert visita
        vid_row = conn.execute(
            "INSERT INTO petra_visitas "
            "(agente_id, interesado_id, tipo, programada_at, estado, observaciones) "
            "VALUES (%s, %s, 'comercial', %s, 'programada', %s) "
            "RETURNING id",
            (agente_cid, interesado_id, programada_at,
             (f"Inmueble: {inmueble_desc}\n" if inmueble_desc else "") + (nota or "")),
        ).fetchone()
        visita_id = vid_row[0]

    # Notificar a la agente con botones (fuera de la transacción)
    from app import petra_wa as _pwa
    from app.petra_agents.textos import t as _t
    _pwa.send_buttons(
        agente_tel,
        _t(
            "citas.msg_nueva_cita",
            fallback=(
                "📅 *¡Nueva cita!*\n\n"
                "👤 *Interesado:* {interesado}\n"
                "🏠 *Inmueble:* {inmueble}\n"
                "🕒 *Propuesta:* {cuando}\n"
                "\n¿Podés atenderla?"
            ),
            interesado=interesado_nombre,
            inmueble=inmueble_desc or "a confirmar",
            cuando=_fmt_fecha_es(programada_at),
        ),
        [
            {"id": f"ONBAG_CITA_PUEDO_{visita_id}", "title": "✅ Puedo"},
            {"id": f"ONBAG_CITA_PROPONER_{visita_id}", "title": "📅 Proponer otro día"},
            {"id": f"ONBAG_CITA_NO_PUEDO_{visita_id}", "title": "❌ No puedo"},
        ],
    )
    return redirect(url_for(
        "petra_panel.panel_home", tab="visitas", token=token,
        flash=f"cita_creada_{visita_id}",
    ))


def _fmt_fecha_es(dt):
    """Formato humano colombiano para fechas."""
    if not dt:
        return "fecha por confirmar"
    dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio",
             "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
    return (f"{dias[dt.weekday()]} {dt.day} de {meses[dt.month-1]} "
            f"a las {dt.hour:02d}:{dt.minute:02d}")


# =============================================================================
# FASE E — Inmuebles (validación / edición desde panel)
# =============================================================================

@petra_panel_bp.post("/inmueble/<int:iid>/estado")
def inmueble_cambiar_estado(iid):
    """Cambia el estado de un inmueble (borrador → activo → cerrado)."""
    _check_token()
    token = request.form.get("token", "")
    nuevo_estado = (request.form.get("estado") or "").strip()
    if nuevo_estado not in ("borrador", "activo", "pausado", "cerrado"):
        abort(400, "estado inválido")
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE petra_inmuebles SET estado=%s, updated_at=NOW(), "
            "publicado_at = CASE WHEN %s='activo' AND publicado_at IS NULL "
            "                    THEN NOW() ELSE publicado_at END "
            "WHERE id=%s",
            (nuevo_estado, nuevo_estado, iid),
        )
    return redirect(url_for(
        "petra_panel.panel_home", tab="inmuebles", token=token,
        flash=f"inmueble_estado_{nuevo_estado}",
    ))


@petra_panel_bp.post("/inmueble/<int:iid>/foto_url")
def inmueble_agregar_foto_url(iid):
    """Agrega una foto al inmueble vía URL externa (link). Para subir
    archivo local, usar POST /inmueble/<id>/foto_upload (abajo)."""
    import json as _json
    _check_token()
    token = request.form.get("token", "")
    url_foto = (request.form.get("url_foto") or "").strip()
    if not url_foto or not url_foto.startswith(("http://", "https://")):
        abort(400, "URL inválida")
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT fotos FROM petra_inmuebles WHERE id=%s", (iid,),
        ).fetchone()
        if not row:
            abort(404)
        fotos = list(row[0] or [])
        fotos.append({"url": url_foto, "fuente": "panel_url"})
        conn.execute(
            "UPDATE petra_inmuebles SET fotos=%s::jsonb, updated_at=NOW() "
            "WHERE id=%s", (_json.dumps(fotos), iid),
        )
    return redirect(url_for(
        "petra_panel.panel_home", tab="inmuebles", token=token,
        flash="inmueble_foto_agregada",
    ))


@petra_panel_bp.post("/inmueble/<int:iid>/foto_upload")
def inmueble_subir_foto(iid):
    """Sube un archivo de imagen local al inmueble (reutiliza media dir)."""
    import json as _json
    _check_token()
    token = request.form.get("token", "")
    file = request.files.get("archivo")
    if not file or not file.filename:
        abort(400, "sin archivo")
    url_servida = _guardar_archivo_media(file)
    if not url_servida:
        abort(400, "archivo inválido")
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT fotos FROM petra_inmuebles WHERE id=%s", (iid,),
        ).fetchone()
        if not row:
            abort(404)
        fotos = list(row[0] or [])
        fotos.append({"url": url_servida, "fuente": "panel_upload"})
        conn.execute(
            "UPDATE petra_inmuebles SET fotos=%s::jsonb, updated_at=NOW() "
            "WHERE id=%s", (_json.dumps(fotos), iid),
        )
    return redirect(url_for(
        "petra_panel.panel_home", tab="inmuebles", token=token,
        flash="inmueble_foto_subida",
    ))


@petra_panel_bp.post("/inmueble/<int:iid>/nota")
def inmueble_nota(iid):
    """Edita el campo de notas del inmueble."""
    _check_token()
    token = request.form.get("token", "")
    notas = (request.form.get("notas") or "").strip() or None
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE petra_inmuebles SET notas=%s, updated_at=NOW() WHERE id=%s",
            (notas, iid),
        )
    return redirect(url_for(
        "petra_panel.panel_home", tab="inmuebles", token=token,
        flash="inmueble_nota",
    ))


# =============================================================================
# FASE F — Nudges (reglas de remarketing)
# =============================================================================

@petra_panel_bp.post("/nudges/upsert")
def nudges_upsert():
    """Crea o actualiza una regla de nudge."""
    _check_token()
    token = request.form.get("token", "")
    clave = (request.form.get("clave") or "").strip()
    estado_origen = (request.form.get("estado_origen") or "").strip()
    texto_clave = (request.form.get("texto_clave") or "").strip()
    horas = int(request.form.get("horas") or "12")
    descripcion = (request.form.get("descripcion") or "").strip() or None
    activo = request.form.get("activo") == "on" or not request.form.get("clave_existente")
    if not clave or not estado_origen or not texto_clave or horas < 1:
        abort(400)
    from app.petra_agents import nudges as _n
    _n.upsert_regla(clave, estado_origen, horas, texto_clave,
                    descripcion=descripcion, activo=activo)
    return redirect(url_for(
        "petra_panel.panel_home", tab="nudges", token=token,
        flash="nudge_guardado",
    ))


@petra_panel_bp.post("/nudges/<clave>/toggle")
def nudges_toggle(clave):
    _check_token()
    token = request.form.get("token", "")
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE petra_nudges SET activo = NOT activo, updated_at=NOW() "
            "WHERE clave=%s", (clave,),
        )
    ref = (request.headers.get("Referer") or "")
    if "/v2/automatizaciones" in ref:
        return redirect(url_for("petra_panel.panel_v2_automatizaciones",
                                token=token, flash="nudge_toggled"))
    return redirect(url_for(
        "petra_panel.panel_home", tab="nudges", token=token,
        flash="nudge_toggled",
    ))


@petra_panel_bp.post("/nudges/<clave>/eliminar")
def nudges_eliminar(clave):
    _check_token()
    token = request.form.get("token", "")
    from app.petra_agents import nudges as _n
    _n.eliminar_regla(clave)
    return redirect(url_for(
        "petra_panel.panel_home", tab="nudges", token=token,
        flash="nudge_eliminado",
    ))


@petra_panel_bp.post("/nudges/seed")
def nudges_seed():
    """Carga las reglas base. Idempotente."""
    _check_token()
    token = request.form.get("token", "")
    forzar = request.form.get("forzar") == "1"
    from app.petra_agents import nudges as _n
    ins, upd, omi = _n.seed_reglas(forzar=forzar)
    return redirect(url_for(
        "petra_panel.panel_home", tab="nudges", token=token,
        flash=f"nudges_seed_{ins}_{upd}_{omi}",
    ))


@petra_panel_bp.post("/nudges/evaluar_ahora")
def nudges_evaluar_ahora():
    """Dispara la evaluación de nudges manualmente (bypass del cron)."""
    _check_token()
    token = request.form.get("token", "")
    from app.petra_agents import nudges as _n
    try:
        reglas, enviados = _n.evaluar_y_enviar()
        flash = f"nudges_evaluado_{reglas}_{enviados}"
    except Exception:
        flash = "nudges_evaluacion_error"
    return redirect(url_for(
        "petra_panel.panel_home", tab="nudges", token=token, flash=flash,
    ))


# =============================================================================
# Simulador — probar flujo sin WhatsApp real
# =============================================================================

@petra_panel_bp.post("/simulador/reset")
def simulador_reset():
    """Resetea el contacto SIM al preset elegido."""
    _check_token()
    token = request.form.get("token", "")
    preset = (request.form.get("preset") or "nuevo").strip()
    from app.petra_agents import simulador as _sim
    _sim.reset(preset)
    return redirect(url_for(
        "petra_panel.panel_home", tab="simulador", token=token,
        preset=preset, flash="sim_reset",
    ))


@petra_panel_bp.post("/simulador/send")
def simulador_send():
    """Envía input al simulador (texto o botón). Reutiliza el router real."""
    _check_token()
    token = request.form.get("token", "")
    texto = request.form.get("texto") or ""
    button_id = request.form.get("button_id") or None
    preset = request.form.get("preset") or ""
    from app.petra_agents import simulador as _sim
    _sim.tick(texto=texto, button_id=button_id)
    return redirect(url_for(
        "petra_panel.panel_home", tab="simulador", token=token, preset=preset,
    ))


# =============================================================================
# Media adjunto por estación (Nivel 2 — editable visualmente)
# =============================================================================

@petra_panel_bp.post("/media_estacion/crear")
def media_estacion_crear():
    """Crea una entrada de media para un estado del flow. Puede ser upload
    o URL externa."""
    _check_token()
    token = request.form.get("token", "")
    estado_key = (request.form.get("estado_key") or "").strip()
    clave_texto = (request.form.get("clave_texto") or "").strip() or None
    titulo = (request.form.get("titulo") or "").strip() or None
    url_externa = (request.form.get("url_externa") or "").strip() or None
    archivo = request.files.get("archivo")
    if not estado_key:
        abort(400, "estado_key requerido")
    # Fuente: upload o URL
    url_final = None
    if archivo and archivo.filename:
        url_final = _guardar_archivo_media(archivo)
        if not url_final:
            abort(400, "archivo inválido")
    elif url_externa and url_externa.startswith(("http://", "https://")):
        url_final = url_externa
    else:
        abort(400, "sube un archivo o pega una URL")
    with _db._conexion_directa(timeout=10) as conn:
        # orden incremental: por clave_texto si está, sino por estación
        if clave_texto:
            row = conn.execute(
                "SELECT COALESCE(MAX(orden), 0) + 1 FROM petra_media_estacion "
                "WHERE clave_texto=%s", (clave_texto,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COALESCE(MAX(orden), 0) + 1 FROM petra_media_estacion "
                "WHERE estado_key=%s AND clave_texto IS NULL", (estado_key,),
            ).fetchone()
        orden = row[0] if row else 1
        conn.execute(
            "INSERT INTO petra_media_estacion "
            "(estado_key, clave_texto, orden, titulo, url, activo) "
            "VALUES (%s, %s, %s, %s, %s, TRUE)",
            (estado_key, clave_texto, orden, titulo, url_final),
        )
    return redirect(url_for(
        "petra_panel.panel_home", tab="simulador", token=token,
        preset=estado_key, flash="media_agregada",
    ))


@petra_panel_bp.post("/media_estacion/<int:mid>/eliminar")
def media_estacion_eliminar(mid):
    """Borra una media adjunta."""
    _check_token()
    token = request.form.get("token", "")
    estado_key = (request.form.get("estado_key") or "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute("DELETE FROM petra_media_estacion WHERE id=%s", (mid,))
    return redirect(url_for(
        "petra_panel.panel_home", tab="simulador", token=token,
        preset=estado_key, flash="media_eliminada",
    ))


# =============================================================================
# Botones editables por estación (crear nuevos / ocultar defaults)
# =============================================================================

@petra_panel_bp.post("/botones_estacion/custom/crear")
def botones_custom_crear():
    """Agrega un botón custom a una estación (cuando el agente lo pulsa,
    el bot responde con `texto_respuesta` y se queda en el mismo estado)."""
    _check_token()
    token = request.form.get("token", "")
    estado_key = (request.form.get("estado_key") or "").strip()
    clave_texto = (request.form.get("clave_texto") or "").strip() or None
    titulo = (request.form.get("titulo") or "").strip()
    texto_respuesta = (request.form.get("texto_respuesta") or "").strip()
    accion = (request.form.get("accion") or "enviar_texto").strip()
    payload = (request.form.get("payload") or "").strip() or None
    from app.petra_agents import botones_estacion as _b_est
    try:
        _b_est.crear_custom(estado_key, titulo, texto_respuesta,
                            clave_texto=clave_texto,
                            accion=accion, payload=payload)
    except ValueError as e:
        abort(400, str(e))
    return redirect(url_for(
        "petra_panel.panel_home", tab="simulador", token=token,
        preset=estado_key, flash="boton_agregado",
    ))


@petra_panel_bp.post("/botones_estacion/<int:bid>/eliminar")
def botones_eliminar(bid):
    """Borra una regla (custom o override)."""
    _check_token()
    token = request.form.get("token", "")
    estado_key = (request.form.get("estado_key") or "").strip()
    from app.petra_agents import botones_estacion as _b_est
    _b_est.eliminar(bid)
    return redirect(url_for(
        "petra_panel.panel_home", tab="simulador", token=token,
        preset=estado_key, flash="boton_eliminado",
    ))


@petra_panel_bp.post("/botones_estacion/override")
def botones_override_toggle():
    """Oculta o desoculta un botón default."""
    _check_token()
    token = request.form.get("token", "")
    estado_key = (request.form.get("estado_key") or "").strip()
    boton_id = (request.form.get("boton_id") or "").strip()
    ocultar = request.form.get("ocultar", "0") in ("1", "true", "on")
    from app.petra_agents import botones_estacion as _b_est
    try:
        _b_est.toggle_override(estado_key, boton_id, ocultar)
    except ValueError as e:
        abort(400, str(e))
    return redirect(url_for(
        "petra_panel.panel_home", tab="simulador", token=token,
        preset=estado_key,
        flash=("boton_ocultado" if ocultar else "boton_restaurado"),
    ))


# =============================================================================
# Observabilidad: tool-calls (vista "qué está haciendo el bot por dentro")
# =============================================================================

@petra_panel_bp.get("/tool-calls")
def tool_calls_vista():
    """Dashboard mínimo de observabilidad del tool-calling.
    Query params:
      - fase, tool, telefono: filtros (opcionales, substring/exact)
      - limit: cantidad de filas (default 100, max 500)
    """
    _check_token()
    token = (request.args.get("token") or "").strip()
    fase = (request.args.get("fase") or "").strip()
    tool = (request.args.get("tool") or "").strip()
    telefono = (request.args.get("telefono") or "").strip()
    solo_errores = request.args.get("errores", "") in ("1", "true", "on")
    try:
        limit = max(1, min(500, int(request.args.get("limit") or 100)))
    except Exception:
        limit = 100

    where = []
    params = []
    if fase:
        where.append("fase = %s")
        params.append(fase)
    if tool:
        where.append("tool_nombre = %s")
        params.append(tool)
    if telefono:
        where.append("telefono = %s")
        params.append(telefono)
    if solo_errores:
        where.append("ok = FALSE")
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with _db._conexion_directa(timeout=10) as conn:
        filas = _rows(conn,
            "SELECT id, created_at, telefono, cid, fase, mensaje_user, "
            "       tool_nombre, tool_args, tool_resultado, ok, latencia_ms, modelo "
            "FROM petra_tool_calls" + where_sql + " "
            "ORDER BY id DESC LIMIT %s",
            tuple(params) + (limit,))
        # Métricas agregadas de las últimas 24h
        resumen = _rows(conn,
            "SELECT fase, tool_nombre, "
            "       COUNT(*) AS total, "
            "       COUNT(*) FILTER (WHERE NOT ok) AS errores, "
            "       ROUND(AVG(latencia_ms)::numeric, 0) AS lat_prom_ms "
            "FROM petra_tool_calls "
            "WHERE created_at >= NOW() - INTERVAL '24 hours' "
            "GROUP BY fase, tool_nombre "
            "ORDER BY total DESC")
        total_24h = conn.execute(
            "SELECT COUNT(*), COUNT(*) FILTER (WHERE NOT ok) "
            "FROM petra_tool_calls WHERE created_at >= NOW() - INTERVAL '24 hours'"
        ).fetchone()
    import json as _json
    for f in filas:
        try:
            f["tool_args_str"] = _json.dumps(f.get("tool_args") or {},
                                             ensure_ascii=False)
        except Exception:
            f["tool_args_str"] = str(f.get("tool_args"))
        try:
            f["tool_resultado_str"] = _json.dumps(f.get("tool_resultado") or {},
                                                   ensure_ascii=False)
        except Exception:
            f["tool_resultado_str"] = str(f.get("tool_resultado"))
    return render_template(
        "petra_tool_calls.html",
        filas=filas,
        resumen=resumen,
        total_24h=(total_24h[0] if total_24h else 0),
        errores_24h=(total_24h[1] if total_24h else 0),
        filtros={"fase": fase, "tool": tool, "telefono": telefono,
                 "errores": solo_errores, "limit": limit},
        token=token,
    )


# =============================================================================
# Evals: correr golden set contra el LLM real desde el panel
# =============================================================================

@petra_panel_bp.get("/evals")
def evals_vista():
    """Lista los casos de evals disponibles y permite correrlos."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    from pathlib import Path
    import json as _json
    golden_dir = Path(__file__).parent / "evals" / "golden"
    casos = []
    for p in sorted(golden_dir.glob("*.json")):
        try:
            with open(p, encoding="utf-8") as f:
                data = _json.load(f)
            casos.append({"file": p.name, "name": data.get("name"),
                          "fase": data.get("fase"),
                          "turnos": len(data.get("turnos") or [])})
        except Exception as e:
            casos.append({"file": p.name, "error": str(e)[:120]})
    return render_template("petra_evals.html", casos=casos, token=token,
                           resultado=None)


@petra_panel_bp.post("/evals/run")
def evals_run():
    """Corre todos los evals contra el LLM real y devuelve resultado."""
    _check_token()
    token = (request.form.get("token") or "").strip()
    import io, contextlib
    from app.evals.runner import GOLDEN_DIR, _correr_caso
    paths = sorted(GOLDEN_DIR.glob("*.json"))
    buffer = io.StringIO()
    resultados = []
    with contextlib.redirect_stdout(buffer):
        for p in paths:
            try:
                ok, nombre, errs = _correr_caso(p)
                resultados.append({"file": p.name, "name": nombre,
                                   "ok": ok, "errors": errs})
            except Exception as e:
                resultados.append({"file": p.name, "name": p.stem,
                                   "ok": False,
                                   "errors": [f"excepcion: {type(e).__name__}: {str(e)[:200]}"]})
    log_text = buffer.getvalue()
    pasaron = sum(1 for r in resultados if r["ok"])
    from pathlib import Path
    import json as _json
    casos = []
    for p in sorted(GOLDEN_DIR.glob("*.json")):
        try:
            with open(p, encoding="utf-8") as f:
                data = _json.load(f)
            casos.append({"file": p.name, "name": data.get("name"),
                          "fase": data.get("fase"),
                          "turnos": len(data.get("turnos") or [])})
        except Exception:
            casos.append({"file": p.name})
    return render_template("petra_evals.html", casos=casos, token=token,
                           resultado={"resultados": resultados,
                                      "pasaron": pasaron,
                                      "total": len(resultados),
                                      "log": log_text})


# =============================================================================
# Admin: reset de un agente por teléfono (uso puntual de testing)
# =============================================================================

@petra_panel_bp.get("/flow")
def flow_vista():
    """Flow explorer: documento vivo del flow del bot.
    Lee todas las claves de petra_textos activas, las agrupa por fase
    (prefijo), y muestra el contenido actual. Si el admin edita un
    texto en el panel de textos, acá se refleja al toque."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    try:
        with _db._conexion_directa(timeout=10) as conn:
            rows = _rows(conn,
                "SELECT clave, contenido, activo, updated_at "
                "FROM petra_textos "
                "ORDER BY clave")
    except Exception as e:
        return f"❌ Error leyendo petra_textos: {e}", 500
    import html as _html
    import re as _re
    orden_fases = [
        "inscripcion", "capacitacion", "autorizacion", "activacion",
        "citas", "inventario", "nudges", "fallback", "boton", "otros",
    ]
    # Pre-procesamos cada item: HTML-escape + resaltar variables {X} +
    # convertir saltos de línea en <br> + resaltar *bold*.
    for r in rows:
        raw = r.get("contenido") or ""
        esc = _html.escape(raw)
        esc = _re.sub(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}",
                      r'<span class="var">{\1}</span>', esc)
        esc = _re.sub(r"\*([^*\n]+?)\*", r"<b>\1</b>", esc)
        esc = esc.replace("\n", "<br>")
        r["contenido_html"] = esc
    # Agrupar por prefijo (fase)
    secciones = {}
    for r in rows:
        clave = r.get("clave") or ""
        pref = clave.split(".", 1)[0] if "." in clave else "otros"
        pref = pref if pref in orden_fases else "otros"
        secciones.setdefault(pref, []).append(r)
    secciones_ordenadas = [(f, secciones[f]) for f in orden_fases if f in secciones]
    return render_template(
        "petra_flow.html",
        secciones=secciones_ordenadas,
        total=len(rows),
        activos=sum(1 for r in rows if r.get("activo")),
        token=token,
    )


@petra_panel_bp.get("/_admin/run-evals")
def admin_run_evals():
    """Corre los goldens end-to-end (app/evals_e2e) contra la DB prod,
    usando teléfonos de prueba +99999* que se auto-limpian.

    Query params:
      - name: nombre del golden a correr (opcional; si no, corre todos)
      - baseline: 1 para guardar baseline.json (snapshot del output)
    Devuelve resumen JSON con pass/fail por golden.
    """
    _check_token()
    import json as _json
    import io, contextlib
    from pathlib import Path
    from app.evals_e2e import runner as _runner
    name = (request.args.get("name") or "").strip()
    guardar_baseline = request.args.get("baseline") == "1"
    goldens = _runner._listar()
    if name:
        goldens = [p for p in goldens if p.name == name or p.stem == name]
    if not goldens:
        return "No hay goldens coincidentes", 404
    resultados = []
    failed = 0
    for p in goldens:
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok, res = _runner.run_golden(p, verbose=True)
            res["log"] = buf.getvalue()
            resultados.append(res)
            if not ok:
                failed += 1
        except Exception as e:
            import traceback
            resultados.append({"name": p.stem, "ok": False,
                               "errores_total": 1,
                               "exception": f"{type(e).__name__}: {e}",
                               "traceback": traceback.format_exc()})
            failed += 1
    if guardar_baseline:
        try:
            with open(_runner.BASELINE_FILE, "w") as f:
                _json.dump(resultados, f, indent=2, ensure_ascii=False, default=str)
        except Exception:
            pass
    return (_json.dumps({
        "total": len(goldens),
        "ok": len(goldens) - failed,
        "failed": failed,
        "resultados": resultados,
    }, indent=2, ensure_ascii=False, default=str), 200, {"Content-Type": "application/json"})


@petra_panel_bp.get("/_admin/briefing-valentina")
def admin_briefing_valentina():
    """Dispara el briefing diario a Valentina ahora, sin esperar al cron 8am."""
    _check_token()
    try:
        from app.scheduler import _petra_briefing_valentina
        _petra_briefing_valentina()
        return "OK ✅ Briefing enviado a VALENTINA_PHONE.", 200
    except Exception as e:
        import traceback
        return (f"❌ Error: {type(e).__name__}: {e}\n{traceback.format_exc()}",
                500)


@petra_panel_bp.get("/_admin/enviar-plantilla-volvemos")
def admin_enviar_plantilla_volvemos():
    """INHABILITADO. El envío one-shot ya se hizo el 2026-10-28.
    La URL quedó expuesta a prefetch/preview del navegador y disparó
    envíos duplicados; se bloquea para que no vuelva a pasar.
    """
    return ("Endpoint inhabilitado. El envío del template volvemos ya se "
            "ejecutó el 28/10/2026. Para una nueva campaña, hablar con "
            "ingeniería y crear una ruta nueva con lock de concurrencia.",
            410, {"Content-Type": "text/plain; charset=utf-8"})

    # ------------------------------------------------------------------
    # Código original preservado abajo (muerto) por si hace falta
    # resucitarlo manualmente. NO se ejecuta: el return de arriba corta.
    # ------------------------------------------------------------------
    _check_token()
    from app import petra_wa as _pwa_tpl
    IDS = [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 19, 20,
           21, 22, 23, 24, 26, 27, 29, 30]
    dry = (request.args.get("dry") or "").lower() in ("1", "true", "yes")
    # ?limit=N → corta después de N envíos.  ?offset=N → salta los primeros N.
    # Útil para mandar primero sólo al que querés probar (limit=1) y después
    # al resto (offset=1).
    def _int_arg(name, default=0):
        v = (request.args.get(name) or "").strip()
        try:
            return int(v) if v else default
        except ValueError:
            return default
    limit = _int_arg("limit", 0)
    offset = _int_arg("offset", 0)
    enviados = []
    fallos = []
    try:
        with _db._conexion_directa(timeout=15) as conn:
            rows = conn.execute(
                "SELECT id, telefono, nombre FROM petra_contactos "
                "WHERE id = ANY(%s) ORDER BY id",
                (IDS,),
            ).fetchall()
    except Exception as e:
        return f"❌ Error leyendo contactos: {type(e).__name__}: {e}", 500

    # Aplicar offset + limit
    if offset:
        rows = rows[offset:]
    if limit:
        rows = rows[:limit]

    for cid, tel, nombre in rows:
        if dry:
            enviados.append(f"[DRY] #{cid} {nombre or '(sin nombre)'} → {tel}")
            continue
        try:
            r = _pwa_tpl.send_template(
                to=tel,
                template_name="petra_volvemos_v2",
                language="es_CO",
                components=[{
                    "type": "header",
                    "parameters": [{
                        "type": "image",
                        "image": {
                            "link": f"{os.environ.get('PUBLIC_BASE_URL', 'https://panel.soypetra.com').rstrip('/')}/static/petra_volvemos.png",
                        },
                    }],
                }],
            )
            if r.get("ok"):
                nota = ""
                if r.get("stub"):
                    nota = " [STUB — sin credenciales]"
                elif r.get("whitelist_skip"):
                    nota = " [SKIP whitelist]"
                elif r.get("simulated"):
                    nota = " [SIM]"
                enviados.append(
                    f"#{cid} {nombre or '(sin nombre)'} → {tel}{nota}"
                )
            else:
                fallos.append(
                    f"#{cid} {nombre or '(sin nombre)'} → {tel} "
                    f"ERROR {r.get('status')}: {str(r.get('body', ''))[:200]}"
                )
        except Exception as e:
            fallos.append(
                f"#{cid} {nombre or '(sin nombre)'} → {tel} "
                f"EXCEPTION: {type(e).__name__}: {e}"
            )

    out = []
    out.append(f"Enviados ({len(enviados)}):")
    out.extend(enviados)
    out.append("")
    out.append(f"Fallos ({len(fallos)}):")
    out.extend(fallos)
    if dry:
        out.append("")
        out.append("(dry-run: no se envió nada. Pasá ?dry=0 para enviar.)")
    return "\n".join(out), 200, {"Content-Type": "text/plain; charset=utf-8"}


@petra_panel_bp.post("/_admin/enviar-pregunta-reactivacion")
def admin_enviar_pregunta_reactivacion():
    """Envía el template `petra_pregunta_dos_opciones` a las 10 agentes que
    leyeron pero no respondieron el template `petra_volvemos_v2` del 28/10.

    POST only (evita prefetch del navegador que nos duplicó envíos la vez
    anterior). Protección adicional: NO re-envía a quienes ya tengan un
    mensaje OUT de este mismo template en últimos 7 días.

    Params:
      ?dry=1        → preview sin enviar
      ?cids=6,14    → sólo a esos CIDs (default: los 10 pre-aprobados)
      ?limit=N      → corta después de N envíos (para probar con 1)
      ?offset=N     → salta los primeros N
    """
    _check_token()
    from app import petra_wa as _pwa_tpl
    import time as _time

    TEMPLATE = "petra_pregunta_dos_opciones"
    # Las 10 agentes que leyeron pero no respondieron el petra_volvemos_v2
    # (query ejecutada el 28/10/2026 — ver conversación con Fabricio).
    IDS_DEFAULT = [6, 14, 8, 26, 20, 23, 21, 3, 30, 15]

    dry = (request.args.get("dry") or "").lower() in ("1", "true", "yes")

    def _int_arg(name, default=0):
        v = (request.args.get(name) or "").strip()
        try:
            return int(v) if v else default
        except ValueError:
            return default
    limit = _int_arg("limit", 0)
    offset = _int_arg("offset", 0)

    cids_param = (request.args.get("cids") or "").strip()
    if cids_param:
        try:
            ids = [int(x) for x in cids_param.split(",") if x.strip()]
        except ValueError:
            return ("Param cids inválido. Formato: cids=1,2,3",
                    400, {"Content-Type": "text/plain; charset=utf-8"})
    else:
        ids = list(IDS_DEFAULT)

    enviados, fallos, skipped = [], [], []
    try:
        with _db._conexion_directa(timeout=15) as conn:
            rows = conn.execute(
                "SELECT id, telefono, nombre FROM petra_contactos "
                "WHERE id = ANY(%s) ORDER BY id",
                (ids,),
            ).fetchall()
            # Protección anti-duplicado: cualquier OUT template a este
            # mismo telefono en los últimos 7 días cuyo payload mencione
            # el nombre del template.
            ya_enviados = conn.execute(
                "SELECT DISTINCT telefono FROM mensajes "
                "WHERE direccion='out' AND tipo='template' "
                "AND fecha > NOW() - INTERVAL '7 days' "
                "AND payload::text LIKE %s",
                (f"%{TEMPLATE}%",),
            ).fetchall()
            ya_set = {r[0] for r in ya_enviados}
    except Exception as e:
        return (f"❌ Error leyendo contactos: {type(e).__name__}: {e}",
                500, {"Content-Type": "text/plain; charset=utf-8"})

    if offset:
        rows = rows[offset:]
    if limit:
        rows = rows[:limit]

    for cid, tel, nombre in rows:
        primer_nombre = ((nombre or "").split() or ["amiga"])[0]
        if tel in ya_set:
            skipped.append(
                f"#{cid} {nombre or '(sin nombre)'} → {tel} [YA ENVIADO en últimos 7d]"
            )
            continue
        if dry:
            enviados.append(
                f"[DRY] #{cid} {nombre or '(sin nombre)'} → {tel} · {{1}}={primer_nombre}"
            )
            continue
        try:
            r = _pwa_tpl.send_template(
                to=tel,
                template_name=TEMPLATE,
                language="es_CO",
                components=[{
                    "type": "body",
                    "parameters": [{"type": "text", "text": primer_nombre}],
                }],
            )
            if r.get("ok"):
                nota = ""
                if r.get("stub"):
                    nota = " [STUB]"
                elif r.get("whitelist_skip"):
                    nota = " [SKIP whitelist]"
                enviados.append(
                    f"#{cid} {nombre or '(sin nombre)'} → {tel}{nota}"
                )
                # Rate-limit entre envíos reales para no fundir el número.
                _time.sleep(2)
            else:
                fallos.append(
                    f"#{cid} {nombre or '(sin nombre)'} → {tel} "
                    f"ERROR {r.get('status')}: {str(r.get('body', ''))[:200]}"
                )
        except Exception as e:
            fallos.append(
                f"#{cid} {nombre or '(sin nombre)'} → {tel} "
                f"EXCEPTION: {type(e).__name__}: {e}"
            )

    out = []
    out.append(f"Template: {TEMPLATE}")
    out.append(f"Total CIDs considerados: {len(ids)}")
    out.append("")
    out.append(f"✅ Enviados ({len(enviados)}):")
    out.extend(enviados)
    if skipped:
        out.append("")
        out.append(f"⏭  Skipped — ya enviados en 7d ({len(skipped)}):")
        out.extend(skipped)
    if fallos:
        out.append("")
        out.append(f"❌ Fallos ({len(fallos)}):")
        out.extend(fallos)
    if dry:
        out.append("")
        out.append("(dry-run: no se envió nada. POST sin ?dry para enviar.)")
    return ("\n".join(out), 200, {"Content-Type": "text/plain; charset=utf-8"})


@petra_panel_bp.get("/_admin/nudges-run")
def admin_nudges_run():
    """Dispara la evaluación de todos los nudges manualmente, sin esperar
    al cron. Usa el panel token. Devuelve resumen de reglas evaluadas +
    nudges enviados.
    NO borra NI modifica agentes — solo envía mensajes de nudge a las que
    cumplan la condición de tiempo + estado.

    Antes de evaluar, carga las reglas default si la tabla está vacía
    (idempotente). Esto garantiza que funcione aunque nadie haya ido
    manualmente al panel a sembrarlas."""
    _check_token()
    from app.petra_agents import nudges as _n
    try:
        ins, upd, omi = _n.seed_reglas(forzar=False)
        reglas, enviados = _n.evaluar_y_enviar()
        return (f"OK ✅ Reglas seed: {ins} nuevas, {upd} actualizadas, {omi} ya existían.\n"
                f"Nudges evaluados: {reglas} reglas activas → "
                f"{enviados} mensajes enviados a agentes paradas.\n"
                f"Revisá /panel/petra/tool-calls o los logs de Render "
                f"para ver el detalle."), 200
    except Exception as e:
        import traceback
        return f"❌ Error: {type(e).__name__}: {e}\n{traceback.format_exc()}", 500


@petra_panel_bp.post("/_admin/recordatorios-auto-run")
def admin_recordatorios_auto_run():
    """Dispara manualmente la pasada de recordatorios automáticos del paso
    actual (equivalente al 📣 Recordar del panel para cada agente atascada
    >72h sin OUT reciente). El cron corre cada 4h; este endpoint es para
    forzar una pasada ad-hoc. POST only, respeta la ventana horaria por
    default; pasá ?forzar=1 para ignorarla."""
    _check_token()
    from app.petra_agents import nudges as _n
    forzar = (request.args.get("forzar") or "").lower() in ("1", "true", "yes")
    try:
        candidatas, enviados = _n.evaluar_recordatorios_automaticos(
            forzar_horario=forzar)
        return (f"OK ✅ Recordatorios automáticos: {candidatas} candidatas "
                f"evaluadas → {enviados} enviados.\n"
                f"(Las no-enviadas están en cooldown 72h, o el bot ya les habló "
                f"en últimas 48h, o estamos fuera de horario laboral — "
                f"usá ?forzar=1 para ignorar el horario.)"), 200
    except Exception as e:
        import traceback
        return (f"❌ Error: {type(e).__name__}: {e}\n{traceback.format_exc()}",
                500)


@petra_panel_bp.route("/_admin/sembrar-propietarios-dummy", methods=["POST", "GET"])
def admin_sembrar_propietarios_dummy():
    """Setea un teléfono dummy en inmuebles_visitante.propietario_telefono
    para los inmuebles activos que no tienen uno. Útil para probar el flow
    end-to-end del wa.me del propietario sin tener propietarios reales.

    Query params:
      telefono (requerido): E164 sin + (ej. 573227057375).
      solo_vacios (opcional, default=1): si 1, solo pisa los inmuebles sin
        propietario_telefono. Si 0, pisa TODOS los activos.
    """
    _check_token()
    tel = (request.args.get("telefono") or "").strip().lstrip("+")
    if not tel.isdigit() or len(tel) < 10:
        return "❌ Falta ?telefono=<E164 sin +>", 400
    solo_vacios = (request.args.get("solo_vacios") or "1").lower() in ("1", "true", "yes")

    try:
        with _db._conexion_directa(timeout=10) as conn:
            if solo_vacios:
                cur = conn.execute(
                    "UPDATE inmuebles_visitante SET propietario_telefono=%s "
                    "WHERE activo=TRUE AND (propietario_telefono IS NULL "
                    "   OR propietario_telefono='') "
                    "RETURNING id",
                    (tel,),
                )
            else:
                cur = conn.execute(
                    "UPDATE inmuebles_visitante SET propietario_telefono=%s "
                    "WHERE activo=TRUE RETURNING id",
                    (tel,),
                )
            filas = cur.fetchall()
            n = len(filas)
        return (f"OK ✅ {n} inmueble(s) actualizados con "
                f"propietario_telefono={tel} "
                f"(solo_vacios={solo_vacios}).\n"), 200
    except Exception as e:
        import traceback
        return (f"❌ Error: {type(e).__name__}: {e}\n{traceback.format_exc()}",
                500)


@petra_panel_bp.get("/_admin/enviar-nudge")
def admin_enviar_nudge_manual():
    """Envía UN nudge específico a UN teléfono, sin importar hace cuánto
    está en ese estado ni si ya lo recibió antes. Útil para probar que
    el envío funciona desde una agente puntual.

    Query params:
      - tel: teléfono (ej. 573227057375)
      - clave: clave del nudge (ej. kit_enviado_72h). Si no se pasa, usa
               la clave default del estado actual de la agente.
    NO toca el flag nudges_enviados — es puramente para test."""
    _check_token()
    tel = (request.args.get("tel") or "").strip().lstrip("+").replace(" ", "")
    clave_pedida = (request.args.get("clave") or "").strip()
    if not tel or not tel.isdigit():
        return "Falta ?tel=<telefono> (solo dígitos)", 400
    from app.petra_agents import nudges as _n
    from app.petra_agents.textos import t as _t
    from app import petra_wa, db as _db2
    try:
        with _db2._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "SELECT c.id, c.nombre, r.metadata->>'estado_agente' "
                "FROM petra_contactos c "
                "JOIN petra_contacto_roles r ON r.contacto_id=c.id "
                "AND r.rol='agente_petra' "
                "WHERE c.telefono=%s", (tel,)
            ).fetchone()
        if not row:
            return f"Sin agente con telefono={tel}", 404
        cid, nombre, estado = row
        # Busco la regla: si no se pidió clave específica, uso la más
        # chica (menor horas) para el estado actual.
        reglas = [r for r in _n.listar_reglas(solo_activas=True)
                  if (clave_pedida and r["clave"] == clave_pedida)
                  or (not clave_pedida and r["estado_origen"] == estado)]
        if not reglas:
            return (f"Sin regla de nudge para estado={estado} / clave={clave_pedida or '(auto)'}. "
                    f"Reglas disponibles: {[r['clave'] for r in _n.listar_reglas(solo_activas=True)]}"), 404
        reglas.sort(key=lambda r: int(r.get("horas_sin_avanzar") or 0))
        regla = reglas[0]
        texto = _t(
            regla["texto_clave"],
            fallback=f"[nudge {regla['clave']} — texto no cargado]",
            nombre=(nombre or "").split()[0] if nombre else "",
        )
        petra_wa.send_text(tel, texto)
        return (f"OK ✅ Nudge '{regla['clave']}' enviado manualmente a tel={tel} "
                f"(estado actual: {estado}). NO se marcó dedup — el próximo "
                f"run del cron también se lo puede volver a mandar."), 200
    except Exception as e:
        import traceback
        return f"❌ Error: {type(e).__name__}: {e}\n{traceback.format_exc()}", 500


@petra_panel_bp.get("/_admin/reset-agente")
def admin_reset_agente_por_tel():
    """Elimina el rol agente_petra + progreso de un contacto por teléfono.
    Usa el panel token como auth (mismo mecanismo que el resto del panel).
    Útil para re-probar flujos desde cero sin tener que navegar la UI."""
    _check_token()
    tel = (request.args.get("tel") or "").strip().lstrip("+").replace(" ", "")
    if not tel or not tel.isdigit():
        return "Falta ?tel=<telefono> (solo dígitos)", 400
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT id FROM petra_contactos WHERE telefono=%s", (tel,)
        ).fetchone()
        if not row:
            return f"Sin contacto con telefono={tel}", 404
        cid = row[0]
        n_rol = conn.execute(
            "DELETE FROM petra_contacto_roles "
            "WHERE contacto_id=%s AND rol='agente_petra'",
            (cid,),
        ).rowcount
        n_cap = 0
        try:
            n_cap = conn.execute(
                "DELETE FROM petra_capacitacion_progreso WHERE contacto_id=%s",
                (cid,),
            ).rowcount
        except Exception:
            pass
        n_intent = 0
        try:
            n_intent = conn.execute(
                "DELETE FROM petra_intent_store WHERE telefono=%s", (tel,)
            ).rowcount
        except Exception:
            pass
        n_sess = 0
        try:
            n_sess = conn.execute(
                "UPDATE petra_sesiones SET cerrado_at=NOW() "
                "WHERE telefono=%s AND cerrado_at IS NULL", (tel,)
            ).rowcount
        except Exception:
            pass
    return (f"OK ✅ Agente reseteado — tel={tel}, cid={cid}, "
            f"rol_eliminado={n_rol}, cap_eliminada={n_cap}, "
            f"intent_eliminado={n_intent}, sesiones_cerradas={n_sess}. "
            f"Ya podés escribirle desde tu WhatsApp y arranca de cero."), 200


# =============================================================================
# M4.A — Endpoints humano-in-the-loop para el flow determinístico del kit.
# =============================================================================


def _buscar_agente_por_tel(tel):
    """Devuelve (cid, meta) o (None, None). Normaliza el teléfono."""
    import json as _json
    tel = (tel or "").strip().lstrip("+").replace(" ", "")
    if not tel or not tel.isdigit():
        return None, None, None
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT c.id, r.metadata FROM petra_contactos c "
            "JOIN petra_contacto_roles r ON r.contacto_id=c.id "
            "AND r.rol='agente_petra' WHERE c.telefono=%s",
            (tel,),
        ).fetchone()
    if not row:
        return None, None, tel
    cid = row[0]
    meta = row[1]
    if isinstance(meta, str):
        try:
            meta = _json.loads(meta)
        except Exception:
            meta = {}
    meta = dict(meta or {})
    return cid, meta, tel


@petra_panel_bp.get("/_admin/kit-qr-cargado")
def admin_kit_qr_cargado():
    """Humano confirma: fotos del libro OK + QR cargado en el sistema.
    Transiciona el estado del agente al sub-paso `qr_cargado` y envía
    por WhatsApp el mensaje con el botón ONBAG_QR_CARGADO.

    Uso:
        GET /panel/petra/_admin/kit-qr-cargado?tel=<tel>&token=<PANEL_TOKEN>
    """
    _check_token()
    cid, meta, tel = _buscar_agente_por_tel(request.args.get("tel") or "")
    if cid is None:
        return (f"Sin agente_petra con telefono={tel!r}", 404)
    estado = (meta.get("estado_agente") or "").strip()
    if estado not in ("kit_pendiente", "kit_enviado"):
        return (f"Estado inválido para QR cargado: {estado!r} "
                f"(se esperaba kit_pendiente / kit_enviado)", 400)
    try:
        from app.petra_agents import kit_v3 as _kv3
        with _db._conexion_directa(timeout=10) as conn:
            ok = _kv3.disparar_qr_cargado(conn, cid, tel, meta)
    except Exception as e:
        return f"Error disparando qr-cargado: {e!r}", 500
    if not ok:
        return "No se pudo disparar (estado no válido)", 400
    return (f"OK ✅ kit-qr-cargado disparado — tel={tel}, cid={cid}, "
            f"paso=qr_cargado. Se envió msg al chat con botón "
            f"ONBAG_QR_CARGADO."), 200


@petra_panel_bp.get("/_admin/kit-guia")
def admin_kit_guia():
    """Humano setea el número de guía del envío del kit. Guarda
    `meta.kit_guia`, transiciona a `guia_enviada` y manda al chat el
    mensaje con el número de guía.

    Uso:
        GET /panel/petra/_admin/kit-guia?tel=<tel>&guia=<N>&token=<TK>

    Si guia= viene vacío, se usa el msg "guía te la compartimos cuando
    esté disponible" (igual que el flow interno). Si meta.kit_guia ya
    existía, se sobrescribe con el nuevo valor.
    """
    _check_token()
    cid, meta, tel = _buscar_agente_por_tel(request.args.get("tel") or "")
    if cid is None:
        return (f"Sin agente_petra con telefono={tel!r}", 404)
    guia = (request.args.get("guia") or "").strip()
    estado = (meta.get("estado_agente") or "").strip()
    if estado not in ("kit_pendiente", "kit_enviado"):
        return (f"Estado inválido para kit-guia: {estado!r}", 400)
    try:
        from app.petra_agents import kit_v3 as _kv3
        with _db._conexion_directa(timeout=10) as conn:
            ok = _kv3.disparar_guia(conn, cid, tel, meta, guia)
    except Exception as e:
        return f"Error disparando kit-guia: {e!r}", 500
    if not ok:
        return "No se pudo disparar (estado no válido)", 400
    return (f"OK ✅ kit-guia seteado — tel={tel}, cid={cid}, "
            f"guia={guia!r}, paso=guia_enviada."), 200


# =============================================================================
# Visitante QR — Admin de conjuntos, inmuebles y solicitudes de contacto
# =============================================================================
# Este bloque administra el inventario que consume el flujo WhatsApp
# `app/petra_visitante/*` (tablas `conjuntos_visitante`, `inmuebles_visitante`,
# `visitante_contactos`). Reutiliza `_check_token` y `_rows` ya definidos
# arriba y el mismo patrón de conexión directa que usa el router visitante.


def _fmt_precio_cop(valor):
    """Formato $ 1.950.000 — reutiliza textos.formatear_precio del visitante
    para no divergir del formato que ve el usuario en WhatsApp.
    Devuelve '—' cuando el valor es 0/None (precio no definido)."""
    try:
        if valor is None or int(valor) == 0:
            return "—"
    except (ValueError, TypeError):
        pass
    try:
        from app.petra_visitante.textos import formatear_precio
        return formatear_precio(valor)
    except Exception:
        try:
            n = int(valor)
            if n <= 0:
                return "Sin precio"
            return "$ " + f"{n:,}".replace(",", ".")
        except (TypeError, ValueError):
            return "Sin precio"


@petra_panel_bp.get("/v2")
def panel_v2_home():
    """Dashboard — redirige a /v2/activos (la vista operativa rápida).
    Antes servía los KPIs viejos pero eran demasiado lentos (~60s).
    Para los KPIs viejos: /v2/metricas-kpis."""
    _check_token()
    from urllib.parse import quote
    token = (request.args.get("token") or "").strip()
    return redirect(f"/panel/petra/v2/activos?token={quote(token)}")


@petra_panel_bp.get("/v2/metricas-kpis")
def panel_v2_metricas_kpis():
    """Dashboard viejo (KPIs 6 secciones). Es lento (~15-60s por las
    múltiples queries). Mantenido en una URL propia por si hace falta."""
    _check_token()
    token = (request.args.get("token") or "").strip()

    stats = {"agentes": 0, "inmuebles": 0, "demanda_7d": 0, "visitas_7d": 0,
             "agentes_delta": None, "inmuebles_delta": None,
             "demanda_delta": None, "visitas_delta": None}
    chart = {"labels": [], "mensajes_in": [], "mensajes_out": []}
    distribucion = []
    actividad = []

    try:
        with _db._conexion_directa(timeout=5) as conn:
            # ---- Agentes activas (estados productivos) ----
            r = conn.execute(
                "SELECT COUNT(*) FROM petra_contacto_roles "
                " WHERE rol='agente_petra' "
                "   AND metadata->>'estado_agente' IN "
                "       ('inscrito','capacitacion_completa','autorizacion_pendiente',"
                "        'kit_pendiente','kit_recibido','activa')"
            ).fetchone()
            stats["agentes"] = (r[0] if r else 0) or 0

            # ---- Inmuebles activos + delta (vs. semana pasada) ----
            r = conn.execute(
                "SELECT COUNT(*) FROM inmuebles_visitante WHERE activo=TRUE"
            ).fetchone()
            stats["inmuebles"] = (r[0] if r else 0) or 0
            r = conn.execute(
                "SELECT COUNT(*) FROM inmuebles_visitante "
                " WHERE creado_en > NOW() - INTERVAL '7 days' AND activo=TRUE"
            ).fetchone()
            stats["inmuebles_delta"] = (r[0] if r else 0) or 0

            # ---- Demanda (interesados por QR, 7d) + delta ----
            r = conn.execute(
                "SELECT COUNT(*) FILTER (WHERE creado_en > NOW() - INTERVAL '7 days'), "
                "       COUNT(*) FILTER (WHERE creado_en > NOW() - INTERVAL '14 days' "
                "                          AND creado_en <= NOW() - INTERVAL '7 days') "
                "  FROM petra_interesados_qr"
            ).fetchone()
            if r:
                stats["demanda_7d"] = r[0] or 0
                prev = r[1] or 0
                if prev:
                    stats["demanda_delta"] = int((stats["demanda_7d"] - prev) * 100 / prev)

            # ---- Visitas 7d + delta ----
            r = conn.execute(
                "SELECT COUNT(*) FILTER (WHERE created_at > NOW() - INTERVAL '7 days'), "
                "       COUNT(*) FILTER (WHERE created_at > NOW() - INTERVAL '14 days' "
                "                          AND created_at <= NOW() - INTERVAL '7 days') "
                "  FROM petra_visitas"
            ).fetchone()
            if r:
                stats["visitas_7d"] = r[0] or 0
                prev = r[1] or 0
                if prev:
                    stats["visitas_delta"] = int((stats["visitas_7d"] - prev) * 100 / prev)

            # ---- Chart: mensajes IN/OUT por día (últimos 14 días) ----
            try:
                rows = conn.execute(
                    "SELECT DATE(fecha) AS d, "
                    "       COUNT(*) FILTER (WHERE direccion='in')  AS inm, "
                    "       COUNT(*) FILTER (WHERE direccion='out') AS outm "
                    "  FROM mensajes "
                    " WHERE fecha > NOW() - INTERVAL '14 days' "
                    " GROUP BY DATE(fecha) "
                    " ORDER BY d ASC"
                ).fetchall()
                for d, inm, outm in rows:
                    chart["labels"].append(d.strftime("%d %b") if d else "")
                    chart["mensajes_in"].append(int(inm or 0))
                    chart["mensajes_out"].append(int(outm or 0))
            except Exception:
                import logging as _lg
                _lg.getLogger(__name__).exception("[panel_v2] chart fallo")

            # ---- Distribución agentes por estado ----
            try:
                rows = conn.execute(
                    "SELECT metadata->>'estado_agente' AS estado, COUNT(*) "
                    "  FROM petra_contacto_roles "
                    " WHERE rol='agente_petra' "
                    " GROUP BY metadata->>'estado_agente' "
                    " ORDER BY 2 DESC"
                ).fetchall()
                for estado, cnt in rows:
                    distribucion.append({
                        "estado": (estado or "sin estado").replace("_", " "),
                        "count": int(cnt or 0),
                    })
            except Exception:
                import logging as _lg
                _lg.getLogger(__name__).exception("[panel_v2] distribucion fallo")

            # ---- Salud (% OK última hora, p95, total eventos) ----
            try:
                r = conn.execute(
                    "SELECT "
                    "  ROUND(100.0 * COUNT(*) FILTER (WHERE resultado='ok') / "
                    "        NULLIF(COUNT(*),0))::int AS pct, "
                    "  PERCENTILE_DISC(0.95) WITHIN GROUP (ORDER BY tiempo_ms) AS p95, "
                    "  COUNT(*) AS tot "
                    "  FROM petra_paso_eventos "
                    " WHERE ts > NOW() - INTERVAL '1 hour' AND ambiente='prod'"
                ).fetchone()
                if r and r[2]:
                    salud = {"pct": r[0], "p95": r[1], "total": r[2]}
                else:
                    salud = {"pct": None, "p95": None, "total": 0}
            except Exception:
                salud = {"pct": None, "p95": None, "total": 0}

            # ---- Actividad reciente ----
            try:
                rows = conn.execute(
                    "SELECT fecha, direccion, tipo, LEFT(resumen, 60) AS r, telefono "
                    "  FROM mensajes "
                    " ORDER BY fecha DESC LIMIT 8"
                ).fetchall()
                for fecha, dire, tipo, r, tel in rows:
                    actividad.append({
                        "fecha": fecha.strftime("%H:%M") if fecha else "",
                        "dia": fecha.strftime("%d %b") if fecha else "",
                        "dir": dire, "tipo": tipo or "",
                        "resumen": r or "", "telefono": tel or "",
                    })
            except Exception:
                import logging as _lg
                _lg.getLogger(__name__).exception("[panel_v2] actividad fallo")

            # ---- Conjuntos % (distribución de inmuebles) ----
            conjuntos_pct = []
            try:
                rows = conn.execute(
                    "SELECT c.nombre, COUNT(i.*) AS cnt "
                    "  FROM conjuntos_visitante c "
                    "  LEFT JOIN inmuebles_visitante i "
                    "    ON i.conjunto_id = c.id AND i.activo=TRUE "
                    " GROUP BY c.id, c.nombre "
                    " HAVING COUNT(i.*) > 0 "
                    " ORDER BY cnt DESC LIMIT 5"
                ).fetchall()
                total_inm = sum(cnt for _, cnt in rows) or 1
                for nombre, cnt in rows:
                    conjuntos_pct.append({
                        "nombre": nombre,
                        "cnt": int(cnt),
                        "pct": int(100 * cnt / total_inm),
                    })
            except Exception:
                conjuntos_pct = []

            # ---- Top inmuebles (más nuevos activos) ----
            top_inmuebles = []
            try:
                rows = conn.execute(
                    "SELECT i.id, i.nro, i.operacion, i.precio, c.nombre "
                    "  FROM inmuebles_visitante i "
                    "  JOIN conjuntos_visitante c ON c.id = i.conjunto_id "
                    " WHERE i.activo=TRUE "
                    " ORDER BY i.creado_en DESC LIMIT 4"
                ).fetchall()
                for iid, nro, op, precio, cjto in rows:
                    p = int(precio or 0)
                    precio_fmt = (f"{p//1_000_000}M" if op == "venta" and p >= 1_000_000
                                  else f"{p:,}" if p > 0 else "—")
                    top_inmuebles.append({
                        "nombre": f"{(nro or 'Inm').replace('(sin especificar)','Inm')}",
                        "operacion": op,
                        "precio_fmt": precio_fmt,
                        "conjunto": cjto or "",
                    })
            except Exception:
                top_inmuebles = []
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] stats query fallo (no crítico)")

    # ---- KPIs por sección (reusa _metricas_piloto + growth numbers) ----
    kpis = {}
    try:
        with _db._conexion_directa(timeout=10) as conn:
            kpis = _metricas_piloto(conn)
            # Growth / marketing extras
            def _one(sql, params=()):
                try:
                    r = conn.execute(sql, params).fetchone()
                    return (r[0] if r else 0) or 0
                except Exception:
                    return 0
            kpis["agentes_nuevas_7d"] = _one(
                "SELECT COUNT(*) FROM petra_contacto_roles "
                "WHERE rol='agente_petra' AND created_at > NOW() - INTERVAL '7 days'")
            kpis["usuarios_nuevos_7d"] = _one(
                "SELECT COUNT(*) FROM petra_contactos "
                "WHERE created_at > NOW() - INTERVAL '7 days'")
            kpis["qr_scans_7d"] = _one(
                "SELECT COUNT(DISTINCT pc.id) FROM petra_contactos pc "
                "WHERE pc.meta->>'visitante_conjunto_id' IS NOT NULL "
                "  AND pc.created_at > NOW() - INTERVAL '7 days'")
            kpis["solicitudes_7d"] = _one(
                "SELECT COUNT(*) FROM visitante_contactos "
                "WHERE created_at > NOW() - INTERVAL '7 days'")
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] kpis fallo")

    # ---- Salud componentes (resumen) ----
    try:
        checks = _run_checks()
        salud_estado, salud_mensaje = _global_status(checks)
    except Exception:
        checks = []
        salud_estado, salud_mensaje = "warn", "No se pudo verificar"

    import json as _json
    total_14d = sum(chart["mensajes_in"]) + sum(chart["mensajes_out"])
    _salud = locals().get("salud") or {"pct": None, "p95": None, "total": 0}
    _cpct = locals().get("conjuntos_pct") or []
    _topi = locals().get("top_inmuebles") or []
    return render_template("petra_panel_v2_home.html",
                           token=token, stats=stats,
                           kpis=kpis,
                           chart_json=_json.dumps(chart),
                           distribucion=distribucion,
                           actividad=actividad,
                           total_14d=total_14d,
                           salud_pct=_salud["pct"],
                           p95=_salud["p95"],
                           total_eventos=_salud["total"],
                           conjuntos_pct=_cpct,
                           top_inmuebles=_topi,
                           checks=checks,
                           salud_estado=salud_estado,
                           salud_mensaje=salud_mensaje)


# /v2/metricas ahora redirige al dashboard unificado (ya no es página aparte)
@petra_panel_bp.get("/v2/metricas-legacy")
def panel_v2_metricas_legacy():
    """Legacy: queda solo por si algún link viejo apunta aquí."""
    return redirect(url_for("petra_panel.panel_v2_home",
                            token=request.args.get("token", "")))


@petra_panel_bp.get("/v2/inmuebles")
def panel_v2_inmuebles():
    """Panel v2: página de Inmuebles con shell Rexora.
    Si viene cid → muestra inmuebles de ese conjunto. Si no → muestra
    selector de conjuntos."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    cid_raw = (request.args.get("cid") or "").strip()
    cid = int(cid_raw) if cid_raw.isdigit() else None
    op_filtro = (request.args.get("op") or "todos").strip()
    estado_filtro = (request.args.get("estado") or "todos").strip()
    tipo_filtro = (request.args.get("tipo") or "todos").strip()
    etapa_filtro = (request.args.get("etapa") or "").strip()

    conjuntos = []
    conjunto = None
    inmuebles = []
    cont = {k: 0 for k in (
        'pendiente_confirmar', 'confirmado_sin_datos', 'confirmado_completo',
        'post_bienvenida', 'post_petra', 'post_credito', 'mandato',
    )}
    # Contadores por etapa v2 (para los tabs de /v2/inmuebles).
    cont_v2 = {k: 0 for k in _ETAPAS_V2}

    try:
        with _db._conexion_directa(timeout=10) as conn:
            # Lista de conjuntos (pills del selector) con conteo
            conjuntos = _rows(conn,
                "SELECT c.id, c.codigo, c.nombre, c.ciudad, "
                "       COUNT(CASE WHEN i.activo THEN 1 END) AS act "
                "  FROM conjuntos_visitante c "
                "  LEFT JOIN inmuebles_visitante i ON i.conjunto_id = c.id "
                " GROUP BY c.id "
                " ORDER BY c.nombre")
            if cid:
                row = conn.execute(
                    "SELECT id, codigo, nombre, ciudad, qr_instalado "
                    "  FROM conjuntos_visitante WHERE id=%s", (cid,),
                ).fetchone()
                if row:
                    conjunto = {"id": row[0], "codigo": row[1],
                                "nombre": row[2], "ciudad": row[3] or "",
                                "conectado": bool(row[4])}
                    where = ["conjunto_id=%s"]
                    params = [cid]
                    if op_filtro in ("arriendo", "venta"):
                        where.append("operacion=%s")
                        params.append(op_filtro)
                    if estado_filtro == "activos":
                        where.append("activo=TRUE")
                    elif estado_filtro == "inactivos":
                        where.append("activo=FALSE")
                    if tipo_filtro in ("apartamento", "casa", "parqueadero",
                                       "deposito", "habitacion", "local", "oficina"):
                        where.append("tipo=%s")
                        params.append(tipo_filtro)
                    sql = (
                        "SELECT id, tipo, nro, operacion, habitaciones, banos, m2, "
                        "       precio, fuente, activo, creado_en, "
                        "       propietario_telefono, gestionado_por_petra, "
                        "       propietario_telefono_original, "
                        "       datos_confirmado_at, bienvenida_at, "
                        "       ofrecer_petra_at, ofrecer_credito_at, mandato_at, "
                        "       es_inmobiliaria, "
                        "       datos_pedidos_a_propietario_at "
                        "  FROM inmuebles_visitante "
                        " WHERE " + " AND ".join(where) +
                        " ORDER BY activo DESC, creado_en DESC"
                    )
                    inmuebles = _rows(conn, sql, tuple(params))
                    # Batch: estado más reciente de la bienvenida por inmueble.
                    # Importante: filtrado por template_name del slot
                    # "bienvenida" activo — así el funnel de "Conversión
                    # bienvenidas" NO se contamina con otros templates
                    # mandados al mismo inmueble (ej. pedir_datos_petra
                    # del bulk de confirmar_datos). Cuando agreguemos un
                    # funnel por slot (servicio/crédito), cada uno se
                    # computará con su template_name.
                    _bv_slot = _leer_slots().get("bienvenida") or ""
                    _iids = [i["id"] for i in inmuebles]
                    _estado_por_iid = {}
                    if _iids and _bv_slot:
                        try:
                            rows_bv = _rows(conn,
                                "SELECT DISTINCT ON (inmueble_id) "
                                "       inmueble_id, estado, enviado_en, "
                                "       sent_at, delivered_at, read_at, "
                                "       clicked_at, failed_at, error_detalle "
                                "  FROM petra_bienvenidas_enviadas "
                                " WHERE inmueble_id = ANY(%s) "
                                "   AND template_name = %s "
                                " ORDER BY inmueble_id, enviado_en DESC",
                                (_iids, _bv_slot))
                            for r in rows_bv:
                                _estado_por_iid[r["inmueble_id"]] = r
                        except Exception:
                            pass
                    for i in inmuebles:
                        _bv = _estado_por_iid.get(i["id"])
                        if _bv:
                            i["bienv_estado"] = _bv.get("estado") or "enviado"
                            i["bienv_sent_at"] = _bv.get("sent_at")
                            i["bienv_delivered_at"] = _bv.get("delivered_at")
                            i["bienv_read_at"] = _bv.get("read_at")
                            i["bienv_clicked_at"] = _bv.get("clicked_at")
                            i["bienv_failed_at"] = _bv.get("failed_at")
                            i["bienv_error"] = _bv.get("error_detalle")
                        else:
                            i["bienv_estado"] = None
                    # Batch: nombre / username del propietario desde
                    # petra_contactos. Se llena solo cuando el propietario
                    # responde a Ella y WhatsApp manda su profile.name.
                    _tels = sorted({
                        _normalizar_celular_co(i.get("propietario_telefono"))
                        for i in inmuebles
                        if _normalizar_celular_co(i.get("propietario_telefono"))
                    })
                    _contacto_por_tel = {}
                    if _tels:
                        try:
                            rows_c = _rows(conn,
                                "SELECT telefono, nombre, username "
                                "  FROM petra_contactos "
                                " WHERE telefono = ANY(%s)",
                                (_tels,))
                            for r in rows_c:
                                _contacto_por_tel[r["telefono"]] = r
                        except Exception:
                            pass
                    for i in inmuebles:
                        i["precio_fmt"] = _fmt_precio_cop(i.get("precio"))
                        i["codigo"] = f"P{i['id']:04d}"
                        i["conjunto_nombre"] = conjunto["nombre"]
                        i["etapa"] = _etapa_inmueble(i)
                        i["etapa_v2"] = _etapa_inmueble_v2(i)
                        cel = _normalizar_celular_co(i.get("propietario_telefono"))
                        i["celular_e164"] = cel
                        i["celular_valido"] = bool(cel)
                        _c = _contacto_por_tel.get(cel) if cel else None
                        i["nombre_contacto"] = (_c or {}).get("nombre") or ""
                        i["username_contacto"] = (_c or {}).get("username") or ""
                        # Pre-computar wa.me URLs + imágenes para los botones
                        # del embudo (lift del v1).
                        try:
                            i["wa_confirmar"] = _wa_url(cel, _texto_confirmar_datos(i))
                            i["wa_bienvenida"] = _wa_url(cel, _texto_bienvenida(i))
                            i["wa_ofrecer_petra"] = _wa_url(cel, _texto_ofrecer_petra(i))
                            i["wa_ofrecer_credito"] = _wa_url(cel, _texto_ofrecer_credito(i))
                        except Exception:
                            i["wa_confirmar"] = i["wa_bienvenida"] = ""
                            i["wa_ofrecer_petra"] = i["wa_ofrecer_credito"] = ""
                        op = (i.get("operacion") or "").lower()
                        if op == "venta":
                            i["img_ofrecer"] = _IMG_ETAPA.get('ofrecer_petra_venta', '')
                            i["img_ofrecer_nombre"] = "venta.webp"
                        else:
                            i["img_ofrecer"] = _IMG_ETAPA.get('ofrecer_petra_arriendo', '')
                            i["img_ofrecer_nombre"] = "arriendo.webp"
                        i["img_credito"] = _IMG_ETAPA.get('ofrecer_credito', '')
                        # Estado "Datos" (Sebas): ok / miss / stale
                        tiene_datos = bool(i.get("m2")) and bool(i.get("precio"))
                        pedido_at = i.get("datos_pedidos_a_propietario_at")
                        if tiene_datos:
                            i["datos_estado"] = "ok"
                            i["datos_dias_pedido"] = None
                        elif pedido_at:
                            try:
                                dias = (_dt.datetime.now(tz=pedido_at.tzinfo or _dt.timezone.utc)
                                        - pedido_at).days
                            except Exception:
                                dias = 0
                            i["datos_dias_pedido"] = dias
                            i["datos_estado"] = "stale" if dias >= 7 else "waiting"
                        else:
                            i["datos_estado"] = "miss"
                            i["datos_dias_pedido"] = None
                        # wa_pedir_datos reusa el texto de confirmar datos
                        # (Sebas → propietario pidiendo m² + precio).
                        i["wa_pedir_datos"] = i.get("wa_confirmar", "")
                        # Días desde cada etapa Sales (para tooltips + label)
                        def _dias_desde(ts):
                            if not ts:
                                return None
                            try:
                                return (_dt.datetime.now(tz=ts.tzinfo or _dt.timezone.utc)
                                        - ts).days
                            except Exception:
                                return None
                        i["bienv_dias"] = _dias_desde(i.get("bienvenida_at"))
                        i["op_dias"]    = _dias_desde(i.get("ofrecer_petra_at"))
                        i["cr_dias"]    = _dias_desde(i.get("ofrecer_credito_at"))
                        # última etapa + hace cuánto (para label visible)
                        if i.get("cr_dias") is not None:
                            i["ult_sales_lbl"] = f"Crédito hace {i['cr_dias']}d"
                        elif i.get("op_dias") is not None:
                            i["ult_sales_lbl"] = f"Inmob hace {i['op_dias']}d"
                        elif i.get("bienv_dias") is not None:
                            i["ult_sales_lbl"] = f"Bienvenida hace {i['bienv_dias']}d"
                        else:
                            i["ult_sales_lbl"] = ""
                    if etapa_filtro:
                        # Si el filtro matchea un slug v2, usar etapa_v2.
                        # Si matchea el embudo viejo, usar etapa.
                        if etapa_filtro in _ETAPAS_V2:
                            inmuebles = [i for i in inmuebles if i["etapa_v2"] == etapa_filtro]
                        else:
                            inmuebles = [i for i in inmuebles if i["etapa"] == etapa_filtro]
                    # Contadores por etapa (universo del conjunto)
                    all_rows = _rows(conn,
                        """SELECT activo, precio, m2, operacion,
                                  datos_confirmado_at, bienvenida_at,
                                  ofrecer_petra_at, ofrecer_credito_at, mandato_at
                             FROM inmuebles_visitante WHERE conjunto_id=%s""",
                        (cid,))
                    for r in all_rows:
                        # Contadores v2 (todos: activos + inactivos, porque
                        # 'no_publicar' justamente es un estado valido).
                        e2 = _etapa_inmueble_v2(r)
                        if e2 in cont_v2:
                            cont_v2[e2] += 1
                        # Contadores viejos (solo activos — compatibilidad)
                        if not r.get("activo"):
                            continue
                        e = _etapa_inmueble(r)
                        if e in cont:
                            cont[e] += 1
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] inmuebles query fallo")

    # Funnel de conversión de bienvenidas sobre los inmuebles visibles.
    # Un inmueble con una bienvenida enviada cuenta como "enviado".
    # delivered/read/clickeado también cuentan los anteriores (son acumulativos
    # porque un click implica delivered + read previos en el funnel).
    bienv_funnel = {"enviados": 0, "entregados": 0, "leidos": 0,
                    "clicks": 0, "fallos": 0}
    try:
        for _i in (inmuebles or []):
            _st = _i.get("bienv_estado")
            if not _st:
                continue
            bienv_funnel["enviados"] += 1
            if _st == "fallido":
                bienv_funnel["fallos"] += 1
                continue
            # Progreso acumulativo: si llegó a read, también está entregado.
            if _i.get("bienv_delivered_at") or _st in ("delivered","read","clickeado"):
                bienv_funnel["entregados"] += 1
            if _i.get("bienv_read_at") or _st in ("read","clickeado"):
                bienv_funnel["leidos"] += 1
            if _st == "clickeado":
                bienv_funnel["clicks"] += 1
    except Exception:
        pass

    # Teléfonos asignados a cada slot (para mostrar/ocultar el bulk
    # "Enviar a seleccionados" según si el slot está en "Ninguno").
    # Las keys son los nombres de pipeline (bienvenida/confirmar_datos/
    # oferta_servicio/oferta_credito), no los de Activados — el template
    # hace la check por `_action[0]`.
    _slots_full = _leer_slots_full()
    _ui_a_pipe = {v: k for k, v in _PIPELINE_TO_ACTIVADOS_SLOT.items()}
    slot_phone_map = {}
    for ui_slot, cfg in _slots_full.items():
        pipe_name = _ui_a_pipe.get(ui_slot, ui_slot)
        slot_phone_map[pipe_name] = bool(
            (cfg.get("phone_number_id") or "").strip()
        )
    return render_template(
        "petra_panel_v2_inmuebles.html",
        token=token, conjuntos=conjuntos, conjunto=conjunto,
        inmuebles=inmuebles, cid=cid,
        op_filtro=op_filtro, estado_filtro=estado_filtro,
        tipo_filtro=tipo_filtro, etapa_filtro=etapa_filtro,
        cont=cont, cont_v2=cont_v2,
        bienv_funnel=bienv_funnel,
        slot_phone_map=slot_phone_map,
    )


# =============================================================================
# Panel v2 · Difusiones (broadcast de templates WhatsApp)
# =============================================================================

def _difusiones_where(args):
    """Construye el WHERE + params del filtro de destinatarios para difusiones.

    args es un dict (request.args). Devuelve (sql_where, params_tuple).
    Centralizado acá para que /v2/difusiones y /v2/difusiones/preview
    usen la misma lógica.
    """
    where = ["1=1"]
    params = []

    conj = (args.get("conjunto") or "").strip()
    if conj.isdigit():
        where.append("i.conjunto_id = %s")
        params.append(int(conj))

    op = (args.get("operacion") or "").strip().lower()
    if op in ("venta", "arriendo"):
        where.append("i.operacion = %s")
        params.append(op)

    estado = (args.get("estado") or "activo").strip().lower()
    if estado == "activo":
        where.append("i.activo = TRUE")
    elif estado == "inactivo":
        where.append("i.activo = FALSE")
    # "todos" → sin filtro

    etapa = (args.get("etapa") or "").strip().lower()
    if etapa == "sin_bienvenida":
        where.append("i.bienvenida_at IS NULL")
    elif etapa == "con_bienvenida":
        where.append("i.bienvenida_at IS NOT NULL AND i.ofrecer_petra_at IS NULL")
    elif etapa == "con_inmob":
        where.append("i.ofrecer_petra_at IS NOT NULL AND i.ofrecer_credito_at IS NULL")
    elif etapa == "con_credito":
        where.append("i.ofrecer_credito_at IS NOT NULL")

    dias_raw = (args.get("dias") or "").strip()
    if dias_raw.isdigit():
        d = int(dias_raw)
        # Días desde la etapa más reciente del inmueble (el max de los
        # timestamps). Si no tiene ninguna etapa, se filtra como "0 días"
        # (lo cual siempre pasa si el usuario puso un valor > 0).
        where.append(
            "COALESCE(GREATEST("
            "  COALESCE(i.bienvenida_at, 'epoch'::timestamptz),"
            "  COALESCE(i.ofrecer_petra_at, 'epoch'::timestamptz),"
            "  COALESCE(i.ofrecer_credito_at, 'epoch'::timestamptz)"
            "), 'epoch'::timestamptz) < NOW() - make_interval(days => %s)"
        )
        params.append(d)

    celular = (args.get("celular") or "si").strip().lower()
    if celular == "si":
        where.append("i.propietario_telefono IS NOT NULL "
                     "AND length(regexp_replace(i.propietario_telefono, '\\D', '', 'g')) >= 10")

    return (" AND ".join(where), tuple(params))


# Templates WhatsApp disponibles para difusiones.
#
# Mientras no hay integración viva con Meta Cloud API (envío real + fetch de
# templates aprobados), esta lista hardcodea los 3 templates que vamos a
# someter a Meta. Status "mocked" = todavía no enviamos a aprobación;
# cuando aprueben, cambia a "approved" y se puede usar en envíos reales.
#
# Cada variable declara su origen (source) que apunta a un campo del dict
# de inmueble (los que vienen de inmuebles_visitante + enriquecidos).
PETRA_TEMPLATES = [
    {
        "name": "bienvenida_petra",
        "display": "Bienvenida Petra",
        "category": "MARKETING",
        "price_usd": 0.015,
        "status": "mocked",
        "tipo": "botones",  # botones + header + footer
        "header": {
            "type": "video",
            "url": "/static/images/propietarios/bienvenida.mp4",
            "label": "Video bienvenida Petra (1 min)",
        },
        "body": (
            "Hola 👋\n\n"
            "El conjunto *{{1}}* instaló *Petra* para ayudar a los "
            "propietarios a vender y arrendar más rápido.\n\n"
            "Tu {{2}} ya está publicado en nuestro catálogo. "
            "Si faltan datos o querés corregir algo, respondé este "
            "mensaje.\n\n"
            "En el video de 1 min te cuento cómo funciona 👆"
        ),
        "variables": [
            {"id": "1", "label": "Conjunto", "source": "conjunto_nombre", "ejemplo": "Mitika PH"},
            {"id": "2", "label": "Tipo inmueble", "source": "tipo", "ejemplo": "apartamento"},
        ],
        "footer": "Responde SALIR para quitar la publicación de tu inmueble.",
        "botones": [
            {
                "type": "URL",
                "label": "📋 Ver mi publicación",
                "value": "https://wa.me/573001278631?text={{1}}",
                "ejemplo": "Estoy en el edificio Mitika PH en Bogotá. Cod: 0001",
                "source": "wa_catalogo_conjunto",
            },
        ],
        "recomendacion": "Día 0 del pipeline — se envía apenas cargamos el inmueble al catálogo.",
    },
    {
        "name": "notificacion_publicacion_petra",
        "display": "Notificación de publicación",
        "category": "UTILITY",
        "price_usd": 0.00024,
        "status": "mocked",
        "header": {
            "type": "video",
            "url": "/static/images/propietarios/bienvenida.mp4",
            "label": "Video bienvenida Petra (1 min)",
        },
        "body": (
            "Hola 👋\n\n"
            "Te notificamos que la administración de *{{1}}* instaló "
            "*Petra* para ayudar con la venta y arriendo de inmuebles del conjunto.\n\n"
            "Tu apto *{{2}}* fue incluido en el catálogo con los datos "
            "que la administración nos compartió.\n\n"
            "Podés ver cómo aparece tu publicación acá:\n{{3}}\n\n"
            "Si NO deseas aparecer en Petra, respondé SALIR y lo removemos de inmediato.\n\n"
            "— Petra Inmobiliaria"
        ),
        "variables": [
            {"id": "1", "label": "Conjunto", "source": "conjunto_nombre", "ejemplo": "Mitika PH"},
            {"id": "2", "label": "Código apto", "source": "codigo", "ejemplo": "P0119"},
            {"id": "3", "label": "URL publicación", "source": "url_publicacion", "ejemplo": "https://petra.co/p/P0119"},
        ],
        "recomendacion": "Primer contacto: cuando cargamos el inmueble y el anunciante aún no sabe que está en Petra.",
    },
    {
        "name": "ofrecer_inmobiliaria_petra",
        "display": "Ofrecer servicio inmobiliario",
        "category": "MARKETING",
        "price_usd": 0.015,
        "status": "mocked",
        "header": {
            "type": "image",
            "url": "/static/images/propietarios/venta.webp",
            "label": "Imagen ofrecer venta",
        },
        "body": (
            "Hola {{1}} 👋\n\n"
            "Vi que querés vender tu {{2}} en *{{3}}*.\n\n"
            "La mayoría de propietarios tardan meses en el proceso. En *Petra* "
            "trabajamos con una inmobiliaria aliada con comisión del 1.5% "
            "(vs 3% del mercado) y publicación en los principales portales.\n\n"
            "¿Te comparto los detalles?\n\n"
            "_Responde SALIR si no deseas más mensajes._"
        ),
        "variables": [
            {"id": "1", "label": "Nombre propietario", "source": "propietario_nombre", "ejemplo": "María"},
            {"id": "2", "label": "Tipo inmueble", "source": "tipo", "ejemplo": "apartamento"},
            {"id": "3", "label": "Conjunto", "source": "conjunto_nombre", "ejemplo": "Mitika PH"},
        ],
        "recomendacion": "Segundo paso: solo a propietarios que ya recibieron la notificación de publicación y respondieron (lead cálido).",
    },
    {
        "name": "pedir_datos_petra",
        "display": "Pedir datos al propietario",
        "category": "UTILITY",
        "price_usd": 0.00024,
        "status": "mocked",
        "header": None,
        "body": (
            "Hola {{1}} 👋\n\n"
            "Soy Fabricio de *Petra*. Necesito confirmar algunos datos "
            "de tu {{2}} para poder publicarlo.\n\n"
            "¿Me podés compartir el valor del *arriendo/venta* y los *m²* "
            "del inmueble?\n\n"
            "_Responde SALIR si no deseas recibir más mensajes._"
        ),
        "variables": [
            {"id": "1", "label": "Nombre propietario", "source": "propietario_nombre", "ejemplo": "María"},
            {"id": "2", "label": "Tipo inmueble", "source": "tipo", "ejemplo": "apartamento"},
        ],
        "recomendacion": "Se envía automáticamente al apretar 'Confirmar datos' en el tab Bienvenida.",
    },
    {
        "name": "ofrecer_credito_petra",
        "display": "Ofrecer aliado de crédito",
        "category": "MARKETING",
        "price_usd": 0.015,
        "status": "mocked",
        "header": {
            "type": "image",
            "url": "/static/images/propietarios/credito.webp",
            "label": "Imagen ofrecer crédito",
        },
        "body": (
            "Hola {{1}} 👋\n\n"
            "Muchos compradores de inmuebles en *{{2}}* necesitan crédito "
            "hipotecario para cerrar.\n\n"
            "Trabajamos con un aliado que pre-aprueba crédito en 48h, lo que "
            "aumenta las probabilidades de que tu apto se venda rápido.\n\n"
            "¿Querés que te mande info?\n\n"
            "_Responde SALIR si no deseas más mensajes._"
        ),
        "variables": [
            {"id": "1", "label": "Nombre propietario", "source": "propietario_nombre", "ejemplo": "María"},
            {"id": "2", "label": "Conjunto", "source": "conjunto_nombre", "ejemplo": "Mitika PH"},
        ],
        "recomendacion": "Tercer paso: solo a propietarios que ya aceptaron el servicio inmobiliario.",
    },
]

# Autores posibles de una difusión. En el futuro esto puede leerse de la
# tabla de usuarios del panel; por ahora hardcode de los roles conocidos.
DIFUSION_AUTORES = [
    {"id": "fabricio", "label": "Fabricio (admin)"},
    {"id": "sebastian", "label": "Sebastián"},
    {"id": "petra",     "label": "Petra (equipo)"},
]


def _templates_borrados_por_usuario(conn):
    """Lee los nombres de templates que el usuario borró manualmente
    desde la UI, para que el seeder no los re-cree."""
    try:
        row = conn.execute(
            "SELECT valor FROM meta WHERE clave = 'templates_blacklist'"
        ).fetchone()
        if not row or not row[0]:
            return set()
        import json as _json
        data = _json.loads(row[0])
        if isinstance(data, list):
            return set(data)
    except Exception:
        pass
    return set()


def _seed_templates_nuevos():
    """Upserteá los templates de PETRA_TEMPLATES que todavía no existen en
    DB (ON CONFLICT DO NOTHING). Idempotente — inserta sólo los nuevos."""
    import json as _json
    import logging as _lg
    _log = _lg.getLogger(__name__)
    try:
        with _db._conexion_directa(timeout=10) as conn:
            blacklist = _templates_borrados_por_usuario(conn)
            insertados = 0
            for t in PETRA_TEMPLATES:
                if t["name"] in blacklist:
                    continue
                tipo = t.get("tipo") or ("botones" if t.get("botones")
                                         else ("multimedia" if t.get("header") else "texto"))
                res = conn.execute(
                    "INSERT INTO campana_templates "
                    "  (name, display, idioma, categoria, tipo, body, variables, "
                    "   header, botones, catalogo, footer, recomendacion, "
                    "   autor, status) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,"
                    "        %s,%s,%s,%s) "
                    "ON CONFLICT (name) DO NOTHING",
                    (
                        t["name"], t["display"], "es",
                        t["category"], tipo,
                        t["body"],
                        _json.dumps(t.get("variables", [])),
                        _json.dumps(t.get("header")) if t.get("header") else None,
                        _json.dumps(t.get("botones", [])),
                        None,
                        t.get("footer") or None,
                        t.get("recomendacion"),
                        "petra",
                        "draft",
                    ),
                )
                if res.rowcount:
                    insertados += res.rowcount
                    _log.info("[seed] insertado template: %s", t["name"])
            conn.commit()
            if insertados:
                _log.info("[seed] %d templates nuevos insertados.", insertados)
    except Exception:
        _log.exception("[seed] upsert templates fallo")


def _seed_templates_si_vacio():
    """Inserta los templates hardcoded en DB si la tabla está vacía.

    Idempotente — ejecuta la inserción solo cuando no hay ninguna fila.
    Se dispara en la primera visita a /v2/templates o /v2/difusiones, para
    que el usuario vea los defaults como templates reales editables en vez
    de un listado hardcoded aparte. Además, siempre pide seed de los
    que falten (para incorporar templates nuevos en deploys posteriores).
    """
    import json as _json
    import logging as _lg
    # Primero intentamos upsert de los nuevos (idempotente) — no bloqueamos
    # con doble-contexto de conexión.
    _seed_templates_nuevos()
    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute("SELECT COUNT(*) FROM campana_templates").fetchone()
            count = (row[0] if row else 0) or 0
            if count > 0:
                return
            # Insertar los defaults
            for t in PETRA_TEMPLATES:
                conn.execute(
                    "INSERT INTO campana_templates "
                    "  (name, display, idioma, categoria, tipo, body, variables, "
                    "   header, botones, catalogo, recomendacion, autor, status) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s,%s) "
                    "ON CONFLICT (name) DO NOTHING",
                    (
                        t["name"], t["display"], "es",
                        t["category"], "multimedia" if t.get("header") else "texto",
                        t["body"],
                        _json.dumps(t.get("variables", [])),
                        _json.dumps(t.get("header")) if t.get("header") else None,
                        _json.dumps([]),
                        None,
                        t.get("recomendacion"),
                        "petra",
                        "draft",  # arrancan en draft; el usuario los somete a Meta cuando quiera
                    ),
                )
            _lg.getLogger(__name__).info("[seed] campana_templates seeded con %d defaults", len(PETRA_TEMPLATES))
    except Exception:
        _lg.getLogger(__name__).exception("[seed] campana_templates fallo")


def _templates_para_campanas():
    """Devuelve la lista de templates que Campañas puede ofrecer.

    Siempre lee de la tabla campana_templates. Al arrancar auto-siembra los
    3 defaults si está vacía (via _seed_templates_si_vacio). Expone al template
    el precio_usd derivado de la categoría.
    """
    _seed_templates_si_vacio()
    try:
        with _db._conexion_directa(timeout=10) as conn:
            rows = _rows(conn,
                "SELECT id, name, display, idioma, categoria, tipo, status, "
                "       body, variables, header, botones, catalogo, "
                "       recomendacion, autor "
                "  FROM campana_templates "
                " WHERE status IN ('draft','aprobado') "
                " ORDER BY "
                "   CASE status WHEN 'aprobado' THEN 0 ELSE 1 END, "
                "   actualizado_en DESC")
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] cargar templates para campañas")
        rows = []

    result = []
    for r in rows:
        cat = r.get("categoria") or "MARKETING"
        result.append({
            "id": r.get("id"),
            "name": r.get("name") or "",
            "display": r.get("display") or "",
            "category": cat,
            "price_usd": _precio_por_categoria(cat),
            "status": r.get("status") or "draft",
            "body": r.get("body") or "",
            "variables": r.get("variables") or [],
            "header": r.get("header"),
            "recomendacion": r.get("recomendacion") or "",
        })
    return result


@petra_panel_bp.get("/v2/difusiones")
def panel_v2_difusiones():
    """Panel v2: página de Difusiones (envíos masivos de templates WhatsApp)."""
    _check_token()
    token = (request.args.get("token") or "").strip()

    conjuntos = []
    try:
        with _db._conexion_directa(timeout=10) as conn:
            conjuntos = _rows(conn,
                "SELECT id, codigo, nombre, ciudad "
                "  FROM conjuntos_visitante "
                " ORDER BY nombre")
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] difusiones query fallo")

    templates = _templates_para_campanas()

    return render_template(
        "petra_panel_v2_difusiones.html",
        token=token, conjuntos=conjuntos, templates=templates,
        autores=DIFUSION_AUTORES,
    )


@petra_panel_bp.get("/v2/difusiones/listado")
def panel_v2_difusiones_listado():
    """Lista completa de destinatarios del segmento (paso 3: review).

    Devuelve hasta 500 filas con id, código, etiqueta legible y teléfono
    enmascarado. Si count > 500 paginamos (cursor por id).
    """
    _check_token()
    from flask import jsonify

    where_sql, params = _difusiones_where(request.args)
    cursor_raw = (request.args.get("cursor") or "").strip()
    LIMIT = 100

    extra_cursor = ""
    cursor_params = []
    if cursor_raw.isdigit():
        extra_cursor = " AND i.id < %s"
        cursor_params = [int(cursor_raw)]

    destinatarios = []
    next_cursor = None
    try:
        with _db._conexion_directa(timeout=15) as conn:
            rows = _rows(conn,
                "SELECT i.id, i.tipo, i.nro, i.operacion, "
                "       i.propietario_telefono, c.nombre AS conjunto "
                "  FROM inmuebles_visitante i "
                "  LEFT JOIN conjuntos_visitante c ON c.id = i.conjunto_id "
                " WHERE " + where_sql + extra_cursor +
                " ORDER BY i.id DESC LIMIT %s",
                tuple(list(params) + cursor_params + [LIMIT + 1]))
            if len(rows) > LIMIT:
                next_cursor = rows[LIMIT - 1]["id"]
                rows = rows[:LIMIT]
            for r in rows:
                conj = r.get("conjunto") or "tu conjunto"
                nro = (r.get("nro") or "").strip()
                tipo = (r.get("tipo") or "inmueble").capitalize()
                ref = tipo + (f" #{nro}" if nro else "")
                code = f"P{r['id']:04d}"
                tel = (r.get("propietario_telefono") or "").strip()
                tel_digits = ''.join(c for c in tel if c.isdigit())
                tel_masked = ""
                if tel_digits:
                    tel_masked = ("·" * max(len(tel_digits) - 4, 0)) + tel_digits[-4:]
                destinatarios.append({
                    "id": r["id"],
                    "codigo": code,
                    "etiqueta": f"{ref} en {conj}",
                    "telefono_masked": tel_masked,
                    "tiene_celular": bool(tel_digits and len(tel_digits) >= 10),
                })
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] difusiones listado fallo")

    return jsonify({
        "destinatarios": destinatarios,
        "next_cursor": next_cursor,
    })


def _tmpl_by_name(name):
    """Busca un template por name (único). Primero en los hardcoded, después
    en campana_templates. Normaliza el shape para que coincida con lo que
    esperan _render_tmpl_body y los endpoints de muestra/confirmar.
    """
    name = (name or "").strip()
    for t in PETRA_TEMPLATES:
        if t["name"] == name:
            return t
    # Fallback a DB
    try:
        with _db._conexion_directa(timeout=10) as conn:
            rows = _rows(conn,
                "SELECT id, name, display, idioma, categoria, tipo, status, "
                "       body, variables, header, botones, catalogo, "
                "       footer, recomendacion "
                "  FROM campana_templates WHERE name = %s LIMIT 1",
                (name,))
            if not rows:
                return None
            r = rows[0]
            cat = r.get("categoria") or "MARKETING"
            return {
                "name": r.get("name") or "",
                "display": r.get("display") or "",
                "category": cat,
                "price_usd": _precio_por_categoria(cat),
                "status": r.get("status") or "draft",
                "body": r.get("body") or "",
                "variables": r.get("variables") or [],
                "header": r.get("header"),
                "botones": r.get("botones") or [],
                "footer": r.get("footer") or "",
                "tipo": r.get("tipo") or "texto",
                "recomendacion": r.get("recomendacion") or "",
            }
    except Exception:
        return None


def _var_value_for(inmueble, source, conjunto_nombre=""):
    """Dado un inmueble (fila SQL) y el nombre del source de una variable
    del template, devuelve el valor concreto.

    Si la fuente no existe en los datos, devuelve un fallback razonable
    (nunca string vacío — Meta rechaza templates con variables vacías).
    """
    # --- Conjunto / ubicación ---
    if source == "conjunto_nombre":
        return conjunto_nombre or inmueble.get("conjunto_nombre") or "tu conjunto"
    if source == "ciudad":
        return inmueble.get("ciudad") or inmueble.get("conjunto_ciudad") or "tu ciudad"
    if source == "barrio":
        return inmueble.get("barrio") or "—"
    if source == "direccion":
        return inmueble.get("direccion") or "—"
    if source == "estrato":
        v = inmueble.get("estrato")
        return str(v) if v not in (None, "") else "—"

    # --- Apto ---
    if source == "codigo":
        iid = inmueble.get("id")
        return f"P{iid:04d}" if isinstance(iid, int) else "P0000"
    if source == "torre":
        return inmueble.get("torre") or "—"
    if source == "piso":
        return inmueble.get("piso") or "—"
    if source == "url_publicacion":
        iid = inmueble.get("id")
        code = f"P{iid:04d}" if isinstance(iid, int) else "P0000"
        # Link a Petra Bot para que el anunciante consulte su publicación.
        return f"https://wa.me/573001278631?text=Quiero%20ver%20mi%20publicacion%20{code}"

    # --- Características del inmueble ---
    if source == "tipo":
        return (inmueble.get("tipo") or "inmueble").lower()
    if source == "operacion":
        return (inmueble.get("operacion") or "").lower() or "—"
    if source == "habitaciones":
        v = inmueble.get("habitaciones")
        return str(v) if v not in (None, "") else "—"
    if source == "banos":
        v = inmueble.get("banos")
        return str(v) if v not in (None, "") else "—"
    if source == "m2":
        v = inmueble.get("m2")
        return str(v) if v not in (None, "") else "—"
    if source == "precio":
        v = inmueble.get("precio")
        if v in (None, "", 0):
            return "—"
        try:
            return "${:,.0f}".format(float(v)).replace(",", ".")
        except (ValueError, TypeError):
            return str(v)
    if source == "parqueadero":
        v = inmueble.get("parqueadero")
        if v is True:
            return "Sí"
        if v is False:
            return "No"
        return "—"

    # --- Propietario ---
    if source == "propietario_nombre":
        return inmueble.get("propietario_nombre") or "propietario"
    if source == "propietario_telefono":
        return inmueble.get("propietario_telefono") or "—"

    # --- Petra ---
    if source == "agente_nombre":
        return inmueble.get("agente_nombre") or "Petra"
    if source == "fecha_visita":
        return inmueble.get("fecha_visita") or "—"

    return ""


def _render_tmpl_body(body, variables, inmueble, conjunto_nombre=""):
    """Reemplaza {{1}}, {{2}}, ... en body con los valores reales del inmueble."""
    out = body
    for v in variables:
        val = _var_value_for(inmueble, v.get("source", ""), conjunto_nombre)
        out = out.replace("{{" + v["id"] + "}}", str(val))
    return out


@petra_panel_bp.get("/v2/difusiones/muestra")
def panel_v2_difusiones_muestra():
    """Devuelve 3 destinatarios de ejemplo con el template renderizado
    para preview del paso 3 (datos reales, no ejemplos genéricos).
    """
    _check_token()
    from flask import jsonify

    tmpl_name = (request.args.get("template") or "").strip()
    tmpl = _tmpl_by_name(tmpl_name)
    if not tmpl:
        return jsonify({"error": "template no encontrado",
                        "count": 0, "muestras": []}), 400

    body_override = (request.args.get("body_override") or "").strip() or None
    body_para_render = body_override or tmpl["body"]

    where_sql, params = _difusiones_where(request.args)

    count = 0
    muestras = []
    sin_celular = 0
    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM inmuebles_visitante i WHERE " + where_sql,
                params,
            ).fetchone()
            count = (row[0] if row else 0) or 0

            # Cuántos del segmento no tienen celular válido (si filtro celular=todos)
            celular_filter = (request.args.get("celular") or "si").lower()
            if celular_filter == "todos":
                row2 = conn.execute(
                    "SELECT COUNT(*) FROM inmuebles_visitante i WHERE " + where_sql +
                    " AND (i.propietario_telefono IS NULL OR "
                    "      length(regexp_replace(i.propietario_telefono, '\\D', '', 'g')) < 10)",
                    params,
                ).fetchone()
                sin_celular = (row2[0] if row2 else 0) or 0

            if count:
                rows = _rows(conn,
                    "SELECT i.id, i.tipo, i.nro, i.operacion, "
                    "       i.propietario_telefono, c.nombre AS conjunto "
                    "  FROM inmuebles_visitante i "
                    "  LEFT JOIN conjuntos_visitante c ON c.id = i.conjunto_id "
                    " WHERE " + where_sql +
                    " ORDER BY random() LIMIT 3",
                    params)
                for r in rows:
                    conj = r.get("conjunto") or "tu conjunto"
                    mensaje = _render_tmpl_body(
                        body_para_render, tmpl["variables"], r, conjunto_nombre=conj)
                    nro = (r.get("nro") or "").strip()
                    tipo = (r.get("tipo") or "inmueble").capitalize()
                    ref = tipo + (f" #{nro}" if nro else "")
                    code = f"P{r['id']:04d}"
                    tel = (r.get("propietario_telefono") or "").strip()
                    tel_masked = ""
                    if tel:
                        digits = ''.join(c for c in tel if c.isdigit())
                        tel_masked = ("·" * max(len(digits) - 4, 0)) + digits[-4:] if digits else ""
                    muestras.append({
                        "etiqueta": f"{code} · {ref} en {conj}",
                        "telefono_masked": tel_masked,
                        "mensaje": mensaje,
                    })
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] difusiones muestra fallo")

    warnings = []
    if count >= 100:
        warnings.append(
            f"Volumen alto ({count} envíos): si Petra Ventas está en warm-up, "
            "arrancá con <50/día para no quemar el número.")
    if sin_celular:
        warnings.append(
            f"{sin_celular} del segmento no tiene celular válido y "
            "no recibirán el mensaje.")
    if tmpl["category"] == "MARKETING" and count >= 30:
        warnings.append(
            "Marketing en volumen alto sube el riesgo de reportes como spam. "
            "Preferí enviar solo a leads cálidos (que ya respondieron la Utility).")

    return jsonify({
        "count": count,
        "costo_total_usd": round(count * tmpl["price_usd"], 2),
        "categoria": tmpl["category"],
        "muestras": muestras,
        "warnings": warnings,
    })


# =============================================================================
# Panel v2 · Templates (editor de plantillas WhatsApp)
# =============================================================================

# Los 4 tipos que permitimos crear (match Meta Template categories).
TEMPLATE_TIPOS = [
    {
        "id": "mensaje",
        "display": "Mensaje estándar",
        "icon": "💬",
        "descripcion": "Header opcional (texto/imagen/video/PDF) + body con "
                       "variables + footer opcional + hasta 2 botones. "
                       "Usá sólo lo que necesites.",
    },
    {
        "id": "catalogo_carrusel",
        "display": "Carrusel",
        "icon": "🛒",
        "descripcion": "Hasta 10 tarjetas deslizables con el mismo tipo de "
                       "media y botones. Para catálogos y combos de ofertas.",
    },
]

# Para compatibilidad, los tipos viejos se mapean al nuevo "mensaje".
_TIPOS_LEGACY_A_MENSAJE = {"texto", "multimedia", "botones"}


def _row_to_template(row):
    """Normaliza fila de DB en dict serializable al template Jinja."""
    return {
        "id": row.get("id"),
        "name": row.get("name") or "",
        "display": row.get("display") or "",
        "idioma": row.get("idioma") or "es",
        "categoria": row.get("categoria") or "MARKETING",
        "tipo": row.get("tipo") or "texto",
        "status": row.get("status") or "draft",
        "body": row.get("body") or "",
        "variables": row.get("variables") or [],
        "header": row.get("header"),
        "footer": row.get("footer") or "",
        "botones": row.get("botones") or [],
        "catalogo": row.get("catalogo"),
        "recomendacion": row.get("recomendacion") or "",
        "rechazo_motivo": row.get("rechazo_motivo") or "",
        "autor": row.get("autor") or "",
        "creado_en": row.get("creado_en"),
        "actualizado_en": row.get("actualizado_en"),
    }


# =============================================================================
# Panel v2 · Números WhatsApp (Embedded Signup con coexistencia)
# =============================================================================
#
# El número del BOT (META_PHONE_NUMBER_ID) NUNCA aparece en esta pantalla
# ni se registra en waba_conectadas. Es operativo y se maneja por env vars.
# Esta tabla lista solo los números que el usuario conectó explícitamente
# vía Meta Embedded Signup para usarlos en Campañas de outbound.

def _autoregistrar_numero_kapso():
    """Si tenemos KAPSO_PHONE_NUMBER_ID + WABA_ID seteados y el numero
    no esta en waba_conectadas, lo auto-insertamos como provider='kapso'
    para que aparezca en el panel de Numeros."""
    kapso_phone_id = (os.environ.get("KAPSO_PHONE_NUMBER_ID") or "").strip()
    kapso_waba_id = (os.environ.get("KAPSO_WABA_ID") or "").strip()
    if not (kapso_phone_id and kapso_waba_id):
        return
    try:
        with _db._conexion_directa(timeout=5) as conn:
            exists = conn.execute(
                "SELECT 1 FROM waba_conectadas WHERE phone_number_id = %s",
                (kapso_phone_id,),
            ).fetchone()
            if exists:
                return
            # Phone E.164 se puede derivar del env opcional KAPSO_PHONE_E164;
            # si no, placeholder descriptivo.
            phone_e164 = (os.environ.get("KAPSO_PHONE_E164") or "").strip() or "+573001301331"
            display_name = (os.environ.get("KAPSO_DISPLAY_NAME") or "").strip() or "Petra"
            conn.execute(
                "INSERT INTO waba_conectadas "
                "(phone_number_id, waba_id, phone_e164, display_name, "
                " access_token, propietario, activo, es_coexistencia, "
                " provider, nota) "
                "VALUES (%s, %s, %s, %s, %s, %s, TRUE, TRUE, 'kapso', %s)",
                (kapso_phone_id, kapso_waba_id, phone_e164, display_name,
                 "kapso_managed", "Petra Inmuebles",
                 "Conectado vía Kapso BSP (coexistencia)"),
            )
    except Exception as _e:
        import logging as _lg
        _lg.getLogger(__name__).warning(
            "[panel_v2] autoregistro Kapso fallo: %s", _e)


@petra_panel_bp.get("/v2/numeros")
def panel_v2_numeros():
    """Panel v2: página de Números WhatsApp conectados vía coexistencia."""
    _check_token()
    token = (request.args.get("token") or "").strip()

    # Auto-registrar el numero Kapso si existe config y falta en la tabla.
    _autoregistrar_numero_kapso()

    numeros = []
    try:
        with _db._conexion_directa(timeout=10) as conn:
            numeros = _rows(conn,
                "SELECT id, phone_number_id, waba_id, phone_e164, display_name, "
                "       propietario, activo, es_coexistencia, conectado_en, "
                "       ultima_verificacion_at, nota, provider "
                "  FROM waba_conectadas "
                " ORDER BY conectado_en DESC")
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] numeros query fallo")

    meta_app_id = (os.environ.get("META_APP_ID") or "").strip()
    signup_config_id = (os.environ.get("META_SIGNUP_CONFIG_ID") or "").strip()
    setup_ok = bool(meta_app_id and signup_config_id)

    return render_template(
        "petra_panel_v2_numeros.html",
        token=token,
        numeros=numeros,
        meta_app_id=meta_app_id,
        signup_config_id=signup_config_id,
        setup_ok=setup_ok,
    )


@petra_panel_bp.post("/v2/numeros/callback")
def panel_v2_numeros_callback():
    """Callback del Embedded Signup de Meta.

    Recibe { code, phone_number_id, waba_id } desde el JS SDK después del
    flow de signup. Intercambia el code por un access token permanente y
    guarda el número en waba_conectadas.
    """
    _check_token()
    from flask import jsonify

    code = (request.form.get("code") or "").strip()
    phone_number_id = (request.form.get("phone_number_id") or "").strip()
    waba_id = (request.form.get("waba_id") or "").strip()
    phone_e164 = (request.form.get("phone_e164") or "").strip()
    display_name = (request.form.get("display_name") or "").strip() or "Sin nombre"
    propietario = (request.form.get("propietario") or "fabricio").strip()
    es_coexistencia = (request.form.get("es_coexistencia") or "true").strip().lower() == "true"

    if not code:
        return jsonify({"error": "falta code"}), 400

    app_id = (os.environ.get("META_APP_ID") or "").strip()
    app_secret = (os.environ.get("META_APP_SECRET") or "").strip()
    if not app_id or not app_secret:
        return jsonify({"error": "faltan env vars META_APP_ID o META_APP_SECRET"}), 500

    # Intercambiar code por access token (long-lived)
    try:
        import requests
        exch = requests.get(
            "https://graph.facebook.com/v22.0/oauth/access_token",
            params={
                "client_id": app_id,
                "client_secret": app_secret,
                "code": code,
            },
            timeout=15,
        )
        if not exch.ok:
            return jsonify({"error": "intercambio_code_fallo",
                            "detalle": exch.text[:500]}), 400
        token_data = exch.json()
        access_token = token_data.get("access_token")
        if not access_token:
            return jsonify({"error": "sin access_token en respuesta"}), 500
    except Exception as e:
        import logging as _lg
        _lg.getLogger(__name__).exception("[numeros] exchange code fallo")
        return jsonify({"error": f"exchange_error:{type(e).__name__}"}), 500

    # Diagnóstico del token: muestra qué scopes tiene y qué user/business
    # autorizó la app. Vital si el descubrimiento de WABAs falla.
    try:
        import requests
        dbg = requests.get(
            "https://graph.facebook.com/v22.0/debug_token",
            params={
                "input_token": access_token,
                # Para debug_token el access_token tiene que ser APP token.
                # Usamos "app_id|app_secret" como access_token (app access token).
                "access_token": f"{app_id}|{(os.environ.get('META_APP_SECRET') or '').strip()}",
            },
            timeout=10,
        )
        import logging as _lg
        _lg.getLogger(__name__).info("[numeros] debug_token: %s", str(dbg.json())[:1500])
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[numeros] debug_token fallo (no crítico)")

    # Si no vino phone/waba del postMessage, descubrir vía Graph API.
    # Para Coexistence los assets pueden venir como "shared" en vez de
    # "owned" si el usuario conectó un número que no es "dueño" directo
    # del business — por eso pedimos los dos.
    discovered = None
    if not phone_number_id or not waba_id:
        try:
            import requests
            r = requests.get(
                "https://graph.facebook.com/v22.0/me",
                params={
                    "fields": (
                        "businesses{"
                        "owned_whatsapp_business_accounts{"
                        "id,name,phone_numbers{id,display_phone_number,verified_name}"
                        "},"
                        "client_whatsapp_business_accounts{"
                        "id,name,phone_numbers{id,display_phone_number,verified_name}"
                        "}"
                        "}"
                    ),
                    "access_token": access_token,
                },
                timeout=15,
            )
            discovered = r.json()
            import logging as _lg
            _lg.getLogger(__name__).info("[numeros] descubrimiento WABAs: %s",
                                         str(discovered)[:2000])
            # Si tenemos UNA sola WABA con UN solo número, auto-usar.
            # Buscamos en ambas listas: owned + client.
            try:
                biz = (discovered.get("businesses") or {}).get("data") or []
                for b in biz:
                    for lista_key in ("owned_whatsapp_business_accounts",
                                      "client_whatsapp_business_accounts"):
                        wabas = (b.get(lista_key) or {}).get("data") or []
                        for w in wabas:
                            phones = (w.get("phone_numbers") or {}).get("data") or []
                            for p in phones:
                                if not waba_id:
                                    waba_id = w.get("id")
                                if not phone_number_id:
                                    phone_number_id = p.get("id")
                                    phone_e164 = p.get("display_phone_number") or phone_e164
                                    display_name = p.get("verified_name") or display_name
                                if waba_id and phone_number_id:
                                    break
                            if waba_id and phone_number_id:
                                break
                        if waba_id and phone_number_id:
                            break
                    if waba_id and phone_number_id:
                        break
            except Exception:
                pass
        except Exception:
            import logging as _lg
            _lg.getLogger(__name__).exception("[numeros] descubrimiento fallo")

    if not phone_number_id or not waba_id:
        return jsonify({
            "error": "no se pudo determinar phone_number_id/waba_id",
            "code_exchange_ok": True,
            "discovered": discovered,
        }), 400

    # Guardar en DB
    try:
        with _db._conexion_directa(timeout=10) as conn:
            conn.execute(
                "INSERT INTO waba_conectadas "
                "  (phone_number_id, waba_id, phone_e164, display_name, "
                "   access_token, propietario, es_coexistencia) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (phone_number_id) DO UPDATE SET "
                "   access_token = EXCLUDED.access_token, "
                "   display_name = EXCLUDED.display_name, "
                "   activo = TRUE, "
                "   ultima_verificacion_at = NOW()",
                (phone_number_id, waba_id, phone_e164, display_name,
                 access_token, propietario, es_coexistencia),
            )
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[numeros] guardar en DB fallo")
        return jsonify({"error": "db_error"}), 500

    return jsonify({
        "ok": True,
        "phone_number_id": phone_number_id,
        "waba_id": waba_id,
        "auto_descubierto": bool(discovered),
    })


@petra_panel_bp.post("/v2/numeros/<int:nid>/renombrar")
def panel_v2_numeros_renombrar(nid):
    """Cambia el display_name de un número conectado."""
    _check_token()
    from flask import jsonify
    nuevo = (request.form.get("display_name") or "").strip()
    if not nuevo:
        return jsonify({"error": "nombre vacio"}), 400
    try:
        with _db._conexion_directa(timeout=10) as conn:
            conn.execute(
                "UPDATE waba_conectadas SET display_name = %s WHERE id = %s",
                (nuevo, nid))
            return jsonify({"ok": True})
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[numeros] renombrar fallo")
        return jsonify({"error": "db_error"}), 500


@petra_panel_bp.post("/v2/numeros/<int:nid>/eliminar")
def panel_v2_numeros_eliminar(nid):
    """Desconecta (elimina de DB) un número. No afecta Meta."""
    _check_token()
    from flask import jsonify
    try:
        with _db._conexion_directa(timeout=10) as conn:
            conn.execute("DELETE FROM waba_conectadas WHERE id = %s", (nid,))
            return jsonify({"ok": True})
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[numeros] eliminar fallo")
        return jsonify({"error": "db_error"}), 500


@petra_panel_bp.post("/v2/numeros/kapso/sincronizar")
def panel_v2_numeros_kapso_sincronizar():
    """Trae los numeros conectados en Kapso y los inserta en waba_conectadas
    si no estan ya. Usa la API de Kapso /meta/whatsapp/<version>/<WABA>/
    phone_numbers para listarlos.

    Devuelve: encontrados, nuevos, existentes, errores.
    """
    from flask import jsonify
    from app import petra_kapso as _kapso_mod
    import logging as _lg
    import requests as _rq

    _check_token()

    k_base, k_api_key, _k_phone, k_version = _kapso_mod._config()
    waba_id = (_kapso_mod._waba_id_activo()
               or (os.environ.get("KAPSO_WABA_ID") or "").strip())
    if not (k_api_key and waba_id):
        return jsonify({"error": "kapso_no_configurado"}), 500

    url = f"{k_base}/{k_version}/{waba_id}/phone_numbers"
    try:
        r = _rq.get(url, headers={"X-API-Key": k_api_key}, timeout=20)
    except Exception as e:
        _lg.getLogger(__name__).exception("[kapso sync] GET fallo")
        return jsonify({"error": f"red:{type(e).__name__}", "detalle": str(e)}), 502

    if not r.ok:
        try:
            eb = r.json()
        except Exception:
            eb = {"raw": r.text[:300]}
        _lg.getLogger(__name__).error(
            "[kapso sync] GET %s status=%s body=%s", url, r.status_code, eb)
        return jsonify({"error": "kapso_api_error",
                        "status": r.status_code, "detalle": eb}), 502

    data = (r.json() or {}).get("data") or []
    encontrados = len(data)
    nuevos = 0
    existentes = 0
    errores = []

    try:
        with _db._conexion_directa(timeout=10) as conn:
            for num in data:
                pnid = str(num.get("id") or "").strip()
                if not pnid:
                    continue
                phone_e164 = num.get("display_phone_number") or ""
                phone_e164 = ("+" + phone_e164.replace(" ", "").replace("+", "")) \
                             if phone_e164 and not phone_e164.startswith("+") \
                             else phone_e164
                display_name = (num.get("verified_name") or
                                num.get("display_phone_number") or
                                "Número Kapso")
                # ¿Ya existe?
                existe = conn.execute(
                    "SELECT id FROM waba_conectadas WHERE phone_number_id = %s",
                    (pnid,),
                ).fetchone()
                if existe:
                    existentes += 1
                    continue
                try:
                    conn.execute(
                        "INSERT INTO waba_conectadas "
                        "(phone_number_id, waba_id, phone_e164, display_name, "
                        " access_token, propietario, activo, es_coexistencia, "
                        " provider, nota) "
                        "VALUES (%s, %s, %s, %s, %s, %s, TRUE, TRUE, 'kapso', %s)",
                        (pnid, waba_id, phone_e164, display_name,
                         "kapso_managed", "Petra Inmuebles",
                         "Sincronizado desde Kapso"),
                    )
                    nuevos += 1
                except Exception as e:
                    errores.append({"phone_number_id": pnid, "error": str(e)[:200]})
    except Exception as e:
        _lg.getLogger(__name__).exception("[kapso sync] DB error")
        return jsonify({"error": "db_error", "detalle": str(e)}), 500

    return jsonify({
        "ok": True,
        "encontrados": encontrados,
        "nuevos": nuevos,
        "existentes": existentes,
        "errores": errores,
    })


# Asignación default slot → template_name para la pestaña Activados.
# Se siembra una sola vez (si la tabla template_slots está vacía) para
# arrancar con los 3 templates que teníamos hardcoded.
_SLOTS_DEFAULT = {
    "bienvenida":      "bienvenida_anunciante",
    "confirmar_datos": "pedir_datos_petra",
    "servicio":        "ofrecer_inmobiliaria_petra",
    "credito":         "ofrecer_credito_petra",
}

# Mapeo slot del pipeline (oferta_servicio/oferta_credito) → slot de la
# tabla template_slots que maneja la UI Activados.
_PIPELINE_TO_ACTIVADOS_SLOT = {
    "bienvenida":      "bienvenida",
    "confirmar_datos": "confirmar_datos",
    "oferta_servicio": "servicio",
    "oferta_credito":  "credito",
}


def _seed_slots_si_vacio():
    """Asegura que todos los slots default existan en template_slots.
    Es idempotente: ON CONFLICT DO NOTHING no pisa el valor que el admin
    haya elegido en Activados. Sólo agrega slots nuevos (ej. confirmar_datos)
    que todavía no estaban en DB.

    También asegura que exista la columna phone_number_id (teléfono desde
    el cual se envía cada slot — null = no se envía via API). Default
    `confirmar_datos`=NULL; el resto queda null también y el admin asigna
    desde la UI (o se auto-rellena desde KAPSO_PHONE_NUMBER_ID la primera
    vez que corre el seed y la columna recién nace).
    """
    import logging as _lg
    try:
        with _db._conexion_directa(timeout=10) as conn:
            conn.execute(
                "ALTER TABLE template_slots "
                "  ADD COLUMN IF NOT EXISTS phone_number_id TEXT"
            )
            for slot, name in _SLOTS_DEFAULT.items():
                conn.execute(
                    "INSERT INTO template_slots (slot, template_name, actualizado_por) "
                    "VALUES (%s, %s, %s) ON CONFLICT (slot) DO NOTHING",
                    (slot, name, "petra"),
                )
            # Backfill: SOLO LA PRIMERA VEZ (controlada por una fila en
            # `meta`) rellenamos los slots no-confirmar_datos con
            # KAPSO_PHONE_NUMBER_ID, para preservar el comportamiento
            # histórico (pipeline mandaba desde el bot). Después queda
            # 100% a merced del admin desde la UI — si pone "Ninguno",
            # no lo volvemos a pisar en el próximo request.
            default_phone = (os.environ.get("KAPSO_PHONE_NUMBER_ID") or "").strip()
            if default_phone:
                flag = conn.execute(
                    "SELECT valor FROM meta WHERE clave = 'tplslots_phone_backfilled'"
                ).fetchone()
                if not flag:
                    conn.execute(
                        "UPDATE template_slots SET phone_number_id = %s "
                        " WHERE phone_number_id IS NULL "
                        "   AND slot <> 'confirmar_datos'",
                        (default_phone,),
                    )
                    conn.execute(
                        "INSERT INTO meta (clave, valor) VALUES "
                        "  ('tplslots_phone_backfilled', NOW()::text) "
                        "ON CONFLICT (clave) DO NOTHING"
                    )
            conn.commit()
    except Exception:
        _lg.getLogger(__name__).exception("[seed] template_slots fallo")


def _leer_slots():
    """Devuelve {slot: template_name} para los 3 slots de Activados."""
    out = dict(_SLOTS_DEFAULT)  # fallback si la DB falla
    try:
        with _db._conexion_directa(timeout=10) as conn:
            cur = conn.execute("SELECT slot, template_name FROM template_slots")
            for slot, name in cur.fetchall():
                out[slot] = name
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[slots] leer fallo")
    return out


def _leer_slots_full():
    """Devuelve {slot: {template_name, phone_number_id}} para Activados.
    Usado por el dropdown de "Teléfono de envío" y por el pipeline."""
    out = {s: {"template_name": n, "phone_number_id": None}
           for s, n in _SLOTS_DEFAULT.items()}
    try:
        with _db._conexion_directa(timeout=10) as conn:
            cur = conn.execute(
                "SELECT slot, template_name, phone_number_id FROM template_slots"
            )
            for slot, name, phone_id in cur.fetchall():
                out[slot] = {
                    "template_name": name,
                    "phone_number_id": (phone_id or None),
                }
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[slots] leer_full fallo")
    return out


@petra_panel_bp.get("/v2/templates")
def panel_v2_templates():
    """Panel v2: página de Templates (editor de plantillas WhatsApp)."""
    _check_token()
    token = (request.args.get("token") or "").strip()

    # Primera visita: sembrar los 3 defaults si la tabla está vacía.
    _seed_templates_si_vacio()
    _seed_slots_si_vacio()

    # Sincronizar el status local con lo que Meta dice. Esto corrige los
    # casos donde un template quedó en 'pendiente' local pero Meta ya lo
    # aprobó/rechazó. Cache de 5 min vía _meta_fetch_templates(force=False).
    try:
        _sync_status_templates_desde_meta()
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).warning(
            "[panel_v2] sync status desde Meta fallo (no crítico)",
            exc_info=True)

    templates_db = []
    try:
        with _db._conexion_directa(timeout=10) as conn:
            templates_db = _rows(conn,
                "SELECT id, name, display, idioma, categoria, tipo, status, "
                "       body, variables, header, botones, catalogo, "
                "       footer, recomendacion, rechazo_motivo, autor, "
                "       creado_en, actualizado_en "
                "  FROM campana_templates "
                " ORDER BY actualizado_en DESC")
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] templates query fallo")

    templates = [_row_to_template(r) for r in templates_db]
    slots = _leer_slots()

    # Nombres de templates ya aprobados por Meta (para ocultar borradores
    # duplicados). Cache de 5 min; si falla, lista vacia.
    meta_approved_names = set()
    try:
        meta_list, _err = _meta_fetch_templates(force=False)
        if meta_list:
            meta_approved_names = {
                (t.get("name") or "").strip()
                for t in meta_list
                if (t.get("status") or "").upper() == "APPROVED"
            }
    except Exception:
        pass

    return render_template(
        "petra_panel_v2_templates.html",
        token=token,
        templates=templates,
        tipos=TEMPLATE_TIPOS,
        autores=DIFUSION_AUTORES,
        slots=slots,
        meta_approved_names=meta_approved_names,
    )


def _sync_status_templates_desde_meta():
    """Lee la lista de templates de Meta (via _meta_fetch_templates, cache
    5min) y actualiza el status local en campana_templates para que
    aparezcan como aprobado/rechazado en el panel sin pedírselo al user.

    Mapea:
      APPROVED → aprobado
      REJECTED → rechazado
      PENDING  → pendiente

    Templates locales que estaban aprobado/pendiente/rechazado y YA NO
    aparecen en Meta (user los borró) vuelven a 'draft'.
    """
    meta_list, _err = _meta_fetch_templates(force=False)
    if not meta_list:
        return
    meta_by_name = {}
    for t in meta_list:
        name = (t.get("name") or "").strip()
        st = (t.get("status") or "").upper()
        if not name or not st:
            continue
        # Nos quedamos con el status más "avanzado" si hay varios idiomas.
        # Prioridad: APPROVED > REJECTED > PENDING.
        prev = meta_by_name.get(name)
        if prev is None or _prio_status(st) > _prio_status(prev):
            meta_by_name[name] = st
    mapping = {"APPROVED": "aprobado", "REJECTED": "rechazado",
               "PENDING": "pendiente"}
    try:
        with _db._conexion_directa(timeout=10) as conn:
            # 1) Actualiza los que SÍ están en Meta.
            cambios = 0
            if meta_by_name:
                rows = _rows(conn,
                    "SELECT name, status FROM campana_templates "
                    " WHERE name = ANY(%s)",
                    (list(meta_by_name.keys()),))
                for r in rows:
                    nm = r.get("name") or ""
                    st_local = (r.get("status") or "").lower()
                    st_meta = mapping.get(meta_by_name.get(nm, ""))
                    if st_meta and st_local != st_meta:
                        conn.execute(
                            "UPDATE campana_templates "
                            "   SET status = %s, actualizado_en = NOW() "
                            " WHERE name = %s AND status IS DISTINCT FROM %s",
                            (st_meta, nm, st_meta),
                        )
                        cambios += 1

            # 2) Resetea a 'draft' los que estaban con status "de Meta"
            #    (aprobado/pendiente/rechazado) y ya no aparecen en la
            #    lista de Meta — significa que el user los borró allá.
            #    Guardia: solo si meta_list no está vacío (para no bajar
            #    todo a draft por un error temporal de la API).
            nombres_en_meta = list(meta_by_name.keys()) or [""]
            r2 = conn.execute(
                "UPDATE campana_templates "
                "   SET status = 'draft', actualizado_en = NOW() "
                " WHERE status IN ('aprobado','pendiente','rechazado') "
                "   AND NOT (name = ANY(%s))",
                (nombres_en_meta,),
            )
            huerfanos = r2.rowcount if r2 else 0
            if cambios or huerfanos:
                conn.commit()
                import logging as _lg
                _lg.getLogger(__name__).info(
                    "[sync_meta] actualizados=%d huerfanos→draft=%d",
                    cambios, huerfanos)
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[sync_meta] fallo UPDATE")


def _prio_status(st):
    return {"APPROVED": 3, "REJECTED": 2, "PENDING": 1}.get(
        (st or "").upper(), 0)


@petra_panel_bp.post("/v2/activados/<slot>")
def panel_v2_activados_set(slot):
    """Cambia qué template está asignado a un slot de Activados.

    Body (form): template_name = nombre interno (unique en campana_templates).
    Valida que el template exista localmente antes de guardar.
    """
    _check_token()
    from flask import jsonify

    slot = (slot or "").strip().lower()
    if slot not in _SLOTS_DEFAULT:
        return jsonify({"error": "slot_invalido",
                        "permitidos": list(_SLOTS_DEFAULT.keys())}), 400

    tmpl_name = (request.form.get("template_name") or "").strip()
    if not tmpl_name:
        return jsonify({"error": "falta template_name"}), 400

    try:
        with _db._conexion_directa(timeout=10) as conn:
            # Aceptamos cualquier nombre: puede ser un template aprobado en Meta
            # aunque no tenga borrador local. El runner valida al disparar.
            conn.execute(
                "INSERT INTO template_slots (slot, template_name, actualizado_por) "
                "VALUES (%s, %s, %s) "
                "ON CONFLICT (slot) DO UPDATE SET "
                "   template_name = EXCLUDED.template_name, "
                "   actualizado_en = NOW(), "
                "   actualizado_por = EXCLUDED.actualizado_por",
                (slot, tmpl_name, "fabricio"),
            )
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[activados] set fallo")
        return jsonify({"error": "db_error"}), 500

    return jsonify({"ok": True, "slot": slot, "template_name": tmpl_name})


@petra_panel_bp.get("/v2/activados/telefonos")
def panel_v2_activados_telefonos():
    """Lista los números de WhatsApp conectados en Kapso + el número
    actualmente asignado a cada slot de Activados.

    Response:
      {
        "numeros": [{"id": "1386371191233822",
                     "display_phone_number": "+57 300 127 8631",
                     "nombre": "Petra Bot"}, ...],
        "slots": {"bienvenida": "1386371191233822",
                  "confirmar_datos": null,
                  "servicio": "1386371191233822",
                  "credito":  "1386371191233822"},
      }
    """
    _check_token()
    from flask import jsonify
    import requests as _rq

    # 1. Números disponibles en Kapso.
    numeros = []
    api_key = (os.environ.get("KAPSO_API_KEY") or "").strip()
    platform = (os.environ.get("KAPSO_PLATFORM_URL")
                or "https://api.kapso.ai/platform/v1").rstrip("/")
    if api_key:
        try:
            r = _rq.get(f"{platform}/whatsapp/phone_numbers",
                        headers={"X-API-Key": api_key}, timeout=10)
            if r.status_code == 200:
                for n in (r.json() or {}).get("data") or []:
                    numeros.append({
                        "id": str(n.get("phone_number_id") or n.get("id") or ""),
                        "display_phone_number": n.get("display_phone_number") or "",
                        "nombre": n.get("verified_name") or n.get("name") or "",
                    })
            else:
                import logging as _lg
                _lg.getLogger(__name__).warning(
                    "[activados telefonos] Kapso %s %s", r.status_code, r.text[:200])
        except Exception:
            import logging as _lg
            _lg.getLogger(__name__).exception("[activados telefonos] fetch fallo")

    # 2. Asignaciones actuales por slot.
    slots_full = _leer_slots_full()
    slots_phone = {s: (cfg.get("phone_number_id") or None)
                   for s, cfg in slots_full.items()}
    return jsonify({"numeros": numeros, "slots": slots_phone})


@petra_panel_bp.post("/v2/activados/<slot>/telefono")
def panel_v2_activados_set_telefono(slot):
    """Cambia el teléfono de envío asignado a un slot.

    Body (form): phone_number_id = '' / 'ninguno' → NULL (no se envía).
                 Un phone_id → guarda.
    """
    _check_token()
    from flask import jsonify
    slot = (slot or "").strip().lower()
    if slot not in _SLOTS_DEFAULT:
        return jsonify({"error": "slot_invalido"}), 400
    raw = (request.form.get("phone_number_id") or "").strip()
    phone_id = None if raw in ("", "ninguno", "none", "null") else raw
    try:
        with _db._conexion_directa(timeout=10) as conn:
            conn.execute(
                "INSERT INTO template_slots "
                "  (slot, template_name, phone_number_id, actualizado_por) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (slot) DO UPDATE SET "
                "   phone_number_id = EXCLUDED.phone_number_id, "
                "   actualizado_en = NOW(), "
                "   actualizado_por = EXCLUDED.actualizado_por",
                (slot, _SLOTS_DEFAULT[slot], phone_id, "fabricio"),
            )
            conn.commit()
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[activados telefono] set fallo")
        return jsonify({"error": "db_error"}), 500
    return jsonify({"ok": True, "slot": slot, "phone_number_id": phone_id})


@petra_panel_bp.post("/v2/templates/crear")
def panel_v2_templates_crear():
    """Crea un nuevo template en estado draft."""
    _check_token()
    from flask import jsonify
    import json as _json

    name = (request.form.get("name") or "").strip().lower().replace(" ", "_")
    display = (request.form.get("display") or "").strip()
    idioma = (request.form.get("idioma") or "es").strip()
    categoria = (request.form.get("categoria") or "MARKETING").strip().upper()
    tipo = (request.form.get("tipo") or "texto").strip().lower()
    body = (request.form.get("body") or "").strip()
    footer = (request.form.get("footer") or "").strip()[:60]
    recomendacion = (request.form.get("recomendacion") or "").strip()
    autor = (request.form.get("autor") or "fabricio").strip().lower()

    if not name or not display or not body:
        return jsonify({"error": "name, display y body son requeridos"}), 400
    if categoria not in ("UTILITY", "MARKETING", "AUTHENTICATION"):
        return jsonify({"error": "categoría inválida"}), 400
    # Aceptamos el nuevo "mensaje" + los legacy. Si viene nuevo, lo
    # mapeamos al enum DB correcto más abajo según qué piezas tenga.
    _tipos_validos = {t["id"] for t in TEMPLATE_TIPOS} | _TIPOS_LEGACY_A_MENSAJE
    if tipo not in _tipos_validos:
        return jsonify({"error": "tipo inválido"}), 400
    if autor not in {a["id"] for a in DIFUSION_AUTORES}:
        autor = "fabricio"

    # Campos JSON opcionales
    variables_raw = request.form.get("variables") or "[]"
    try:
        variables = _json.loads(variables_raw)
        if not isinstance(variables, list):
            variables = []
    except Exception:
        variables = []

    header_raw = request.form.get("header")
    header = None
    if header_raw:
        try:
            header = _json.loads(header_raw)
        except Exception:
            header = None

    botones_raw = request.form.get("botones") or "[]"
    try:
        botones = _json.loads(botones_raw)
        if not isinstance(botones, list):
            botones = []
    except Exception:
        botones = []

    catalogo_raw = request.form.get("catalogo")
    catalogo = None
    if catalogo_raw:
        try:
            catalogo = _json.loads(catalogo_raw)
        except Exception:
            catalogo = None

    # Si viene "mensaje" (del nuevo editor unificado), derivamos el enum
    # DB a partir del contenido. Mantenemos compat con legacy enviados.
    if tipo == "mensaje":
        if botones:
            tipo = "botones"
        elif header:
            tipo = "multimedia"
        else:
            tipo = "texto"

    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "INSERT INTO campana_templates "
                "  (name, display, idioma, categoria, tipo, body, variables, "
                "   header, botones, catalogo, footer, recomendacion, autor) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,"
                "        %s,%s,%s) "
                "RETURNING id",
                (name, display, idioma, categoria, tipo, body,
                 _json.dumps(variables),
                 _json.dumps(header) if header else None,
                 _json.dumps(botones),
                 _json.dumps(catalogo) if catalogo else None,
                 footer or None,
                 recomendacion or None, autor),
            ).fetchone()
            return jsonify({"ok": True, "id": row[0]})
    except Exception as e:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] templates crear fallo")
        return jsonify({"error": "db error", "detalle": str(e)}), 500


# Precios Meta Colombia por categoría (USD por conversación 24h).
# Usados para estimar costo en Campañas. Se mantienen acá hasta que el envío
# real vía Meta devuelva el costo exacto por mensaje.
_CATEGORIA_PRECIO_USD = {
    "UTILITY": 0.00024,
    "MARKETING": 0.015,
    "AUTHENTICATION": 0.00924,
}


def _precio_por_categoria(categoria):
    return _CATEGORIA_PRECIO_USD.get((categoria or "").upper(), 0.015)


# Cache simple en memoria del fetch a Meta (TTL 5 min) para no quemar rate
# limit. Estructura: {"ts": float, "payload": dict}
_META_TEMPLATES_CACHE = {"ts": 0.0, "payload": None, "error": None}
_META_CACHE_TTL = 300  # 5 minutos


def _meta_fetch_templates_direct(waba_id):
    """Fallback a Meta Graph API directo. Requiere META_ACCESS_TOKEN con
    permiso de lectura sobre la WABA."""
    access_token = (os.environ.get("META_ACCESS_TOKEN") or "").strip()
    if not access_token:
        return [], "falta_env:META_ACCESS_TOKEN"
    gv = (os.environ.get("META_GRAPH_VERSION") or "v22.0").strip()
    url = f"https://graph.facebook.com/{gv}/{waba_id}/message_templates"
    try:
        import requests
        r = requests.get(
            url,
            headers={"Authorization": f"Bearer {access_token}"},
            params={"limit": 100,
                    "fields": "id,name,status,category,language,components,"
                              "quality_score,rejected_reason"},
            timeout=15,
        )
    except Exception as e:
        return [], f"meta_error:{type(e).__name__}"
    if not r.ok:
        import logging as _lg_mt
        _lg_mt.getLogger(__name__).error(
            "[meta-direct] fetch templates fallo status=%s body=%s",
            r.status_code, (r.text or "")[:300])
        return [], f"meta_http_{r.status_code}"
    try:
        data = r.json().get("data") or []
    except Exception:
        return [], "meta_json_invalido"
    return [_normalize_meta_template(t) for t in data], None


def _normalize_meta_template(raw):
    """Convierte una entrada del endpoint Meta /message_templates al shape
    que usa nuestro panel (similar al que viene de la tabla local, con la
    diferencia de que status/category vienen UPPERCASE desde Meta)."""
    components = raw.get("components") or []

    header = None
    body = ""
    buttons = []
    cards = []
    tipo = "texto"

    footer = ""
    for c in components:
        ctype = (c.get("type") or "").upper()
        if ctype == "BODY":
            body = c.get("text") or ""
        elif ctype == "FOOTER":
            footer = c.get("text") or ""
        elif ctype == "HEADER":
            fmt = (c.get("format") or "TEXT").upper()
            if fmt == "TEXT":
                pass  # headers de solo texto no los contamos como multimedia
            else:
                # Meta guarda la URL del archivo de muestra en example.header_handle
                ex = c.get("example") or {}
                handle = ex.get("header_handle") or []
                sample_url = ""
                if isinstance(handle, list) and handle:
                    sample_url = str(handle[0])
                elif isinstance(handle, str):
                    sample_url = handle
                header = {
                    "type": fmt.lower(),  # image / video / document / location
                    "url": sample_url,
                    "label": f"{fmt} (ejemplo en template)",
                }
                tipo = "multimedia"
        elif ctype == "BUTTONS":
            for b in (c.get("buttons") or []):
                btype = (b.get("type") or "").upper()
                buttons.append({
                    "type": btype.lower(),
                    "label": b.get("text") or "",
                    "value": b.get("url") or b.get("phone_number") or b.get("example") or "",
                })
            if tipo == "texto":
                tipo = "botones"
        elif ctype == "CAROUSEL":
            for card in (c.get("cards") or []):
                card_body = ""
                card_media = None
                card_btns = []
                for cc in (card.get("components") or []):
                    cct = (cc.get("type") or "").upper()
                    if cct == "BODY":
                        card_body = cc.get("text") or ""
                    elif cct == "HEADER":
                        fmt = (cc.get("format") or "").upper()
                        if fmt in ("IMAGE", "VIDEO"):
                            card_media = {"type": fmt.lower(), "url": ""}
                    elif cct == "BUTTONS":
                        for b in (cc.get("buttons") or []):
                            card_btns.append({
                                "label": b.get("text") or "",
                                "value": b.get("url") or b.get("phone_number") or "",
                            })
                cards.append({
                    "media": card_media,
                    "body": card_body,
                    "botones": card_btns,
                })
            tipo = "catalogo_carrusel"

    cat = (raw.get("category") or "MARKETING").upper()
    return {
        "meta_id": raw.get("id"),
        "name": raw.get("name") or "",
        "display": (raw.get("name") or "").replace("_", " ").title(),
        "idioma": raw.get("language") or "es",
        "categoria": cat,
        "tipo": tipo,
        "status": (raw.get("status") or "APPROVED").upper(),  # APPROVED/PENDING/REJECTED
        "body": body,
        "header": header,
        "botones": buttons,
        "footer": footer,
        "catalogo": {"cards": cards} if cards else None,
        "quality_score": (raw.get("quality_score") or {}).get("score"),
        "rejected_reason": raw.get("rejected_reason"),
    }


def _meta_fetch_templates(force=False):
    """Fetch de templates desde Meta Graph API para el WABA configurado.

    Devuelve (lista, error_str_o_None). Cachea 5 min para no hacer fetch en
    cada page load.
    """
    import time as _time
    now = _time.time()
    if not force and _META_TEMPLATES_CACHE["payload"] is not None and \
       (now - _META_TEMPLATES_CACHE["ts"]) < _META_CACHE_TTL:
        return _META_TEMPLATES_CACHE["payload"], _META_TEMPLATES_CACHE["error"]

    # Lista desde la WABA activa en DB (si hay), si no la del env.
    from app import petra_kapso as _kapso_mod
    k_base, k_api_key, _k_phone, k_version = _kapso_mod._config()
    waba_id = (_kapso_mod._waba_id_activo()
               or (os.environ.get("KAPSO_WABA_ID") or "").strip())

    if not k_api_key:
        return [], "falta_env:KAPSO_API_KEY"
    if not waba_id:
        return [], "falta_env:KAPSO_WABA_ID"

    url = f"{k_base}/{k_version}/{waba_id}/message_templates"
    try:
        import requests
        r = requests.get(
            url,
            headers={"X-API-Key": k_api_key},
            params={"limit": 100, "fields":
                    "id,name,status,category,language,components,quality_score,rejected_reason"},
            timeout=15,
        )
        if r.status_code == 401:
            _META_TEMPLATES_CACHE.update({"ts": now, "payload": [], "error": "token_invalido"})
            return [], "token_invalido"
        if r.status_code == 403:
            _META_TEMPLATES_CACHE.update({"ts": now, "payload": [], "error": "sin_permiso_waba"})
            return [], "sin_permiso_waba"
        if not r.ok:
            msg = f"http_{r.status_code}"
            import logging as _lg_mt
            _lg_mt.getLogger(__name__).error(
                "[meta] fetch templates fallo url=%s status=%s body=%s",
                url, r.status_code, (r.text or "")[:300])
            # Fallback: si Kapso dice "WhatsApp configuration not found",
            # probamos Meta Graph API directo con META_ACCESS_TOKEN.
            try_fb = False
            try:
                _body_str = r.text or ""
                if r.status_code == 404 and "configuration not found" in _body_str.lower():
                    try_fb = True
            except Exception:
                pass
            if try_fb:
                fb_list, fb_err = _meta_fetch_templates_direct(waba_id)
                if fb_err is None:
                    _META_TEMPLATES_CACHE.update(
                        {"ts": now, "payload": fb_list, "error": None})
                    return fb_list, None
                # Si el fallback también falló, devolvemos ese error.
                msg = fb_err
            _META_TEMPLATES_CACHE.update({"ts": now, "payload": [], "error": msg})
            return [], msg
        data = r.json().get("data") or []
        normalized = [_normalize_meta_template(t) for t in data]
        _META_TEMPLATES_CACHE.update({"ts": now, "payload": normalized, "error": None})
        return normalized, None
    except Exception as e:
        import logging as _lg
        _lg.getLogger(__name__).exception("[meta] fetch templates fallo")
        return [], f"error:{type(e).__name__}"


@petra_panel_bp.get("/v2/pipeline")
def panel_v2_pipeline():
    """Página para seleccionar qué plantilla usa cada etapa del pipeline."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    actual = {s: _pipeline_tpl_get(s) for s in _PIPELINE_SLOTS_LBL}
    return render_template(
        "petra_panel_v2_pipeline.html",
        token=token, slots=_PIPELINE_SLOTS_LBL, actual=actual,
    )


@petra_panel_bp.get("/v2/pipeline/config")
def panel_v2_pipeline_config_get():
    """Devuelve JSON con la config actual + plantillas aprobadas en Kapso."""
    _check_token()
    from flask import jsonify
    lista, err = _meta_fetch_templates(force=False)
    aprobadas = [{"name": t["name"],
                  "language": t.get("idioma") or t.get("language") or "es",
                  "category": t.get("categoria") or t.get("category") or ""}
                 for t in (lista or [])
                 if (t.get("status") or "").lower() == "approved"]
    actual = {s: _pipeline_tpl_get(s) for s in _PIPELINE_SLOTS_LBL}
    return jsonify({"actual": actual, "aprobadas": aprobadas,
                    "slots": _PIPELINE_SLOTS_LBL, "error": err})


@petra_panel_bp.post("/v2/pipeline/config")
def panel_v2_pipeline_config_set():
    """Guarda la plantilla elegida para cada slot."""
    _check_token()
    from flask import jsonify
    data = request.get_json(silent=True) or {}
    mapping = data.get("mapping") or {}
    guardado = {}
    for slot, name in mapping.items():
        if slot not in _PIPELINE_SLOTS_LBL:
            continue
        _pipeline_tpl_set(slot, name)
        guardado[slot] = name
    return jsonify({"ok": True, "guardado": guardado})


@petra_panel_bp.get("/v2/templates/meta")
def panel_v2_templates_meta():
    """Devuelve la lista de templates traídos desde Meta (JSON).

    Query param force=1 ignora cache.
    """
    _check_token()
    from flask import jsonify
    force = (request.args.get("force") or "").strip() == "1"
    lista, err = _meta_fetch_templates(force=force)
    return jsonify({
        "templates": lista,
        "error": err,
        "fetched_at": _META_TEMPLATES_CACHE["ts"],
    })


@petra_panel_bp.get("/v2/templates/<int:tid>/json")
def panel_v2_templates_json(tid):
    """Devuelve un template como JSON (para popular el editor en modo edición)."""
    _check_token()
    from flask import jsonify
    try:
        with _db._conexion_directa(timeout=10) as conn:
            rows = _rows(conn,
                "SELECT id, name, display, idioma, categoria, tipo, status, "
                "       body, variables, header, botones, catalogo, "
                "       recomendacion, rechazo_motivo, autor, "
                "       creado_en, actualizado_en, footer "
                "  FROM campana_templates "
                " WHERE id = %s",
                (tid,))
            if not rows:
                return jsonify({"error": "no encontrado"}), 404
            return jsonify(_row_to_template(rows[0]))
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] templates json fallo")
        return jsonify({"error": "db error"}), 500


def _meta_upload_media_handle(media_url, access_token, app_id):
    """Sube un archivo a Meta vía Resumable Upload API y devuelve el handle `h`.

    media_url puede ser:
      - URL absoluta (http/https) → se descarga y se reupload.
      - Path local empezando con /static/... → se lee del bundle del app.

    Devuelve (handle, error_str_o_None). handle=None si falla.
    """
    import requests
    import os.path as _osp

    # 1) Obtener bytes + content-type
    def _ctype_por_ext(url):
        ext = url.rsplit("?", 1)[0].rsplit(".", 1)[-1].lower()
        return {
            "jpg": "image/jpeg", "jpeg": "image/jpeg",
            "png": "image/png", "webp": "image/webp",
            "mp4": "video/mp4", "mov": "video/quicktime",
            "3gp": "video/3gpp",
            "pdf": "application/pdf",
        }.get(ext)

    try:
        if media_url.startswith("http://") or media_url.startswith("https://"):
            resp = requests.get(media_url, timeout=30)
            if not resp.ok:
                return None, f"download_{resp.status_code}"
            content = resp.content
            # GitHub raw devuelve application/octet-stream para binarios,
            # que Meta rechaza. Forzamos content-type por extensión cuando
            # la URL tiene una conocida.
            ctype_por_ext = _ctype_por_ext(media_url)
            ctype_server = resp.headers.get("Content-Type", "")
            if ctype_por_ext:
                ctype = ctype_por_ext
            elif ctype_server and ctype_server != "application/octet-stream":
                ctype = ctype_server
            else:
                ctype = "application/octet-stream"
            # Meta Resumable Upload no acepta image/webp — convertimos a PNG.
            if ctype == "image/webp":
                try:
                    from PIL import Image as _PILImage
                    import io as _io
                    im = _PILImage.open(_io.BytesIO(content))
                    if im.mode not in ("RGB", "RGBA"):
                        im = im.convert("RGBA" if "A" in im.mode else "RGB")
                    buf = _io.BytesIO()
                    im.save(buf, format="PNG")
                    content = buf.getvalue()
                    ctype = "image/png"
                except Exception as _ce:
                    return None, f"webp_conversion_fallo:{type(_ce).__name__}"
        else:
            # Path relativo: resolver contra el folder static de la app.
            base_dir = _osp.dirname(_osp.abspath(__file__))
            # media_url típicamente es "/static/images/...". Quitamos el leading /.
            rel = media_url.lstrip("/")
            full = _osp.join(base_dir, rel)
            if not _osp.isfile(full):
                return None, f"archivo_no_existe:{media_url}"
            with open(full, "rb") as f:
                content = f.read()
            # Inferir content-type por extensión
            ext = media_url.rsplit(".", 1)[-1].lower()
            ctype = {
                "jpg": "image/jpeg", "jpeg": "image/jpeg",
                "png": "image/png", "webp": "image/webp",
                "mp4": "video/mp4", "mov": "video/quicktime",
                "pdf": "application/pdf",
            }.get(ext, "application/octet-stream")
    except Exception as e:
        return None, f"download_error:{type(e).__name__}"

    # 2) Iniciar sesión de upload
    try:
        r = requests.post(
            f"https://graph.facebook.com/v22.0/{app_id}/uploads",
            params={
                "file_length": len(content),
                "file_type": ctype,
                "access_token": access_token,
            },
            timeout=20,
        )
        if not r.ok:
            return None, f"upload_init_{r.status_code}:{r.text[:200]}"
        upload_id = r.json().get("id")
        if not upload_id:
            return None, "upload_init_sin_id"
    except Exception as e:
        return None, f"upload_init_error:{type(e).__name__}"

    # 3) Subir los bytes
    try:
        r = requests.post(
            f"https://graph.facebook.com/v22.0/{upload_id}",
            headers={
                "Authorization": f"OAuth {access_token}",
                "file_offset": "0",
            },
            data=content,
            timeout=60,
        )
        if not r.ok:
            return None, f"upload_data_{r.status_code}:{r.text[:200]}"
        handle = r.json().get("h")
        if not handle:
            return None, "upload_data_sin_handle"
        return handle, None
    except Exception as e:
        return None, f"upload_data_error:{type(e).__name__}"


def _construir_meta_components(tpl, access_token, app_id, usar_url=False):
    """Construye el array `components` del payload de Meta a partir del template.

    Devuelve (components, error_str_o_None).

    Args:
      access_token: token de Meta Cloud API. Solo requerido si usar_url=False
        (para hacer Resumable Upload).
      app_id: app id de Meta (solo con usar_url=False).
      usar_url: si True, pasamos `header_url` con la URL pública del archivo
        en vez de hacer Resumable Upload. Ahorra una llamada y simplifica
        cuando el archivo ya está en un host accesible (GitHub raw, CDN).
        Lo usa el flujo de aprobación via Kapso.
    """
    components = []

    # ── Header ─────────────────────────────────────────────────────────
    # Independiente del `tipo` para permitir templates con header + body +
    # buttons al mismo tiempo (ej. bienvenida_petra).
    if tpl.get("header"):
        header = tpl["header"]
        htype = (header.get("type") or "image").upper()
        if htype == "LOCATION":
            components.append({"type": "HEADER", "format": "LOCATION"})
        else:
            hurl = (header.get("url") or "").strip()
            if not hurl:
                return None, "header_sin_url"
            # Meta necesita URL absoluta HTTPS. Si viene un path local
            # (/static/...), lo absolutizamos con el host actual.
            if hurl.startswith("/"):
                try:
                    from flask import request as _req
                    base = (_req.host_url or "").rstrip("/")
                except Exception:
                    base = ""
                if not base:
                    base = (os.environ.get("PUBLIC_BASE_URL") or
                            "https://panel.soypetra.com").rstrip("/")
                hurl = base + hurl
            # Meta rechaza header media (IMAGE/VIDEO/DOCUMENT) con
            # `example.header_url` en varias categorías/configs — exige
            # un handle de Resumable Upload. Si tenemos access_token+app_id,
            # forzamos el path de handle para todo tipo de media.
            forzar_handle = (htype in ("IMAGE", "VIDEO", "DOCUMENT")
                             and access_token and app_id)
            if usar_url and not forzar_handle:
                components.append({
                    "type": "HEADER",
                    "format": htype,  # IMAGE / VIDEO / DOCUMENT
                    "example": {"header_url": [hurl]},
                })
            else:
                if not (access_token and app_id):
                    return None, (f"header_{htype.lower()}_requiere_META_ACCESS_TOKEN"
                                  "+META_APP_ID para Resumable Upload")
                handle, err = _meta_upload_media_handle(hurl, access_token, app_id)
                if not handle:
                    return None, f"header_upload_fallo:{err}"
                components.append({
                    "type": "HEADER",
                    "format": htype,  # IMAGE / VIDEO / DOCUMENT
                    "example": {"header_handle": [handle]},
                })

    # ── Body ───────────────────────────────────────────────────────────
    body_text = (tpl.get("body") or "").strip()
    if not body_text:
        return None, "body_vacio"
    body_comp = {"type": "BODY", "text": body_text}
    variables = tpl.get("variables") or []
    # Detectar cuántos placeholders {{N}} aparecen en el body — Meta rechaza
    # si la cantidad de ejemplos no matchea. Pad con "ejemplo" si faltan y
    # trunca si sobran.
    import re as _re_vars
    n_placeholders = len(set(_re_vars.findall(r"\{\{\s*(\d+)\s*\}\}", body_text)))
    if n_placeholders:
        # Resolvemos ejemplos desde un inmueble real de la DB. Fallback al
        # ejemplo estático del template, luego al label, luego "ejemplo".
        inm_sample, conj_sample = _sample_inmueble_conjunto()
        ejemplos = []
        for v in variables[:n_placeholders]:
            source = (v.get("source") or "").strip()
            val = ""
            if source and inm_sample:
                try:
                    val = str(_var_value_for(
                        inm_sample, source,
                        (conj_sample or {}).get("nombre") or "")).strip()
                except Exception:
                    val = ""
            if not val or val in ("—",):
                val = (v.get("ejemplo") or v.get("label") or "ejemplo").strip() or "ejemplo"
            ejemplos.append(val)
        while len(ejemplos) < n_placeholders:
            ejemplos.append("ejemplo")
        body_comp["example"] = {"body_text": [ejemplos]}
    components.append(body_comp)

    # ── Footer ─────────────────────────────────────────────────────────
    # Pie de página chiquito, hasta 60 chars. Típicamente para opt-out.
    footer_text = (tpl.get("footer") or "").strip()
    if footer_text:
        components.append({"type": "FOOTER", "text": footer_text[:60]})

    # ── Buttons ────────────────────────────────────────────────────────
    # Independiente del `tipo` para soportar header + body + buttons juntos.
    botones = tpl.get("botones") or []
    if botones:
        meta_btns = []
        for b in botones:
            btype = (b.get("type") or "url").upper()
            label = (b.get("label") or "").strip()[:25]  # Meta max 25
            value = (b.get("value") or "").strip()
            if btype == "URL":
                btn = {"type": "URL", "text": label, "url": value}
                # Si la URL tiene {{N}}, Meta exige `example` con una
                # URL de ejemplo con los valores resueltos. Resolvemos
                # desde DB según preset_id (o un fallback genérico).
                if "{{" in value:
                    ej_sample = _resolver_ejemplo_boton_url(b)
                    ej_url = _re_vars.sub(r"\{\{\s*\d+\s*\}\}", ej_sample, value)
                    btn["example"] = [ej_url]
                meta_btns.append(btn)
            elif btype == "PHONE_NUMBER":
                meta_btns.append({"type": "PHONE_NUMBER", "text": label,
                                  "phone_number": value})
            elif btype == "QUICK_REPLY":
                meta_btns.append({"type": "QUICK_REPLY", "text": label})
            elif btype == "COPY_CODE":
                meta_btns.append({"type": "COPY_CODE", "example": [value]})
        if meta_btns:
            components.append({"type": "BUTTONS", "buttons": meta_btns})

    return components, None


@petra_panel_bp.post("/v2/templates/meta/eliminar")
def panel_v2_templates_meta_eliminar():
    """Borra una template ya aprobada en Meta via Kapso proxy. Irreversible."""
    from flask import jsonify
    from app import petra_kapso as _kapso_mod
    import requests as _rq
    _check_token()

    template_id = (request.form.get("template_id") or "").strip()
    name = (request.form.get("name") or "").strip()
    if not template_id or not name:
        return jsonify({"ok": False, "msg": "falta template_id o name"}), 400

    k_base, k_api_key, _k_phone, k_version = _kapso_mod._config()
    waba_id = (_kapso_mod._waba_id_activo()
               or (os.environ.get("KAPSO_WABA_ID") or "").strip())
    if not (k_api_key and waba_id):
        return jsonify({"ok": False, "msg": "kapso_no_configurado"}), 500

    url = (f"{k_base}/{k_version}/{waba_id}/message_templates"
           f"?hsm_id={template_id}&name={name}")
    try:
        r = _rq.delete(url, headers={"X-API-Key": k_api_key}, timeout=15)
    except Exception as e:
        return jsonify({"ok": False, "msg": f"red:{type(e).__name__}",
                        "detalle": str(e)}), 502
    try:
        body = r.json()
    except Exception:
        body = r.text[:500]
    if not r.ok:
        return jsonify({"ok": False, "status": r.status_code,
                        "msg": "meta_error", "detalle": body}), 502
    # Invalidar cache de templates meta para que el próximo fetch sea fresco.
    try:
        _META_TEMPLATES_CACHE["ts"] = 0
    except Exception:
        pass
    return jsonify({"ok": True, "template_id": template_id, "name": name,
                    "body": body})


@petra_panel_bp.post("/v2/templates/<int:tid>/aprobar")
def panel_v2_templates_aprobar(tid):
    """Somete el template a Meta para aprobación.

    Flujo:
      1. Leer template de DB (status debe ser 'draft').
      2. Si es multimedia, subir el header file a Meta (resumable upload)
         para obtener el handle.
      3. POST al endpoint de message_templates de Meta.
      4. Si Meta devuelve 200: update local status a 'pending', guardar id de Meta.
      5. Devolver resultado al frontend.
    """
    _check_token()
    from flask import jsonify
    from app import petra_kapso as _kapso_mod
    import json as _json
    import requests

    # Las aprobaciones de templates van a la WABA activa (DB) o la del env.
    # El bot (+573001278631) no envia templates; es solo chat libre.
    k_base, k_api_key, _k_phone, k_version = _kapso_mod._config()
    waba_id = (_kapso_mod._waba_id_activo()
               or (os.environ.get("KAPSO_WABA_ID") or "").strip())
    # app_id solo se usaba para Resumable Upload de media directo a Meta;
    # ahora via Kapso NO hace falta si usamos header_url en vez de handle.
    app_id = (os.environ.get("META_APP_ID") or "").strip()

    if not k_api_key:
        return jsonify({"error": "falta_env:KAPSO_API_KEY"}), 500
    if not waba_id:
        return jsonify({"error": "falta_env:KAPSO_WABA_ID"}), 500

    # Cargar template
    try:
        with _db._conexion_directa(timeout=10) as conn:
            rows = _rows(conn,
                "SELECT id, name, display, idioma, categoria, tipo, status, "
                "       body, variables, header, botones, catalogo "
                "  FROM campana_templates WHERE id = %s",
                (tid,))
            if not rows:
                return jsonify({"error": "no_encontrado"}), 404
            tpl = _row_to_template(rows[0])
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[aprobar] leer template fallo")
        return jsonify({"error": "db_error"}), 500

    if tpl.get("tipo") == "catalogo_carrusel":
        return jsonify({"error": "catalogo_no_soportado",
                        "detalle": "Los templates de catálogo/carrusel requieren "
                                   "un flujo distinto todavía no implementado."}), 400

    # Construir components. Para IMAGE usamos header_url (simple).
    # Para VIDEO/DOCUMENT Meta exige handle de Resumable Upload — pasamos
    # META_ACCESS_TOKEN para que _construir_meta_components lo haga.
    meta_access_token = (os.environ.get("META_ACCESS_TOKEN") or "").strip()
    components, err = _construir_meta_components(
        tpl, meta_access_token, app_id, usar_url=True)
    if err:
        return jsonify({"error": "construir_payload_fallo", "detalle": err}), 400

    payload = {
        "name": tpl["name"],
        "language": tpl.get("idioma") or "es",
        "category": (tpl.get("categoria") or "MARKETING").upper(),
        "components": components,
    }

    import logging as _lg_apr
    _log = _lg_apr.getLogger(__name__)

    def _post_template():
        """POST a Kapso. Devuelve (response, parsed_err_body_or_none)."""
        try:
            r = requests.post(
                f"{k_base}/{k_version}/{waba_id}/message_templates",
                headers={"X-API-Key": k_api_key,
                         "Content-Type": "application/json"},
                data=_json.dumps(payload),
                timeout=30,
            )
        except Exception as e:
            return None, {"red": f"{type(e).__name__}: {e}"}
        if r.ok:
            return r, None
        try:
            eb = r.json()
        except Exception:
            eb = {"raw": r.text[:500]}
        return r, eb

    def _post_template_meta_directo():
        """Fallback a Meta Graph API cuando Kapso dice "configuration not
        found". Usa META_ACCESS_TOKEN."""
        mt = (os.environ.get("META_ACCESS_TOKEN") or "").strip()
        if not mt:
            return None, {"error": "meta_falta_token"}
        gv = (os.environ.get("META_GRAPH_VERSION") or "v22.0").strip()
        try:
            r2 = requests.post(
                f"https://graph.facebook.com/{gv}/{waba_id}/message_templates",
                headers={"Authorization": f"Bearer {mt}",
                         "Content-Type": "application/json"},
                data=_json.dumps(payload),
                timeout=30,
            )
        except Exception as e:
            return None, {"red": f"{type(e).__name__}: {e}"}
        if r2.ok:
            return r2, None
        try:
            eb2 = r2.json()
        except Exception:
            eb2 = {"raw": r2.text[:500]}
        return r2, eb2

    # 1er intento: POST a Kapso.
    r, err_body = _post_template()
    if r is None:
        return jsonify({"error": "red", "detalle": err_body}), 500
    # Si Kapso dice "configuration not found", caemos a Meta Graph API.
    if not r.ok and r.status_code == 404:
        raw = ""
        try:
            raw = (r.text or "")
        except Exception:
            pass
        if "configuration not found" in raw.lower():
            r_fb, err_fb = _post_template_meta_directo()
            if r_fb is not None:
                r, err_body = r_fb, err_fb

    # Si Meta rechaza por "Content Already Exists" o
    # "Category Doesn't Match", significa que hay una copia "sombra" de
    # un intento anterior en Meta. Hacemos UN DELETE y le decimos al
    # user que espere ~1 min y reintente (Meta necesita propagar).
    # NO reintentamos en el mismo request porque Meta devuelve el
    # error "being deleted" durante la ventana.
    if not r.ok:
        err_subcode = None
        err_msg = ""
        try:
            e = (err_body or {}).get("error") or {}
            err_subcode = e.get("error_subcode")
            err_msg = (e.get("error_user_msg") or e.get("message") or "")
        except Exception:
            pass
        es_conflicto_name = (
            err_subcode in (2593002, 2593006, 2593008)
            or "Already Exists" in err_msg
            or "doesn't match" in err_msg
            or "Doesn't Match" in err_msg
        )
        if es_conflicto_name:
            # Intentamos borrar la sombra en Meta para desbloquear
            # el próximo intento del usuario.
            try:
                rd = requests.delete(
                    f"{k_base}/{k_version}/{waba_id}/message_templates",
                    headers={"X-API-Key": k_api_key},
                    params={"name": tpl["name"]},
                    timeout=15,
                )
                _log.info(
                    "[aprobar] shadow DELETE name=%s status=%s body=%s",
                    tpl["name"], rd.status_code, (rd.text or "")[:300])
            except Exception as _e:
                _log.warning("[aprobar] shadow DELETE fallo: %s", _e)
            return jsonify({
                "error": "meta_conflicto_nombre",
                "status_code": r.status_code,
                "detalle": err_body,
                "msg": ("Meta tenía una copia previa de este template. "
                        "La limpiamos ahora. Esperá ~60 segundos y "
                        "volvé a clickear 'Aprobar'."),
            }), 409

        _log.error(
            "[aprobar] POST rechazado name=%s status=%s detalle=%s",
            tpl["name"], r.status_code, _json.dumps(err_body)[:1000])
        return jsonify({
            "error": "kapso_rechazo",
            "status_code": r.status_code,
            "detalle": err_body,
        }), 400

    meta_resp = r.json() if r.content else {}
    meta_id = meta_resp.get("id")
    meta_status = (meta_resp.get("status") or "PENDING").upper()

    # Mapear status de Meta al esquema local (español).
    # El CHECK constraint de campana_templates.status acepta:
    # 'draft', 'pendiente', 'aprobado', 'rechazado'.
    _STATUS_MAP = {
        "PENDING": "pendiente",
        "APPROVED": "aprobado",
        "REJECTED": "rechazado",
        "DELETED": "rechazado",
        "DISABLED": "rechazado",
        "IN_APPEAL": "pendiente",
        "PENDING_DELETION": "pendiente",
    }
    status_local = _STATUS_MAP.get(meta_status, "pendiente")

    # Actualizar status local
    try:
        with _db._conexion_directa(timeout=10) as conn:
            conn.execute(
                "UPDATE campana_templates "
                "   SET status = %s, "
                "       actualizado_en = NOW() "
                " WHERE id = %s",
                (status_local, tid),
            )
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[aprobar] update status fallo")

    # Invalida cache de Meta para que la pestaña "Esperando aprobación" lo muestre
    _META_TEMPLATES_CACHE["ts"] = 0

    return jsonify({
        "ok": True,
        "meta_id": meta_id,
        "meta_status": meta_status,
    })


@petra_panel_bp.post("/v2/templates/<int:tid>/actualizar")
def panel_v2_templates_actualizar(tid):
    """Actualiza campos editables de un template existente.

    Si el template estaba 'aprobado' por Meta, cualquier edición lo
    devuelve a 'draft' porque el contenido ya no coincide con lo que
    Meta aprobó. El usuario debe re-someter.
    """
    _check_token()
    from flask import jsonify
    import json as _json

    campos = {}
    for key in ("display", "idioma", "categoria", "tipo", "body", "recomendacion", "footer"):
        val = request.form.get(key)
        if val is not None:
            v = val.strip()
            if key == "footer":
                v = v[:60]
            campos[key] = v

    for key in ("variables", "header", "botones", "catalogo"):
        raw = request.form.get(key)
        if raw is not None:
            try:
                campos[key] = _json.loads(raw) if raw else None
            except Exception:
                return jsonify({"error": f"{key} inválido"}), 400

    if not campos:
        return jsonify({"error": "nada para actualizar"}), 400

    # Si viene tipo=mensaje del editor unificado, derivamos el enum DB.
    if campos.get("tipo") == "mensaje":
        botones_new = campos.get("botones") or []
        header_new = campos.get("header")
        if botones_new:
            campos["tipo"] = "botones"
        elif header_new:
            campos["tipo"] = "multimedia"
        else:
            campos["tipo"] = "texto"

    try:
        with _db._conexion_directa(timeout=10) as conn:
            # Si estaba aprobado, bajarlo a draft (contenido cambió).
            row = conn.execute(
                "SELECT status FROM campana_templates WHERE id = %s", (tid,),
            ).fetchone()
            if not row:
                return jsonify({"error": "no encontrado"}), 404
            # Un template aprobado por Meta, o rechazado, vuelve a 'draft'
            # al editarlo: hay que re-someterlo con el contenido nuevo.
            reset_status = (row[0] in ("aprobado", "rechazado"))

            set_clauses = []
            params = []
            for k, v in campos.items():
                if k in ("variables", "header", "botones", "catalogo"):
                    set_clauses.append(f"{k} = %s::jsonb")
                    params.append(_json.dumps(v) if v is not None else None)
                else:
                    set_clauses.append(f"{k} = %s")
                    params.append(v)
            if reset_status:
                set_clauses.append("status = 'draft'")
                set_clauses.append("rechazo_motivo = NULL")
            set_clauses.append("actualizado_en = NOW()")
            params.append(tid)

            conn.execute(
                f"UPDATE campana_templates SET {', '.join(set_clauses)} WHERE id = %s",
                tuple(params),
            )
            conn.commit()
            return jsonify({"ok": True, "reset_a_draft": reset_status})
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] templates actualizar fallo")
        return jsonify({"error": "db error"}), 500


@petra_panel_bp.post("/v2/templates/<int:tid>/eliminar")
def panel_v2_templates_eliminar(tid):
    """Elimina un template local (cualquier estado). No borra en Meta.
    Agrega el `name` a una blacklist para que el seeder no lo re-cree."""
    _check_token()
    from flask import jsonify
    import json as _json
    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "SELECT status, name FROM campana_templates WHERE id = %s",
                (tid,),
            ).fetchone()
            if not row:
                return jsonify({"error": "no encontrado"}), 404
            name = row[1]
            conn.execute("DELETE FROM campana_templates WHERE id = %s", (tid,))
            # Blacklist para evitar re-seed
            if name:
                bl = _templates_borrados_por_usuario(conn)
                bl.add(name)
                conn.execute(
                    "INSERT INTO meta (clave, valor) VALUES ('templates_blacklist', %s) "
                    "ON CONFLICT (clave) DO UPDATE "
                    "   SET valor = EXCLUDED.valor, actualizado = NOW()",
                    (_json.dumps(sorted(bl)),))
            conn.commit()
            return jsonify({"ok": True})
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] templates eliminar fallo")
        return jsonify({"error": "db error"}), 500


@petra_panel_bp.post("/v2/difusiones/upload_header")
def panel_v2_difusiones_upload_header():
    """Sube un archivo custom para usar como header de la campaña.

    Reutiliza el helper _guardar_archivo_media (16MB, imágenes y videos).
    Devuelve URL pública + tipo inferido por extensión.
    """
    _check_token()
    from flask import jsonify
    import os as _os

    file = request.files.get("archivo")
    if not file or not file.filename:
        return jsonify({"error": "sin archivo"}), 400

    # Validar tipo y tamaño ANTES de intentar guardar para dar mensajes claros
    ext = _os.path.splitext(file.filename.lower())[1]
    if ext not in _MEDIA_ALLOWED_EXT:
        return jsonify({
            "error": f"tipo de archivo no permitido ({ext or 'sin extensión'}). "
                     "Permitidos: jpg, png, webp, gif, mp4, mov, webm, pdf."
        }), 400
    try:
        file.stream.seek(0, 2)
        tam = file.stream.tell()
        file.stream.seek(0)
    except Exception:
        tam = 0
    if tam > _MEDIA_MAX_BYTES:
        mb = tam / (1024 * 1024)
        return jsonify({
            "error": f"archivo demasiado grande ({mb:.1f} MB). Máximo 16 MB."
        }), 400

    url = _guardar_archivo_media(file)
    if not url:
        return jsonify({"error": "no se pudo guardar el archivo en el servidor."}), 500

    if ext in (".mp4", ".mov", ".avi", ".webm", ".mkv"):
        header_type = "video"
    elif ext == ".pdf":
        header_type = "document"
    else:
        header_type = "image"

    return jsonify({
        "url": url,
        "type": header_type,
        "nombre": file.filename,
        "size": tam,
    })


@petra_panel_bp.post("/v2/difusiones/confirmar")
def panel_v2_difusiones_confirmar():
    """Envía la difusión real por WhatsApp via Kapso.

    Por default hace dry-run para que el usuario vea el payload antes de
    disparar. Si llega el parametro `enviar=1`, encola los envíos uno
    por uno via la API de Kapso y persiste cada OUT en `mensajes`.
    """
    _check_token()
    from flask import jsonify
    from app import petra_kapso as _kapso_mod
    import json as _json
    import logging as _lg

    tmpl_name = (request.values.get("template") or "").strip()
    tmpl = _tmpl_by_name(tmpl_name)
    if not tmpl:
        return jsonify({"error": "template inválido"}), 400

    enviar_real = (request.values.get("enviar") or "").strip() == "1"
    programar = (request.values.get("programar") or "ahora").strip().lower()
    autor = (request.values.get("autor") or "fabricio").strip().lower()
    if autor not in {a["id"] for a in DIFUSION_AUTORES}:
        autor = "fabricio"

    # Overrides opcionales (customización del template para esta campaña).
    # Cuando conectemos Meta Cloud API, un body_override requiere re-aprobar
    # el template; dejamos la señal registrada para auditoría.
    body_override = (request.values.get("body_override") or "").strip() or None
    header_url_override = (request.values.get("header_url_override") or "").strip() or None
    header_type_override = (request.values.get("header_type_override") or "").strip() or None

    # IDs de destinatarios que el usuario excluyó manualmente en el paso 3.
    excluidos_raw = (request.values.get("excluidos") or "").strip()
    excluidos = set()
    if excluidos_raw:
        for p in excluidos_raw.split(","):
            if p.strip().isdigit():
                excluidos.add(int(p.strip()))

    body_para_render = body_override or tmpl["body"]

    where_sql, params = _difusiones_where(request.values)

    destinatarios = []
    try:
        with _db._conexion_directa(timeout=15) as conn:
            rows = _rows(conn,
                "SELECT i.id, i.tipo, i.nro, i.operacion, "
                "       i.propietario_telefono, i.conjunto_id, "
                "       c.nombre AS conjunto "
                "  FROM inmuebles_visitante i "
                "  LEFT JOIN conjuntos_visitante c ON c.id = i.conjunto_id "
                " WHERE " + where_sql +
                " ORDER BY i.creado_en DESC",
                params)
            for r in rows:
                if r.get("id") in excluidos:
                    continue
                conj = r.get("conjunto") or "tu conjunto"
                mensaje = _render_tmpl_body(
                    body_para_render, tmpl["variables"], r, conjunto_nombre=conj)
                tel_digits = ''.join(c for c in (r.get("propietario_telefono") or "") if c.isdigit())
                # Armar los parameters del body para Kapso: un {type:"text",text}
                # por cada variable en orden, usando _var_value_for con el
                # inmueble real.
                body_params = []
                for v in (tmpl["variables"] or []):
                    val = _var_value_for(r, v.get("source", ""), conjunto_nombre=conj)
                    body_params.append({"type": "text", "text": str(val)})
                destinatarios.append({
                    "inmueble_id": r.get("id"),
                    "conjunto_id": r.get("conjunto_id"),
                    "telefono": tel_digits,
                    "mensaje": mensaje,
                    "body_params": body_params,
                })
    except Exception:
        _lg.getLogger(__name__).exception("[panel_v2] difusiones confirmar fallo")
        return jsonify({"error": "db error"}), 500

    # ─── Envío real via Kapso ─────────────────────────────────────────────
    envio = {"ok": 0, "fallos": 0, "errores": [], "sin_telefono": 0}
    if enviar_real:
        if not _kapso_mod._is_ready():
            return jsonify({"error": "kapso_no_configurado",
                            "msg": "Faltan env vars KAPSO_API_KEY / KAPSO_PHONE_NUMBER_ID"}), 500
        # Idioma del template (si viene vacío, default es)
        lang_code = (tmpl.get("language") or tmpl.get("idioma") or "es").strip() or "es"
        # Header con variables del template (si multimedia)
        header_url_tpl = (tmpl.get("header") or {}).get("url") if tmpl.get("header") else None
        header_type_tpl = ((tmpl.get("header") or {}).get("type") or "").lower()
        # Override opcional desde el paso 3 de la campaña
        header_url_final = header_url_override or header_url_tpl
        header_type_final = header_type_override or header_type_tpl

        for d in destinatarios:
            tel = d["telefono"]
            if not tel or len(tel) < 10:
                envio["sin_telefono"] += 1
                continue
            components = []
            if header_url_final and header_type_final in ("image", "video", "document"):
                components.append({
                    "type": "header",
                    "parameters": [{
                        "type": header_type_final,
                        header_type_final: {"link": header_url_final},
                    }],
                })
            if d["body_params"]:
                components.append({
                    "type": "body",
                    "parameters": d["body_params"],
                })
            resultado = _kapso_mod.send_template(
                to=tel,
                template_name=tmpl["name"],
                language=lang_code,
                components=components,
            )
            if resultado.get("ok"):
                envio["ok"] += 1
                # Persistir OUT en mensajes
                try:
                    _db.log_mensaje(
                        tel, "OUT", f"kapso_template_{tmpl['name']}",
                        d["mensaje"][:4000],
                        payload={"template": tmpl["name"],
                                 "lang": lang_code,
                                 "inmueble_id": d["inmueble_id"],
                                 "kapso_response": resultado.get("body")},
                        wa_msg_id=resultado.get("message_id"),
                    )
                except Exception as e:
                    _lg.getLogger(__name__).warning(
                        "[difusion] log_mensaje fallo para %s: %s", tel, e)
                # Tracking para integridad del click en botón: cuando el
                # propietario toque "Ver mi publicación", el webhook mira el
                # context.id (= wamid) para saber qué conjunto/inmueble usar.
                wamid = resultado.get("message_id")
                if wamid:
                    try:
                        with _db._conexion_directa(timeout=5) as _c2:
                            _c2.execute(
                                "INSERT INTO petra_bienvenidas_enviadas "
                                "  (wamid, telefono, conjunto_id, inmueble_id, template_name) "
                                "VALUES (%s, %s, %s, %s, %s) "
                                "ON CONFLICT (wamid) DO NOTHING",
                                (wamid, tel, d.get("conjunto_id"),
                                 d.get("inmueble_id"), tmpl["name"]),
                            )
                            _c2.commit()
                    except Exception as e:
                        _lg.getLogger(__name__).warning(
                            "[difusion] tracking bienvenida fallo wamid=%s: %s", wamid, e)
            else:
                envio["fallos"] += 1
                if len(envio["errores"]) < 10:
                    envio["errores"].append({
                        "telefono": tel,
                        "status": resultado.get("status"),
                        "body": resultado.get("body"),
                    })

    total = len(destinatarios)
    costo = round(total * tmpl["price_usd"], 2)

    # Log de la intención.
    overrides_flag = bool(body_override or header_url_override)
    _lg.getLogger(__name__).info(
        "[DIFUSION%s] template=%s autor=%s programar=%s destinatarios=%d "
        "excluidos=%d costo_usd=%.2f overrides=%s enviados=%d fallos=%d",
        "_REAL" if enviar_real else "_DRY_RUN",
        tmpl_name, autor, programar, total, len(excluidos), costo,
        overrides_flag, envio["ok"], envio["fallos"],
    )

    return jsonify({
        "ok": True,
        "status": "enviado" if enviar_real else "dry_run",
        "mensaje": (
            f"Campaña enviada: {envio['ok']} ok, {envio['fallos']} fallos, "
            f"{envio['sin_telefono']} sin teléfono."
            if enviar_real else
            "Campaña en dry-run. Agregá ?enviar=1 para disparar real."
        ),
        "envio": envio,
        "resumen": {
            "template": tmpl_name,
            "template_display": tmpl["display"],
            "categoria": tmpl["category"],
            "programar": programar,
            "autor": autor,
            "destinatarios": total,
            "excluidos": len(excluidos),
            "costo_total_usd": costo,
            "personalizado": overrides_flag,
            "header_override_url": header_url_override,
            "header_override_type": header_type_override,
            "body_override": bool(body_override),
        },
    })


@petra_panel_bp.get("/v2/difusiones/preview")
def panel_v2_difusiones_preview():
    """Preview JSON del segmento: count + muestra de 3 destinatarios."""
    _check_token()
    from flask import jsonify

    where_sql, params = _difusiones_where(request.args)

    count = 0
    muestra = []
    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM inmuebles_visitante i WHERE " + where_sql,
                params,
            ).fetchone()
            count = (row[0] if row else 0) or 0

            if count:
                # 3 ejemplos: tipo + conjunto + apto (código P####)
                rows = _rows(conn,
                    "SELECT i.id, i.tipo, i.nro, c.nombre AS conjunto "
                    "  FROM inmuebles_visitante i "
                    "  LEFT JOIN conjuntos_visitante c ON c.id = i.conjunto_id "
                    " WHERE " + where_sql +
                    " ORDER BY random() LIMIT 3",
                    params)
                for r in rows:
                    tipo = (r.get("tipo") or "inmueble").capitalize()
                    conj = r.get("conjunto") or "(conjunto s/d)"
                    nro = (r.get("nro") or "").strip()
                    ref = f"{tipo}" + (f" #{nro}" if nro else "")
                    code = f"P{r['id']:04d}"
                    muestra.append(f"{code} · {ref} en {conj}")
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[panel_v2] difusiones preview fallo")

    return jsonify({"count": count, "muestra": muestra})


@petra_panel_bp.get("/visitante")
def visitante_conjuntos():
    """Index de conjuntos registrados en el flujo visitante QR.
    Trae también KPIs del embudo por conjunto para el dashboard arriba."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    flash = (request.args.get("flash") or "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        conjuntos = _rows(conn,
            """SELECT c.id, c.codigo, c.nombre, c.ciudad, c.creado_en,
                      COALESCE(SUM(CASE WHEN i.activo AND i.operacion='arriendo'
                                        THEN 1 ELSE 0 END), 0) AS arr_activos,
                      COALESCE(SUM(CASE WHEN i.activo AND i.operacion='venta'
                                        THEN 1 ELSE 0 END), 0) AS ven_activos,
                      COALESCE(SUM(CASE WHEN i.activo THEN 1 ELSE 0 END), 0) AS act,
                      COALESCE(SUM(CASE WHEN i.activo AND i.datos_confirmado_at IS NOT NULL
                                        THEN 1 ELSE 0 END), 0) AS n_conf,
                      COALESCE(SUM(CASE WHEN i.activo AND i.bienvenida_at IS NOT NULL
                                        THEN 1 ELSE 0 END), 0) AS n_bv,
                      COALESCE(SUM(CASE WHEN i.activo AND i.ofrecer_petra_at IS NOT NULL
                                        THEN 1 ELSE 0 END), 0) AS n_op,
                      COALESCE(SUM(CASE WHEN i.activo AND i.ofrecer_credito_at IS NOT NULL
                                        THEN 1 ELSE 0 END), 0) AS n_cr,
                      COALESCE(SUM(CASE WHEN i.activo AND i.mandato_at IS NOT NULL
                                        THEN 1 ELSE 0 END), 0) AS n_mn
                 FROM conjuntos_visitante c
                 LEFT JOIN inmuebles_visitante i ON i.conjunto_id = c.id
                GROUP BY c.id
                ORDER BY c.creado_en DESC""")
    return render_template(
        "petra_visitante_conjuntos.html",
        conjuntos=conjuntos, token=token, flash=flash,
    )


@petra_panel_bp.post("/visitante/conjuntos/nuevo")
def visitante_conjunto_nuevo():
    _check_token()
    token = (request.form.get("token") or "").strip()
    codigo = (request.form.get("codigo") or "").strip()
    nombre = (request.form.get("nombre") or "").strip()
    ciudad = (request.form.get("ciudad") or "").strip() or None
    if not codigo or not nombre:
        return redirect(url_for("petra_panel.visitante_conjuntos",
                                token=token, flash="falta_campo"))
    try:
        with _db._conexion_directa(timeout=10) as conn:
            dup = conn.execute(
                "SELECT 1 FROM conjuntos_visitante WHERE codigo=%s",
                (codigo,),
            ).fetchone()
            if dup:
                return redirect(url_for("petra_panel.visitante_conjuntos",
                                        token=token, flash="codigo_dup"))
            conn.execute(
                "INSERT INTO conjuntos_visitante (codigo, nombre, ciudad) "
                "VALUES (%s, %s, %s)",
                (codigo, nombre, ciudad),
            )
            conn.commit()
    except Exception:
        return redirect(url_for("petra_panel.visitante_conjuntos",
                                token=token, flash="error"))
    # Invalidar cache del bot para que el nuevo conjunto se vea al toque.
    try:
        from app.petra_visitante.router import _conjunto_cache_bust
        _conjunto_cache_bust()
    except Exception:
        pass
    return redirect(url_for("petra_panel.visitante_conjuntos",
                            token=token, flash="creado"))


@petra_panel_bp.post("/visitante/conjuntos/<int:cid>/editar")
def visitante_conjunto_editar(cid):
    _check_token()
    token = (request.form.get("token") or "").strip()
    nombre = (request.form.get("nombre") or "").strip()
    ciudad = (request.form.get("ciudad") or "").strip() or None
    if not nombre:
        return redirect(url_for("petra_panel.visitante_conjuntos",
                                token=token, flash="falta_campo"))
    try:
        with _db._conexion_directa(timeout=10) as conn:
            conn.execute(
                "UPDATE conjuntos_visitante SET nombre=%s, ciudad=%s "
                "WHERE id=%s",
                (nombre, ciudad, cid),
            )
            conn.commit()
        # Invalidar cache del bot para reflejar el cambio al toque.
        try:
            from app.petra_visitante.router import _conjunto_cache_bust
            _conjunto_cache_bust()
        except Exception:
            pass
    except Exception:
        return _conjunto_editar_redirect(token, "error")
    return _conjunto_editar_redirect(token, "editado")


def _conjunto_editar_redirect(token, flash):
    ref = (request.headers.get("Referer") or "")
    if "/v2/conjuntos" in ref:
        return redirect(url_for("petra_panel.panel_v2_conjuntos",
                                token=token, flash=flash))
    return redirect(url_for("petra_panel.visitante_conjuntos",
                            token=token, flash=flash))


@petra_panel_bp.post("/visitante/conjuntos/<int:cid>/eliminar")
def visitante_conjunto_eliminar(cid):
    """Elimina un conjunto. Falla si tiene inmuebles asociados (para
    evitar borrados accidentales)."""
    _check_token()
    token = (request.form.get("token") or "").strip()
    try:
        with _db._conexion_directa(timeout=10) as conn:
            n = conn.execute(
                "SELECT COUNT(*) FROM inmuebles_visitante WHERE conjunto_id=%s",
                (cid,),
            ).fetchone()[0]
            if n and int(n) > 0:
                return _conjunto_editar_redirect(token, "tiene_inmuebles")
            conn.execute("DELETE FROM conjuntos_visitante WHERE id=%s", (cid,))
            conn.commit()
        try:
            from app.petra_visitante.router import _conjunto_cache_bust
            _conjunto_cache_bust()
        except Exception:
            pass
    except Exception:
        return _conjunto_editar_redirect(token, "error")
    return _conjunto_editar_redirect(token, "eliminado")


@petra_panel_bp.post("/v2/conjuntos/<int:cid>/toggle-conectado")
def panel_v2_conjunto_toggle_conectado(cid):
    """Togglea el flag qr_instalado del conjunto. Marca/desmarca el chip
    'Conectado' en la lista. Devuelve el nuevo estado."""
    _check_token()
    from flask import jsonify
    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "UPDATE conjuntos_visitante "
                "   SET qr_instalado = NOT qr_instalado, "
                "       qr_instalado_en = CASE WHEN NOT qr_instalado "
                "                               THEN NOW() ELSE NULL END "
                " WHERE id = %s "
                " RETURNING qr_instalado, qr_instalado_en",
                (cid,),
            ).fetchone()
            conn.commit()
        if not row:
            return jsonify({"error": "not_found"}), 404
        return jsonify({
            "ok": True,
            "qr_instalado": bool(row[0]),
            "qr_instalado_en": row[1].isoformat() if row[1] else None,
        })
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[conjuntos] toggle conectado fallo")
        return jsonify({"error": "db_error"}), 500


@petra_panel_bp.get("/visitante/conjuntos/<int:cid>/qr")
def visitante_conjunto_qr(cid):
    """QR generator client-side para pegar en el edificio."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT id, codigo, nombre, ciudad FROM conjuntos_visitante "
            "WHERE id=%s", (cid,),
        ).fetchone()
    if not row:
        abort(404)
    conjunto = {"id": row[0], "codigo": row[1], "nombre": row[2],
                "ciudad": row[3] or ""}
    wa_phone = (os.environ.get("WA_PILOT_PHONE") or "").strip()
    # wa.me espera el número sin el signo + (ej. 573001234567).
    wa_phone_clean = wa_phone.lstrip("+").replace(" ", "")
    from urllib.parse import quote as _urlquote
    texto_prefill = (
        f"Estoy en el edificio {conjunto['nombre']} en "
        f"{conjunto['ciudad'] or 'Colombia'}. Cod: {conjunto['codigo']}"
    )
    wa_link = (f"https://wa.me/{wa_phone_clean}?text="
               f"{_urlquote(texto_prefill)}") if wa_phone_clean else ""
    return render_template(
        "petra_visitante_qr.html",
        conjunto=conjunto, token=token,
        wa_phone=wa_phone, wa_link=wa_link,
        texto_prefill=texto_prefill,
    )


@petra_panel_bp.get("/visitante/qrs/imprimir")
def visitante_qrs_imprimir():
    """Grilla imprimible con los QRs de todos los conjuntos activos."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    from urllib.parse import quote as _urlquote
    wa_phone = (os.environ.get("WA_PILOT_PHONE") or "").strip()
    wa_phone_clean = wa_phone.lstrip("+").replace(" ", "")
    with _db._conexion_directa(timeout=10) as conn:
        filas = _rows(conn,
            "SELECT id, codigo, nombre, ciudad FROM conjuntos_visitante "
            "ORDER BY codigo ASC")
    conjuntos = []
    for r in filas:
        nombre = r["nombre"]
        ciudad = r["ciudad"] or "Colombia"
        texto = (
            f"Estoy en el edificio {nombre} en {ciudad}. Cod: {r['codigo']}"
        )
        wa_link = (f"https://wa.me/{wa_phone_clean}?text={_urlquote(texto)}"
                   if wa_phone_clean else "")
        conjuntos.append({
            "id": r["id"], "codigo": r["codigo"], "nombre": nombre,
            "ciudad": r["ciudad"] or "", "wa_link": wa_link,
        })
    return render_template(
        "petra_visitante_qrs_imprimir.html",
        conjuntos=conjuntos, token=token, wa_phone=wa_phone,
    )


@petra_panel_bp.get("/visitante/conjuntos/<int:cid>/inmuebles")
def visitante_inmuebles(cid):
    """Lista + alta de inmuebles para un conjunto."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    flash = (request.args.get("flash") or "").strip()
    op_filtro = (request.args.get("op") or "todos").strip()
    estado_filtro = (request.args.get("estado") or "todos").strip()
    tipo_filtro = (request.args.get("tipo") or "todos").strip()

    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT id, codigo, nombre, ciudad FROM conjuntos_visitante "
            "WHERE id=%s", (cid,),
        ).fetchone()
        if not row:
            abort(404)
        conjunto = {"id": row[0], "codigo": row[1],
                    "nombre": row[2], "ciudad": row[3] or ""}

        where = ["conjunto_id=%s"]
        params = [cid]
        if op_filtro in ("arriendo", "venta"):
            where.append("operacion=%s")
            params.append(op_filtro)
        if estado_filtro == "activos":
            where.append("activo=TRUE")
        elif estado_filtro == "inactivos":
            where.append("activo=FALSE")
        if tipo_filtro in ("apartamento", "casa", "parqueadero",
                           "deposito", "habitacion", "local", "oficina"):
            where.append("tipo=%s")
            params.append(tipo_filtro)
        sql = (
            "SELECT id, tipo, nro, operacion, habitaciones, banos, m2, precio, "
            "       fuente, activo, creado_en, propietario_telefono, "
            "       gestionado_por_petra, propietario_telefono_original, "
            "       datos_confirmado_at, bienvenida_at, ofrecer_petra_at, "
            "       ofrecer_credito_at, mandato_at, es_inmobiliaria "
            "  FROM inmuebles_visitante "
            " WHERE " + " AND ".join(where) +
            " ORDER BY activo DESC, creado_en DESC"
        )
        inmuebles = _rows(conn, sql, tuple(params))

    # Enriquecer cada inmueble con etapa + wa.me URLs listas para los botones.
    for i in inmuebles:
        i["precio_fmt"] = _fmt_precio_cop(i.get("precio"))
        i["codigo"] = f"P{i['id']:04d}"
        i["conjunto_nombre"] = conjunto["nombre"]
        i["etapa"] = _etapa_inmueble(i)
        cel = _normalizar_celular_co(i.get("propietario_telefono"))
        i["celular_e164"] = cel
        i["celular_valido"] = bool(cel)
        # Pre-computar texto + wa_url para cada botón habilitado
        i["wa_confirmar"] = _wa_url(cel, _texto_confirmar_datos(i))
        i["wa_bienvenida"] = _wa_url(cel, _texto_bienvenida(i))
        i["wa_ofrecer_petra"] = _wa_url(cel, _texto_ofrecer_petra(i))
        i["wa_ofrecer_credito"] = _wa_url(cel, _texto_ofrecer_credito(i))
        # Imagen asociada a ofrecer_petra
        op = (i.get("operacion") or "").lower()
        if op == "venta":
            i["img_ofrecer"] = _IMG_ETAPA['ofrecer_petra_venta']
            i["img_ofrecer_nombre"] = "venta.webp"
        else:
            i["img_ofrecer"] = _IMG_ETAPA['ofrecer_petra_arriendo']
            i["img_ofrecer_nombre"] = "arriendo.webp"
        i["img_credito"] = _IMG_ETAPA['ofrecer_credito']

    # Filtro por etapa (query param ?etapa=...). Si está, filtra en memoria.
    etapa_filtro = (request.args.get("etapa") or "").strip()
    if etapa_filtro:
        inmuebles = [i for i in inmuebles if i["etapa"] == etapa_filtro]

    # Contadores por etapa para los chips (sobre el universo activo).
    cont = {k: 0 for k in (
        'pendiente_confirmar', 'confirmado_sin_datos', 'confirmado_completo',
        'post_bienvenida', 'post_petra', 'post_credito', 'mandato',
    )}
    with _db._conexion_directa(timeout=10) as conn:
        all_rows = _rows(conn,
            """SELECT activo, precio, m2,
                      datos_confirmado_at, bienvenida_at,
                      ofrecer_petra_at, ofrecer_credito_at, mandato_at
                 FROM inmuebles_visitante WHERE conjunto_id=%s""", (cid,))
    for r in all_rows:
        e = _etapa_inmueble(r)
        if e in cont:
            cont[e] += 1

    return render_template(
        "petra_visitante_inmuebles.html",
        conjunto=conjunto, inmuebles=inmuebles, token=token, flash=flash,
        op_filtro=op_filtro, estado_filtro=estado_filtro,
        tipo_filtro=tipo_filtro,
        etapa_filtro=etapa_filtro, cont=cont,
    )


def _parse_int_or_none(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


@petra_panel_bp.post("/visitante/conjuntos/<int:cid>/inmuebles/nuevo")
def visitante_inmueble_nuevo(cid):
    _check_token()
    token = (request.form.get("token") or "").strip()
    nro = (request.form.get("nro") or "").strip()
    operacion = (request.form.get("operacion") or "").strip()
    tipo = (request.form.get("tipo") or "apartamento").strip().lower()
    hab = _parse_int_or_none(request.form.get("habitaciones"))
    banos = _parse_int_or_none(request.form.get("banos"))
    m2 = _parse_int_or_none(request.form.get("m2"))
    precio = _parse_int_or_none(request.form.get("precio"))
    tel = (request.form.get("propietario_telefono") or "").strip() or None

    tipos_validos = {"apartamento", "casa", "oficina", "parqueadero",
                      "deposito", "habitacion", "local"}
    if tipo not in tipos_validos:
        tipo = "apartamento"

    def _back(flash):
        ref = (request.headers.get("Referer") or "")
        if "/v2/inmuebles" in ref:
            return redirect(url_for("petra_panel.panel_v2_inmuebles",
                                    cid=cid, token=token) + "&flash=" + flash)
        return redirect(url_for("petra_panel.visitante_inmuebles",
                                cid=cid, token=token, flash=flash))
    if operacion not in ("arriendo", "venta"):
        return _back("falta_campo")
    if precio is None or precio < 0:
        precio = 0
    if not nro:
        nro = "(sin especificar)"
    for v in (hab, banos, m2):
        if v is not None and v < 0:
            return _back("valores_invalidos")
    try:
        with _db._conexion_directa(timeout=10) as conn:
            conn.execute(
                "INSERT INTO inmuebles_visitante "
                "(conjunto_id, tipo, nro, operacion, habitaciones, banos, m2, "
                " precio, propietario_telefono, fuente, activo) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'petra', TRUE)",
                (cid, tipo, nro, operacion, hab, banos, m2, precio, tel),
            )
            conn.commit()
    except Exception:
        return _back("error")
    return _back("creado")


@petra_panel_bp.post("/visitante/inmuebles/<int:iid>/editar")
def visitante_inmueble_editar(iid):
    _check_token()
    token = (request.form.get("token") or "").strip()
    nro = (request.form.get("nro") or "").strip()
    operacion = (request.form.get("operacion") or "").strip()
    tipo = (request.form.get("tipo") or "").strip().lower()
    hab = _parse_int_or_none(request.form.get("habitaciones"))
    banos = _parse_int_or_none(request.form.get("banos"))
    m2 = _parse_int_or_none(request.form.get("m2"))
    precio = _parse_int_or_none(request.form.get("precio"))
    tel = (request.form.get("propietario_telefono") or "").strip() or None

    if operacion not in ("arriendo", "venta"):
        return redirect(request.referrer or url_for(
            "petra_panel.visitante_conjuntos", token=token))
    tipos_validos = {"apartamento", "casa", "oficina", "parqueadero",
                     "deposito", "habitacion", "local"}
    if tipo not in tipos_validos:
        tipo = None  # no cambiamos si viene vacio o invalido
    if not nro:
        nro = "(sin especificar)"
    if precio is None or precio < 0:
        precio = 0
    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "SELECT conjunto_id FROM inmuebles_visitante WHERE id=%s",
                (iid,),
            ).fetchone()
            if not row:
                abort(404)
            cid = row[0]
            if tipo is None:
                conn.execute(
                    "UPDATE inmuebles_visitante SET nro=%s, operacion=%s, "
                    "habitaciones=%s, banos=%s, m2=%s, precio=%s, "
                    "propietario_telefono=%s WHERE id=%s",
                    (nro, operacion, hab, banos, m2, precio, tel, iid),
                )
            else:
                conn.execute(
                    "UPDATE inmuebles_visitante SET nro=%s, operacion=%s, "
                    "tipo=%s, habitaciones=%s, banos=%s, m2=%s, precio=%s, "
                    "propietario_telefono=%s WHERE id=%s",
                    (nro, operacion, tipo, hab, banos, m2, precio, tel, iid),
                )
            conn.commit()
    except Exception:
        return redirect(request.referrer or url_for(
            "petra_panel.visitante_conjuntos", token=token))
    return _inmueble_back(cid, token, "editado")


@petra_panel_bp.post("/v2/inmuebles/eliminar-bulk")
def panel_v2_inmuebles_eliminar_bulk():
    """Elimina varios inmuebles por ID. Body: ids=1,2,3 o form[ids][]."""
    _check_token()
    from flask import jsonify
    raw = (request.form.get("ids") or "").strip()
    ids = []
    if raw:
        for p in raw.split(","):
            p = p.strip()
            if p.isdigit():
                ids.append(int(p))
    else:
        for v in request.form.getlist("ids[]"):
            if str(v).isdigit():
                ids.append(int(v))
    if not ids:
        return jsonify({"ok": False, "error": "sin_ids"}), 400
    try:
        with _db._conexion_directa(timeout=15) as conn:
            cur = conn.execute(
                "DELETE FROM inmuebles_visitante WHERE id = ANY(%s)", (ids,))
            n = cur.rowcount if hasattr(cur, "rowcount") else len(ids)
            conn.commit()
        return jsonify({"ok": True, "eliminados": n})
    except Exception as e:
        import logging as _lg
        _lg.getLogger(__name__).exception("[inmuebles bulk eliminar] fallo")
        return jsonify({"ok": False, "error": str(e)}), 500


@petra_panel_bp.post("/visitante/inmuebles/<int:iid>/eliminar")
def visitante_inmueble_eliminar(iid):
    """Elimina DEFINITIVAMENTE un inmueble (DELETE, no toggle).
    Vs 'Desactivar' (inactivo pero vive en la base), esto borra la fila
    y no se puede deshacer. Doble confirm en el frontend."""
    _check_token()
    token = (request.form.get("token") or "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT conjunto_id FROM inmuebles_visitante WHERE id=%s",
            (iid,)).fetchone()
        if not row:
            abort(404)
        cid = row[0]
        conn.execute("DELETE FROM inmuebles_visitante WHERE id=%s", (iid,))
        conn.commit()
    return _inmueble_back(cid, token, "eliminado")


def _inmueble_back(cid, token, flash):
    """Redirect smart por Referer: vuelve a /v2/inmuebles?cid= o al v1."""
    ref = (request.headers.get("Referer") or "")
    if "/v2/inmuebles" in ref:
        base = url_for("petra_panel.panel_v2_inmuebles", token=token)
        sep = "&" if "?" in base else "?"
        return redirect(f"{base}{sep}cid={cid}&flash={flash}")
    return redirect(url_for("petra_panel.visitante_inmuebles",
                            cid=cid, token=token, flash=flash))


@petra_panel_bp.get("/visitante/inmuebles/<int:iid>/confirmar-y-ir")
def visitante_inmueble_confirmar_y_ir(iid):
    """Marca datos_confirmado_at y redirige a wa.me en un solo request.
    El `<a target=_blank>` del botón apunta acá: el browser hace GET,
    el server marca el timestamp y responde 302 → wa.me. Garantiza que
    el inmueble avance de etapa antes de que WhatsApp abra.
    """
    _check_token()
    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "SELECT id, propietario_telefono, tipo, nro, operacion, "
                "       conjunto_id "
                "  FROM inmuebles_visitante WHERE id = %s", (iid,)
            ).fetchone()
            if not row:
                abort(404)
            inm = {"id": row[0], "propietario_telefono": row[1],
                   "tipo": row[2], "nro": row[3], "operacion": row[4],
                   "conjunto_id": row[5]}
            # Conjunto nombre (para texto wa.me).
            cv = conn.execute(
                "SELECT nombre FROM conjuntos_visitante WHERE id = %s",
                (row[5],)).fetchone()
            inm["conjunto_nombre"] = cv[0] if cv else ""
            conn.execute(
                "UPDATE inmuebles_visitante "
                "   SET datos_confirmado_at = NOW() WHERE id=%s", (iid,))
            conn.commit()
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception(
            "[confirmar-y-ir] fallo iid=%s", iid)
        # Igual intentamos abrir WA aunque falle el marcado.
    try:
        cel = _normalizar_celular_co(inm.get("propietario_telefono"))
        wa_url = _wa_url(cel, _texto_confirmar_datos(inm)) if cel else ""
    except Exception:
        wa_url = ""
    if not wa_url:
        return redirect(request.referrer or "/")
    return redirect(wa_url, code=302)


@petra_panel_bp.post("/visitante/inmuebles/<int:iid>/confirmar-datos")
def visitante_inmueble_confirmar_datos(iid):
    """Marca el inmueble como 'datos confirmados' (sello manual del admin).
    Avanza la etapa de 'confirmar_datos' → 'bienvenida' aunque falte
    precio/m2. Luego el pipeline V2 lo tomará para oferta_servicio."""
    _check_token()
    token = (request.form.get("token") or "").strip()
    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "SELECT conjunto_id FROM inmuebles_visitante WHERE id=%s",
                (iid,)).fetchone()
            if not row:
                abort(404)
            cid = row[0]
            conn.execute(
                "UPDATE inmuebles_visitante "
                "   SET datos_confirmado_at = NOW() WHERE id=%s", (iid,))
            conn.commit()
    except Exception:
        return redirect(request.referrer or url_for(
            "petra_panel.visitante_conjuntos", token=token))
    return _inmueble_back(cid, token, "datos_ok")


# Mapeo slot → (env var del template, columna timestamp a marcar).
# Todos los slots pueden mandar plantilla si está configurada; si no hay
# plantilla aprobada ni config, cae a "sólo marcar la columna *_at".
_PIPELINE_SLOTS = {
    "bienvenida":      ("PETRA_TPL_BIENVENIDA",       "bienvenida_at"),
    "confirmar_datos": ("PETRA_TPL_PEDIR_DATOS",      "datos_confirmado_at"),
    "oferta_servicio": ("PETRA_TPL_OFRECER_SERVICIO", "ofrecer_petra_at"),
    "oferta_credito":  ("PETRA_TPL_OFRECER_CREDITO",  "ofrecer_credito_at"),
}

_PIPELINE_SLOTS_LBL = {
    "bienvenida":      "👋 Bienvenida",
    "confirmar_datos": "✅ Confirmar datos",
    "oferta_servicio": "🏡 Oferta de servicio",
    "oferta_credito":  "💳 Oferta de crédito",
}


_PIPELINE_SLOT_KEYWORDS = {
    "bienvenida":      ("bienvenida",),
    "confirmar_datos": ("pedir_datos", "confirmar_datos", "datos"),
    "oferta_servicio": ("inmobiliaria", "servicio", "ofrecer_servicio"),
    "oferta_credito":  ("credito", "credit"),
}


def _pipeline_tpl_get(slot):
    """Devuelve el nombre de plantilla configurado para ese slot.
    Orden:
      1. template_slots (Activados tab — fuente principal).
      2. meta.pipeline_tpl_<slot>  (legacy UI Pipeline).
      3. env var (PETRA_TPL_*).
      4. Auto-match: primera plantilla APPROVED cuyo nombre contenga una
         de las keywords del slot.
    """
    # 1. Activados (template_slots) — mapear el nombre del slot pipeline
    #    al nombre del slot en template_slots.
    activados_slot = _PIPELINE_TO_ACTIVADOS_SLOT.get(slot)
    if activados_slot:
        try:
            with _db._conexion_directa(timeout=5) as conn:
                row = conn.execute(
                    "SELECT template_name FROM template_slots WHERE slot = %s",
                    (activados_slot,)).fetchone()
                if row and row[0]:
                    return row[0].strip()
        except Exception:
            pass
    # 2. meta.pipeline_tpl_* legacy
    try:
        with _db._conexion_directa(timeout=5) as conn:
            row = conn.execute(
                "SELECT valor FROM meta WHERE clave = %s",
                (f"pipeline_tpl_{slot}",)).fetchone()
            if row and row[0]:
                return row[0].strip()
    except Exception:
        pass
    env_var = (_PIPELINE_SLOTS.get(slot) or (None, None))[0]
    if env_var:
        val = (os.environ.get(env_var) or "").strip()
        if val:
            return val
    # Auto-match: busca entre plantillas aprobadas por keyword del slot.
    try:
        keywords = _PIPELINE_SLOT_KEYWORDS.get(slot, ())
        if keywords:
            lista, _err = _meta_fetch_templates(force=False)
            for t in (lista or []):
                if (t.get("status") or "").lower() != "approved":
                    continue
                name = (t.get("name") or "").lower()
                if any(k in name for k in keywords):
                    return t.get("name") or ""
    except Exception:
        pass
    return ""


def _reescribir_media_url_para_meta(url):
    """Normaliza la URL de media para que Meta pueda descargarla:
    - Si es un path relativo (/static/...), le antepone el host actual.
    - Si apunta a GitHub raw, la reescribe a nuestro proxy /petra-media/*
      para forzar el Content-Type correcto.
    Otras URLs absolutas HTTPS se devuelven tal cual.
    """
    if not url:
        return url

    def _base_url():
        base = (os.environ.get("PETRA_MEDIA_PROXY_BASE") or "").strip()
        if base:
            return base.rstrip("/")
        try:
            from flask import request as _req
            base = (_req.host_url or "").rstrip("/")
            if base:
                return base
        except Exception:
            pass
        return (os.environ.get("PUBLIC_BASE_URL") or
                "https://panel.soypetra.com").rstrip("/")

    # Path relativo → absolutizar
    if url.startswith("/"):
        return _base_url() + url

    marker = "raw.githubusercontent.com/"
    if marker not in url:
        return url
    try:
        tail = url.split(marker, 1)[1]
        parts = tail.split("/", 3)
        if len(parts) < 4:
            return url
        _owner, _repo, _branch, path = parts
        # Prioridad: PETRA_MEDIA_PROXY_BASE (override explícito) →
        # host actual (request) → PUBLIC_BASE_URL → default prod.
        base = (os.environ.get("PETRA_MEDIA_PROXY_BASE") or "").strip()
        if not base:
            try:
                from flask import request as _req
                base = (_req.host_url or "").rstrip("/")
            except Exception:
                base = ""
        if not base:
            base = (os.environ.get("PUBLIC_BASE_URL") or
                    "https://panel.soypetra.com").rstrip("/")
        base = base.rstrip("/")
        return f"{base}/petra-media/{path}"
    except Exception:
        return url


def _sample_inmueble_conjunto():
    """Devuelve (inmueble_dict, conjunto_dict) de un caso real de la DB
    para usar como ejemplo al someter templates a Meta. Devuelve (None, None)
    si no hay datos."""
    try:
        with _db._conexion_directa(timeout=5) as conn:
            cols_i = ("id", "tipo", "operacion", "habitaciones", "banos",
                      "m2", "precio", "propietario_telefono", "nro")
            cols_c = ("id", "codigo", "nombre", "ciudad")
            row = conn.execute(
                "SELECT iv.id, iv.tipo, iv.operacion, iv.habitaciones, iv.banos, "
                "       iv.m2, iv.precio, iv.propietario_telefono, iv.nro, "
                "       cv.id AS cid, cv.codigo AS ccodigo, "
                "       cv.nombre AS cnombre, cv.ciudad AS cciudad "
                "  FROM inmuebles_visitante iv "
                "  JOIN conjuntos_visitante cv ON cv.id = iv.conjunto_id "
                " WHERE iv.activo = TRUE "
                " ORDER BY iv.id ASC LIMIT 1").fetchone()
            if not row:
                return None, None
            inm = dict(zip(cols_i, row[:9]))
            conj = dict(zip(cols_c, row[9:]))
            inm["conjunto_nombre"] = conj.get("nombre")
            inm["conjunto_id"] = conj.get("id")
            return inm, conj
    except Exception:
        return None, None


def _resolver_ejemplo_boton_url(b):
    """Devuelve el texto que reemplaza {{1}} en la URL de un botón URL.
    Prioridad:
      1. preset_id reconocido → genera desde DB real.
      2. Campo 'ejemplo' estático del botón.
      3. Fallback genérico.
    """
    preset = (b.get("preset_id") or "").strip()
    if preset == "qr_conjunto":
        _inm, conj = _sample_inmueble_conjunto()
        if conj and conj.get("nombre"):
            ciudad = conj.get("ciudad") or "Colombia"
            codigo = conj.get("codigo") or "0001"
            return f"Estoy en el edificio {conj['nombre']} en {ciudad}. Cod: {codigo}"
    ej = (b.get("ejemplo") or "").strip()
    if ej:
        return ej
    return "ejemplo"


def _build_kapso_send_components(tpl, inmueble):
    """Arma el array `components` para enviar un template vía Kapso/Meta.

    - Si el template tiene header multimedia (image/video/document), agrega
      un header component con el link al archivo.
    - Si el template tiene variables {{N}} en el body, agrega un body
      component con parameters resolvidos por el inmueble.
    """
    comps = []
    header = tpl.get("header") or {}
    htype = (header.get("type") or "").lower()
    hurl = (header.get("url") or "").strip()
    if htype in ("image", "video", "document") and hurl:
        # Reescribir URLs de GitHub raw a nuestro proxy /petra-media/* porque
        # GitHub devuelve application/octet-stream y Meta rechaza (131053).
        # Nuestro proxy fuerza Content-Type por extensión.
        rewritten = _reescribir_media_url_para_meta(hurl)
        comps.append({
            "type": "header",
            "parameters": [{
                "type": htype,
                htype: {"link": rewritten},
            }],
        })
    # Body con variables
    body_text = (tpl.get("body") or "")
    variables = tpl.get("variables") or []
    import re as _re_vars
    n_ph = len(set(_re_vars.findall(r"\{\{\s*(\d+)\s*\}\}", body_text)))
    if n_ph:
        conj_nombre = inmueble.get("conjunto_nombre") or ""
        params = []
        for i in range(n_ph):
            v = variables[i] if i < len(variables) else {}
            source = v.get("source") or ""
            if source:
                try:
                    val = _var_value_for(inmueble, source, conj_nombre)
                except Exception:
                    val = v.get("ejemplo") or v.get("label") or "ejemplo"
            else:
                val = v.get("ejemplo") or v.get("label") or "ejemplo"
            if not val or str(val).strip() in ("", "—"):
                val = conj_nombre or "ejemplo"
            params.append({"type": "text", "text": str(val)})
        comps.append({"type": "body", "parameters": params})
    return comps or None


def _pipeline_tpl_set(slot, name):
    name = (name or "").strip()
    with _db._conexion_directa(timeout=5) as conn:
        conn.execute(
            "INSERT INTO meta (clave, valor) VALUES (%s, %s) "
            "ON CONFLICT (clave) DO UPDATE "
            "   SET valor = EXCLUDED.valor, actualizado = NOW()",
            (f"pipeline_tpl_{slot}", name))
        conn.commit()


@petra_panel_bp.post("/v2/inmuebles/<int:iid>/retroceder-etapa")
def v2_inmuebles_retroceder_etapa(iid):
    """Vuelve un inmueble una etapa hacia atrás en el pipeline.

    Setea a NULL el timestamp de la etapa actual. Como _etapa_inmueble_v2
    deriva el stage de los timestamps (primera match gana, de más
    avanzada a menos), limpiar el último hace que el inmueble "caiga" a
    la etapa anterior sin tocar nada más.

    Mapeo etapa_actual → columna a limpiar:
      proceso_venta / proceso_arriendo → mandato_at
      oferta_credito → ofrecer_credito_at
      oferta_servicio → ofrecer_petra_at
      confirmar_datos → datos_confirmado_at
      bienvenida → bienvenida_at
      no_publicar → (no se usa, se maneja con activo)
      nuevo → no-op
    """
    _check_token()
    from flask import jsonify
    _COL_POR_ETAPA = {
        'proceso_venta':    'mandato_at',
        'proceso_arriendo': 'mandato_at',
        'oferta_credito':   'ofrecer_credito_at',
        'oferta_servicio':  'ofrecer_petra_at',
        'confirmar_datos':  'datos_confirmado_at',
        'bienvenida':       'bienvenida_at',
    }
    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "SELECT id, activo, operacion, bienvenida_at, "
                "       datos_confirmado_at, ofrecer_petra_at, "
                "       ofrecer_credito_at, mandato_at "
                "  FROM inmuebles_visitante WHERE id = %s", (iid,)
            ).fetchone()
            if not row:
                return jsonify({"error": "no_encontrado"}), 404
            inm = {
                "id": row[0], "activo": row[1], "operacion": row[2],
                "bienvenida_at": row[3], "datos_confirmado_at": row[4],
                "ofrecer_petra_at": row[5], "ofrecer_credito_at": row[6],
                "mandato_at": row[7],
            }
            etapa = _etapa_inmueble_v2(inm)
            col = _COL_POR_ETAPA.get(etapa)
            if not col:
                return jsonify({"ok": False, "etapa_actual": etapa,
                                "nota": "sin etapa previa"}), 200
            conn.execute(
                f"UPDATE inmuebles_visitante SET {col} = NULL "
                f" WHERE id = %s", (iid,))
            conn.commit()
            inm[col] = None
            etapa_nueva = _etapa_inmueble_v2(inm)
            return jsonify({"ok": True, "etapa_anterior": etapa,
                            "etapa_nueva": etapa_nueva, "columna": col})
    except Exception as e:
        import logging as _lg
        _lg.getLogger(__name__).exception("[retroceder-etapa] fallo iid=%s", iid)
        return jsonify({"error": "db error", "detalle": str(e)}), 500


@petra_panel_bp.post("/v2/inmuebles/enviar-etapa")
def v2_inmuebles_enviar_etapa():
    """Envía la plantilla correspondiente al slot indicado a los inmuebles
    seleccionados (vía Kapso). Marca la columna *_at al tener éxito.

    JSON body: {"slot":"bienvenida"|"oferta_servicio"|"oferta_credito",
                "ids":[1,2,3], "token":"..."}
    """
    _check_token()
    from flask import jsonify
    data = request.get_json(silent=True) or {}
    slot = (data.get("slot") or "").strip()
    ids = data.get("ids") or []
    if slot not in _PIPELINE_SLOTS:
        return jsonify({"error": "slot_invalido"}), 400
    try:
        ids = [int(x) for x in ids if str(x).strip()]
    except Exception:
        return jsonify({"error": "ids_invalidos"}), 400
    if not ids:
        return jsonify({"error": "sin_ids"}), 400

    env_var, col_at = _PIPELINE_SLOTS[slot]
    ok, fallos, sin_tel = [], [], []
    tpl_name = _pipeline_tpl_get(slot)

    # Teléfono de envío por slot: viene del dropdown "Envío por" en la
    # pestaña Activados. Si está en NULL ("Ninguno") → rechazamos la
    # operación. No marcamos timestamp para no mentir en el funnel: un
    # inmueble que avanza de etapa sin que nada se haya enviado ni
    # contactado manualmente es dato falso. El admin que quiera avanzar
    # etapa a mano usa el botón "↩ Atrás" / editar directo.
    _slots_full = _leer_slots_full()
    _slot_ui = _PIPELINE_TO_ACTIVADOS_SLOT.get(slot, slot)
    _slot_cfg = _slots_full.get(_slot_ui) or {}
    phone_override = (_slot_cfg.get("phone_number_id") or "").strip() or None
    if not phone_override:
        return jsonify({"error": "slot_sin_telefono",
                        "slot": slot,
                        "nota": "El slot está configurado en 'Ninguno' en "
                                "Templates → Activados. Asigná un número de "
                                "envío antes de disparar plantillas."}), 400
    if not tpl_name:
        return jsonify({"error": "slot_sin_template",
                        "slot": slot,
                        "nota": "El slot no tiene template asignado."}), 400
    # Idioma: busca el real de la plantilla en Kapso (match por nombre).
    # Fallback env PETRA_TPL_LANG, luego 'es'.
    lang = (os.environ.get("PETRA_TPL_LANG") or "").strip()
    try:
        lista, _e = _meta_fetch_templates(force=False)
        for t in (lista or []):
            if (t.get("name") or "") == tpl_name:
                lang = (t.get("idioma") or t.get("language") or lang or "es")
                break
    except Exception:
        pass
    if not lang:
        lang = "es"

    from app import petra_kapso as _k
    if not _k._is_ready():
        return jsonify({"error": "kapso_no_listo"}), 503

    # Cargar el template local por nombre para armar los components de envío
    # (header media + body variables).
    tpl_local = _tmpl_by_name(tpl_name) or {}

    # Resolver datos de todos los inmuebles de una vez (una query).
    with _db._conexion_directa(timeout=20) as conn:
        rows = conn.execute(
            "SELECT iv.id, iv.propietario_telefono, iv.tipo, iv.operacion, "
            "       iv.habitaciones, iv.banos, iv.m2, iv.precio, "
            "       iv.conjunto_id, "
            "       cv.nombre AS conjunto_nombre "
            "  FROM inmuebles_visitante iv "
            "  LEFT JOIN conjuntos_visitante cv ON cv.id = iv.conjunto_id "
            " WHERE iv.id = ANY(%s)", (ids,)).fetchall()
    cols = ("id","propietario_telefono","tipo","operacion",
            "habitaciones","banos","m2","precio",
            "conjunto_id","conjunto_nombre")
    inmueble_por_id = {r[0]: dict(zip(cols, r)) for r in rows}

    # Pre-chequeo de ids sin teléfono (sin gastar envíos).
    ids_con_tel = []
    for iid in ids:
        inm = inmueble_por_id.get(iid) or {}
        tel = (inm.get("propietario_telefono") or "").strip()
        if not tel:
            sin_tel.append(iid)
        else:
            ids_con_tel.append(iid)

    # Separación entre envíos para no saturar Kapso/Meta.
    DELAY_ENTRE_ENVIOS_S = 2
    # Umbral para disparar en background: por encima de este número, el user
    # no espera; los envíos salen en segundo plano con el espaciado.
    UMBRAL_BACKGROUND = 5

    def _enviar_uno(iid, conn):
        """Envía 1 bienvenida y actualiza DB. Devuelve (ok, result_dict)."""
        inm = inmueble_por_id.get(iid) or {}
        tel = (inm.get("propietario_telefono") or "").strip()
        conj = inm.get("conjunto_id")
        # Dedupe por (teléfono, conjunto): si ya le mandamos este slot a
        # ese propietario en este conjunto (en OTRO inmueble suyo), no
        # repetimos — solo marcamos el timestamp localmente para avanzar
        # la etapa, sin gastar un envío ni spamear al propietario con el
        # mismo mensaje por cada inmueble.
        if conj and tel:
            _dup = conn.execute(
                f"SELECT id FROM inmuebles_visitante "
                f" WHERE propietario_telefono = %s "
                f"   AND conjunto_id = %s "
                f"   AND id <> %s "
                f"   AND {col_at} IS NOT NULL "
                f" LIMIT 1",
                (tel, conj, iid),
            ).fetchone()
            if _dup:
                conn.execute(
                    f"UPDATE inmuebles_visitante SET {col_at} = NOW() "
                    f" WHERE id = %s", (iid,))
                return True, {"id": iid, "dedupe": True,
                              "ya_enviado_a_inm": _dup[0]}
        comps = _build_kapso_send_components(tpl_local, inm)
        r = _k.send_template(tel, tpl_name, language=lang, components=comps,
                             phone_number_id_override=phone_override)
        if not r.get("ok"):
            return False, {"id": iid, "status": r.get("status"),
                           "body": str(r.get("body"))[:300]}
        conn.execute(
            f"UPDATE inmuebles_visitante SET {col_at} = NOW() "
            f" WHERE id = %s", (iid,))
        wamid = r.get("message_id")
        if wamid:
            try:
                conn.execute(
                    "INSERT INTO petra_bienvenidas_enviadas "
                    "  (wamid, telefono, conjunto_id, inmueble_id, template_name) "
                    "VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (wamid) DO NOTHING",
                    (wamid, tel, inm.get("conjunto_id"), iid, tpl_name),
                )
            except Exception as e:
                _lg.getLogger(__name__).warning(
                    "[enviar-etapa] tracking bienvenida fallo wamid=%s: %s",
                    wamid, e)
        return True, {"id": iid, "message_id": wamid}

    # Caso ≤N: sync, user espera. Envío con delay entre cada uno.
    if len(ids_con_tel) <= UMBRAL_BACKGROUND:
        import time as _time
        with _db._conexion_directa(timeout=60) as conn:
            # autocommit: cada INSERT/UPDATE se publica al instante. Fix de
            # race condition: los status events (sent/delivered) de Kapso
            # llegan mientras el batch todavía corre, y necesitan ver la
            # fila de petra_bienvenidas_enviadas YA commitada para marcar
            # el estado. Sin esto, solo el último envío quedaba sincronizado.
            conn.autocommit = True
            for i, iid in enumerate(ids_con_tel):
                if i > 0:
                    _time.sleep(DELAY_ENTRE_ENVIOS_S)
                exito, res = _enviar_uno(iid, conn)
                (ok if exito else fallos).append(res)
        return jsonify({
            "slot": slot, "template": tpl_name,
            "ok": ok, "fallos": fallos, "sin_telefono": sin_tel,
            "total": len(ids), "encolado": False,
        })

    # Caso >N: background. Respondemos inmediato; envíos salen en orden.
    def _enviar_batch_bg(iids_para_enviar):
        import time as _time
        try:
            with _db._conexion_directa(timeout=60) as conn:
                # autocommit: ver comentario arriba — los status events de
                # Kapso llegan en vivo mientras el batch corre.
                conn.autocommit = True
                for i, iid in enumerate(iids_para_enviar):
                    if i > 0:
                        _time.sleep(DELAY_ENTRE_ENVIOS_S)
                    try:
                        _enviar_uno(iid, conn)
                    except Exception:
                        _lg.getLogger(__name__).exception(
                            "[enviar-etapa bg] fallo envío iid=%s", iid)
        except Exception:
            _lg.getLogger(__name__).exception(
                "[enviar-etapa bg] batch fallo")

    import threading as _th
    _th.Thread(target=_enviar_batch_bg,
               args=(list(ids_con_tel),),
               daemon=True).start()
    minutos = round(len(ids_con_tel) * DELAY_ENTRE_ENVIOS_S / 60, 1)
    return jsonify({
        "slot": slot, "template": tpl_name,
        "ok": [], "fallos": [], "sin_telefono": sin_tel,
        "total": len(ids),
        "encolado": True,
        "encolados": len(ids_con_tel),
        "delay_segundos": DELAY_ENTRE_ENVIOS_S,
        "tiempo_estimado_min": minutos,
        "mensaje": (f"{len(ids_con_tel)} bienvenidas encoladas, saliendo "
                    f"cada {DELAY_ENTRE_ENVIOS_S}s "
                    f"(~{minutos} min total)."),
    })


@petra_panel_bp.post("/visitante/inmuebles/<int:iid>/toggle")
def visitante_inmueble_toggle(iid):
    _check_token()
    token = (request.form.get("token") or "").strip()
    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "SELECT conjunto_id, activo FROM inmuebles_visitante "
                "WHERE id=%s", (iid,),
            ).fetchone()
            if not row:
                abort(404)
            cid = row[0]
            conn.execute(
                "UPDATE inmuebles_visitante SET activo = NOT activo "
                "WHERE id=%s", (iid,),
            )
            conn.commit()
    except Exception:
        return redirect(request.referrer or url_for(
            "petra_panel.visitante_conjuntos", token=token))
    return _inmueble_back(cid, token, "toggled")


@petra_panel_bp.post("/visitante/inmuebles/<int:iid>/toggle-gestion")
def visitante_inmueble_toggle_gestion(iid):
    """Toggle del flag gestionado_por_petra.
    - FALSE → TRUE: guarda propietario_telefono actual en
      propietario_telefono_original y lo reemplaza por PETRA_OPERADOR_PHONE.
    - TRUE → FALSE: restaura propietario_telefono desde el original y
      limpia la columna de backup.
    """
    _check_token()
    token = (request.form.get("token") or "").strip()
    operador = (os.environ.get("PETRA_OPERADOR_PHONE") or "").strip()
    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "SELECT conjunto_id, gestionado_por_petra, propietario_telefono, "
                "       propietario_telefono_original "
                "FROM inmuebles_visitante WHERE id=%s", (iid,),
            ).fetchone()
            if not row:
                abort(404)
            cid_conj, gestionado, prop_actual, prop_orig = row
            if not gestionado:
                # FALSE → TRUE
                if not operador:
                    return _inmueble_back(cid_conj, token, "falta_operador_env")
                conn.execute(
                    "UPDATE inmuebles_visitante "
                    "   SET gestionado_por_petra = TRUE, "
                    "       propietario_telefono_original = COALESCE(propietario_telefono_original, propietario_telefono), "
                    "       propietario_telefono = %s "
                    " WHERE id = %s",
                    (operador, iid),
                )
            else:
                # TRUE → FALSE: restaurar el original si lo hay
                conn.execute(
                    "UPDATE inmuebles_visitante "
                    "   SET gestionado_por_petra = FALSE, "
                    "       propietario_telefono = COALESCE(propietario_telefono_original, propietario_telefono), "
                    "       propietario_telefono_original = NULL "
                    " WHERE id = %s",
                    (iid,),
                )
            conn.commit()
    except Exception:
        return redirect(request.referrer or url_for(
            "petra_panel.visitante_conjuntos", token=token))
    return _inmueble_back(cid_conj, token, "gestion_toggled")


@petra_panel_bp.post("/visitante/inmuebles/<int:iid>/toggle-inmobiliaria")
def visitante_inmueble_toggle_inmobiliaria(iid):
    """Toggle del flag es_inmobiliaria. Solo marca/desmarca; no toca
    teléfonos. Para taguear comercialmente."""
    _check_token()
    token = (request.form.get("token") or "").strip()
    cid_conj = None
    try:
        with _db._conexion_directa(timeout=10) as conn:
            row = conn.execute(
                "SELECT conjunto_id FROM inmuebles_visitante WHERE id=%s",
                (iid,),
            ).fetchone()
            if not row:
                abort(404)
            cid_conj = row[0]
            conn.execute(
                "UPDATE inmuebles_visitante "
                "   SET es_inmobiliaria = NOT es_inmobiliaria "
                " WHERE id=%s", (iid,),
            )
            conn.commit()
    except Exception:
        return redirect(request.referrer or url_for(
            "petra_panel.visitante_conjuntos", token=token))
    return _inmueble_back(cid_conj, token, "inmob_toggled")


@petra_panel_bp.get("/v2/demanda")
def panel_v2_demanda():
    """v2: Demanda — interesados que llegaron vía QR y pidieron contacto."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    conj_filtro = (request.args.get("conjunto") or "").strip()
    estado_filtro = (request.args.get("estado") or "").strip()
    where = []
    params = []
    if conj_filtro.isdigit():
        where.append("i.conjunto_id = %s")
        params.append(int(conj_filtro))
    if estado_filtro in ("enviado", "respondido", "cerrado"):
        where.append("i.estado = %s")
        params.append(estado_filtro)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    with _db._conexion_directa(timeout=10) as conn:
        rows = _rows(conn,
            "SELECT i.id, i.creado_en, i.interesado_telefono, "
            "       i.interesado_nombre, i.interesado_username, "
            "       i.conjunto_id, cv.codigo AS conjunto_codigo, "
            "       cv.nombre AS conjunto_nombre, i.inmueble_ids, "
            "       i.estado, i.actualizado_en, "
            "       (SELECT array_agg(iv.nro ORDER BY iv.nro) "
            "          FROM inmuebles_visitante iv "
            "         WHERE iv.id = ANY(i.inmueble_ids)) AS inmueble_nros "
            "  FROM petra_interesados_qr i "
            "  LEFT JOIN conjuntos_visitante cv ON cv.id = i.conjunto_id "
            + where_sql +
            " ORDER BY i.creado_en DESC LIMIT 500",
            tuple(params))
        conjuntos = _rows(conn,
            "SELECT id, codigo, nombre FROM conjuntos_visitante "
            " WHERE id IN (SELECT DISTINCT conjunto_id FROM petra_interesados_qr "
            "              WHERE conjunto_id IS NOT NULL) "
            " ORDER BY codigo")
    # Contadores por estado
    n_total = len(rows)
    n_enviado = sum(1 for r in rows if r.get("estado") == "enviado")
    n_respondido = sum(1 for r in rows if r.get("estado") == "respondido")
    n_cerrado = sum(1 for r in rows if r.get("estado") == "cerrado")
    return render_template(
        "petra_panel_v2_demanda.html",
        interesados=rows, conjuntos=conjuntos, token=token,
        conj_filtro=conj_filtro, estado_filtro=estado_filtro,
        n_total=n_total, n_enviado=n_enviado,
        n_respondido=n_respondido, n_cerrado=n_cerrado,
    )


@petra_panel_bp.get("/visitante/interesados")
def visitante_interesados_vista():
    """Dashboard de interesados que llegaron vía el QR, usaron el Flow
    multi-select y pidieron contacto por N inmuebles a la vez.

    Alimentado por el flujo visitante cuando llega el nfm_reply del Flow
    (ver PR #65 — pendiente). Mientras tanto, la tabla puede estar vacía
    sin ser un bug."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    conj_filtro = (request.args.get("conjunto") or "").strip()
    estado_filtro = (request.args.get("estado") or "").strip()
    where = []
    params = []
    if conj_filtro.isdigit():
        where.append("i.conjunto_id = %s")
        params.append(int(conj_filtro))
    if estado_filtro in ("enviado", "respondido", "cerrado"):
        where.append("i.estado = %s")
        params.append(estado_filtro)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    with _db._conexion_directa(timeout=10) as conn:
        rows = _rows(conn,
            "SELECT i.id, i.creado_en, i.interesado_telefono, "
            "       i.interesado_nombre, i.interesado_username, "
            "       i.interesado_wa_id, i.conjunto_id, "
            "       cv.codigo AS conjunto_codigo, cv.nombre AS conjunto_nombre, "
            "       i.inmueble_ids, i.propietarios_notificados, "
            "       i.estado, i.actualizado_en, "
            "       (SELECT array_agg(iv.nro ORDER BY iv.nro) "
            "          FROM inmuebles_visitante iv "
            "         WHERE iv.id = ANY(i.inmueble_ids)) AS inmueble_nros, "
            "       (SELECT bool_or(iv.gestionado_por_petra) "
            "          FROM inmuebles_visitante iv "
            "         WHERE iv.id = ANY(i.inmueble_ids)) AS hay_petra_gestionados "
            "  FROM petra_interesados_qr i "
            "  LEFT JOIN conjuntos_visitante cv ON cv.id = i.conjunto_id "
            + where_sql +
            " ORDER BY i.creado_en DESC LIMIT 500",
            tuple(params))
        conjuntos = _rows(conn,
            "SELECT id, codigo, nombre FROM conjuntos_visitante "
            " WHERE id IN (SELECT DISTINCT conjunto_id FROM petra_interesados_qr "
            "              WHERE conjunto_id IS NOT NULL) "
            " ORDER BY codigo")
    return render_template(
        "petra_visitante_interesados.html",
        interesados=rows, conjuntos=conjuntos, token=token,
        conj_filtro=conj_filtro, estado_filtro=estado_filtro,
    )


@petra_panel_bp.get("/v2/oferta")
def panel_v2_oferta():
    """v2: Oferta — propietarios con inmuebles publicados, agregado por teléfono."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    conj_filtro = (request.args.get("conjunto") or "").strip()
    estado_filtro = (request.args.get("estado") or "").strip()
    where = ["i.propietario_telefono IS NOT NULL",
             "i.propietario_telefono <> ''"]
    params = []
    if conj_filtro.isdigit():
        where.append("i.conjunto_id = %s")
        params.append(int(conj_filtro))
    where_sql = " WHERE " + " AND ".join(where)

    with _db._conexion_directa(timeout=12) as conn:
        rows = _rows(conn,
            "SELECT i.propietario_telefono AS tel, "
            "       MAX(pc.nombre) AS nombre, "
            "       MAX(cv.nombre) AS conjunto, "
            "       MAX(cv.codigo) AS conjunto_cod, "
            "       MAX(cv.id) AS conjunto_id, "
            "       COUNT(*) AS n_total, "
            "       COUNT(*) FILTER (WHERE i.activo) AS n_activos, "
            "       COUNT(*) FILTER (WHERE i.gestionado_por_petra) AS n_petra, "
            "       COUNT(*) FILTER (WHERE i.es_inmobiliaria) AS n_inmob, "
            "       COUNT(*) FILTER (WHERE i.datos_confirmado_at IS NOT NULL) AS n_conf, "
            "       COUNT(*) FILTER (WHERE i.bienvenida_at IS NOT NULL) AS n_bv, "
            "       COUNT(*) FILTER (WHERE i.mandato_at IS NOT NULL) AS n_mnd, "
            "       MAX(i.creado_en) AS ultima_pub "
            "  FROM inmuebles_visitante i "
            "  LEFT JOIN conjuntos_visitante cv ON cv.id = i.conjunto_id "
            "  LEFT JOIN petra_contactos pc "
            "    ON pc.telefono = i.propietario_telefono "
            + where_sql +
            " GROUP BY i.propietario_telefono "
            " ORDER BY MAX(i.creado_en) DESC LIMIT 500",
            tuple(params))
        if estado_filtro == "petra":
            rows = [r for r in rows if r.get("n_petra", 0) > 0]
        elif estado_filtro == "inmob":
            rows = [r for r in rows if r.get("n_inmob", 0) > 0]
        elif estado_filtro == "mandato":
            rows = [r for r in rows if r.get("n_mnd", 0) > 0]
        conjuntos = _rows(conn,
            "SELECT id, codigo, nombre FROM conjuntos_visitante ORDER BY codigo")

    n_total = len(rows)
    n_petra_p = sum(1 for r in rows if r.get("n_petra", 0) > 0)
    n_inmob_p = sum(1 for r in rows if r.get("n_inmob", 0) > 0)
    n_mandato_p = sum(1 for r in rows if r.get("n_mnd", 0) > 0)

    return render_template(
        "petra_panel_v2_oferta.html",
        propietarios=rows, conjuntos=conjuntos, token=token,
        conj_filtro=conj_filtro, estado_filtro=estado_filtro,
        n_total=n_total, n_petra=n_petra_p,
        n_inmob=n_inmob_p, n_mandato=n_mandato_p,
    )


@petra_panel_bp.get("/v2/faq")
def panel_v2_faq():
    """v2: FAQ — base de conocimiento del LLM (petra_contenidos tipo='faq')."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    estado = (request.args.get("estado") or "").strip()
    q = (request.args.get("q") or "").strip()

    where = ["tipo IN ('faq','otro')",
             "texto IS NOT NULL",
             "LENGTH(TRIM(texto)) > 0"]
    params = []
    if estado == "activo":
        where.append("activo = TRUE")
    elif estado == "inactivo":
        where.append("activo = FALSE")
    if q:
        where.append("(titulo ILIKE %s OR texto ILIKE %s OR COALESCE(descripcion,'') ILIKE %s)")
        like = f"%{q}%"
        params.extend([like, like, like])

    where_sql = " WHERE " + " AND ".join(where)

    with _db._conexion_directa(timeout=10) as conn:
        faqs = _rows(conn,
            "SELECT id, tipo, titulo, texto, descripcion, activo, "
            "       created_at, updated_at "
            "  FROM petra_contenidos"
            + where_sql +
            " ORDER BY activo DESC, updated_at DESC NULLS LAST, created_at DESC",
            tuple(params))
        totales = _rows(conn,
            "SELECT "
            "  COUNT(*)                            AS total, "
            "  COUNT(*) FILTER (WHERE activo)      AS activos, "
            "  COUNT(*) FILTER (WHERE NOT activo)  AS inactivos "
            "FROM petra_contenidos "
            "WHERE tipo IN ('faq','otro') "
            "  AND texto IS NOT NULL "
            "  AND LENGTH(TRIM(texto)) > 0")
    t = totales[0] if totales else {"total": 0, "activos": 0, "inactivos": 0}

    return render_template(
        "petra_panel_v2_faq.html",
        faqs=faqs, token=token, estado=estado, q=q,
        n_total=t.get("total", 0),
        n_activos=t.get("activos", 0),
        n_inactivos=t.get("inactivos", 0),
    )


@petra_panel_bp.get("/v2/automatizaciones")
def panel_v2_automatizaciones():
    """v2: Disparadores (flags) + Nudges (regla-basadas)."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    flash = (request.args.get("flash") or "").strip()

    with _db._conexion_directa(timeout=5) as conn:
        flags = _rows(conn,
            "SELECT nombre, activo, categoria, descripcion, updated_at "
            "  FROM petra_flags "
            " ORDER BY categoria, nombre")
    # Agrupar por categoría
    grupos_flags = {}
    for f in flags:
        grupos_flags.setdefault(f["categoria"] or "otros", []).append(f)

    try:
        from app.petra_agents import nudges as _nudges_mod
        nudges = _nudges_mod.listar_reglas(solo_activas=False)
    except Exception:
        nudges = []

    return render_template(
        "petra_panel_v2_automatizaciones.html",
        grupos_flags=grupos_flags, nudges=nudges,
        token=token, flash=flash,
    )


@petra_panel_bp.get("/v2/solicitudes")
def panel_v2_solicitudes():
    """v2: Solicitudes de contacto (visitante_contactos)."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    conj_f = (request.args.get("conjunto") or "").strip()
    op_f = (request.args.get("op") or "").strip()

    where = []
    params = []
    if conj_f.isdigit():
        where.append("vc.conjunto_id = %s")
        params.append(int(conj_f))
    if op_f in ("arriendo", "venta"):
        where.append("im.operacion = %s")
        params.append(op_f)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with _db._conexion_directa(timeout=10) as conn:
        rows = _rows(conn,
            "SELECT vc.id, vc.creado_en, vc.telefono, vc.contacto_nombre, "
            "       cj.id AS conjunto_id, cj.codigo AS conjunto_codigo, "
            "       cj.nombre AS conjunto_nombre, "
            "       im.id AS inmueble_id, im.nro AS inmueble_nro, "
            "       im.operacion, im.precio, im.m2, im.tipo "
            "  FROM visitante_contactos vc "
            "  JOIN conjuntos_visitante cj ON cj.id = vc.conjunto_id "
            "  JOIN inmuebles_visitante im ON im.id = vc.inmueble_id "
            + where_sql +
            " ORDER BY vc.creado_en DESC LIMIT 500",
            tuple(params))
        for r in rows:
            r["precio_fmt"] = _fmt_precio_cop(r.get("precio"))
        totales = _rows(conn,
            "SELECT "
            "  COUNT(*) AS total, "
            "  COUNT(DISTINCT telefono) AS visitantes, "
            "  COUNT(DISTINCT inmueble_id) AS inmuebles, "
            "  COUNT(*) FILTER (WHERE creado_en >= NOW() - INTERVAL '7 days') AS ult_7d "
            "FROM visitante_contactos")
        t = totales[0] if totales else {}
        conjuntos = _rows(conn,
            "SELECT id, codigo, nombre FROM conjuntos_visitante "
            " WHERE id IN (SELECT DISTINCT conjunto_id FROM visitante_contactos) "
            " ORDER BY codigo")
    return render_template(
        "petra_panel_v2_solicitudes.html",
        solicitudes=rows, conjuntos=conjuntos, token=token,
        conj=conj_f, op=op_f,
        n_total=t.get("total", 0),
        n_visitantes=t.get("visitantes", 0),
        n_inmuebles=t.get("inmuebles", 0),
        n_7d=t.get("ult_7d", 0),
    )


@petra_panel_bp.get("/v2/catalogo")
def panel_v2_catalogo():
    """v2: Listado completo de inmuebles (todos los conjuntos)."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    estado_f = (request.args.get("estado") or "").strip()  # activos|inactivos
    op_f = (request.args.get("op") or "").strip()  # arriendo|venta
    conj_f = (request.args.get("conjunto") or "").strip()

    where = []
    params = []
    if estado_f == "activos":
        where.append("i.activo = TRUE")
    elif estado_f == "inactivos":
        where.append("i.activo = FALSE")
    if op_f in ("arriendo", "venta"):
        where.append("i.operacion = %s")
        params.append(op_f)
    if conj_f.isdigit():
        where.append("i.conjunto_id = %s")
        params.append(int(conj_f))
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with _db._conexion_directa(timeout=12) as conn:
        inmuebles = _rows(conn,
            "SELECT i.id, i.tipo, i.nro, i.operacion, i.m2, i.precio, "
            "       i.activo, i.creado_en, i.propietario_telefono, "
            "       cv.id AS conjunto_id, cv.codigo AS conjunto_codigo, "
            "       cv.nombre AS conjunto_nombre, cv.ciudad "
            "  FROM inmuebles_visitante i "
            "  LEFT JOIN conjuntos_visitante cv ON cv.id = i.conjunto_id "
            + where_sql +
            " ORDER BY i.creado_en DESC LIMIT 500",
            tuple(params))
        for it in inmuebles:
            it["codigo"] = f"P{it['id']:04d}"
            it["precio_fmt"] = _fmt_precio_cop(it.get("precio"))
        totales = _rows(conn,
            "SELECT "
            "  COUNT(*) AS total, "
            "  COUNT(*) FILTER (WHERE activo)                              AS activos, "
            "  COUNT(*) FILTER (WHERE operacion = 'arriendo')              AS arriendos, "
            "  COUNT(*) FILTER (WHERE operacion = 'venta')                 AS ventas "
            "FROM inmuebles_visitante")
        t = totales[0] if totales else {}
        conjuntos = _rows(conn,
            "SELECT id, codigo, nombre FROM conjuntos_visitante ORDER BY codigo")

    return render_template(
        "petra_panel_v2_catalogo.html",
        inmuebles=inmuebles, conjuntos=conjuntos, token=token,
        estado=estado_f, op=op_f, conj=conj_f,
        n_total=t.get("total", 0),
        n_activos=t.get("activos", 0),
        n_arriendos=t.get("arriendos", 0),
        n_ventas=t.get("ventas", 0),
    )


@petra_panel_bp.get("/v2/conjuntos")
def panel_v2_conjuntos():
    """v2: Conjuntos registrados con embudo por conjunto."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        conjuntos = _rows(conn,
            "SELECT c.id, c.codigo, c.nombre, c.ciudad, c.creado_en, "
            "       c.qr_instalado, c.qr_instalado_en, "
            "       COALESCE(SUM(CASE WHEN i.activo AND i.operacion='arriendo' "
            "                          THEN 1 ELSE 0 END), 0) AS arr_activos, "
            "       COALESCE(SUM(CASE WHEN i.activo AND i.operacion='venta' "
            "                          THEN 1 ELSE 0 END), 0) AS ven_activos, "
            "       COALESCE(SUM(CASE WHEN i.activo THEN 1 ELSE 0 END), 0) AS act, "
            "       COALESCE(SUM(CASE WHEN NOT i.activo THEN 1 ELSE 0 END), 0) AS pausados, "
            "       COALESCE(SUM(CASE WHEN i.activo AND i.datos_confirmado_at IS NOT NULL "
            "                          THEN 1 ELSE 0 END), 0) AS n_conf, "
            "       COALESCE(SUM(CASE WHEN i.activo AND i.bienvenida_at IS NOT NULL "
            "                          THEN 1 ELSE 0 END), 0) AS n_bv, "
            "       COALESCE(SUM(CASE WHEN i.activo AND i.ofrecer_petra_at IS NOT NULL "
            "                          THEN 1 ELSE 0 END), 0) AS n_op, "
            "       COALESCE(SUM(CASE WHEN i.activo AND i.ofrecer_credito_at IS NOT NULL "
            "                          THEN 1 ELSE 0 END), 0) AS n_cr, "
            "       COALESCE(SUM(CASE WHEN i.activo AND i.mandato_at IS NOT NULL "
            "                          THEN 1 ELSE 0 END), 0) AS n_mn "
            "  FROM conjuntos_visitante c "
            "  LEFT JOIN inmuebles_visitante i ON i.conjunto_id = c.id "
            " GROUP BY c.id "
            " ORDER BY c.codigo NULLS LAST, c.id")
    activos = [c for c in conjuntos if (c.get("act") or 0) > 0]
    return render_template(
        "petra_panel_v2_conjuntos.html",
        conjuntos=conjuntos, activos=activos, token=token,
        flash=(request.args.get("flash") or "").strip(),
    )


@petra_panel_bp.get("/v2/mandatos")
def panel_v2_mandatos():
    """v2: Ventas → Mandatos (petra_mandatos)."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    estado_f = (request.args.get("estado") or "").strip()
    tipo_f = (request.args.get("tipo") or "").strip()

    where = []
    params = []
    if estado_f:
        where.append("m.estado = %s")
        params.append(estado_f)
    if tipo_f:
        where.append("m.tipo = %s")
        params.append(tipo_f)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with _db._conexion_directa(timeout=12) as conn:
        mandatos = _rows(conn,
            "SELECT m.id, m.tipo, m.estado, m.comision_pct, "
            "       m.canon_acordado, m.exclusivo, m.plazo_meses, "
            "       m.firmado_at, m.updated_at, m.created_at, "
            "       m.inmueble_id, m.auco_doc_id, "
            "       c.telefono, c.nombre, "
            "       iv.nro AS inmueble_nro, "
            "       cv.codigo AS conjunto_codigo, cv.nombre AS conjunto_nombre "
            "  FROM petra_mandatos m "
            "  JOIN petra_contactos c ON c.id = m.contacto_id "
            "  LEFT JOIN inmuebles_visitante iv ON iv.id = m.inmueble_id "
            "  LEFT JOIN conjuntos_visitante cv ON cv.id = iv.conjunto_id "
            + where_sql +
            " ORDER BY m.updated_at DESC LIMIT 200",
            tuple(params))
        totales = _rows(conn,
            "SELECT "
            "  COUNT(*) AS total, "
            "  COUNT(*) FILTER (WHERE estado = 'pendiente_firma') AS pendientes, "
            "  COUNT(*) FILTER (WHERE estado = 'firmado')          AS firmados, "
            "  COUNT(*) FILTER (WHERE estado = 'cancelado')        AS cancelados, "
            "  COUNT(*) FILTER (WHERE exclusivo)                   AS exclusivos "
            "FROM petra_mandatos")
    t = totales[0] if totales else {}
    return render_template(
        "petra_panel_v2_mandatos.html",
        mandatos=mandatos, token=token,
        estado=estado_f, tipo=tipo_f,
        n_total=t.get("total", 0),
        n_pendientes=t.get("pendientes", 0),
        n_firmados=t.get("firmados", 0),
        n_cancelados=t.get("cancelados", 0),
        n_exclusivos=t.get("exclusivos", 0),
    )


@petra_panel_bp.get("/v2/whitelist")
def panel_v2_whitelist():
    """v2: Staging whitelist — teléfonos que entran al router staging."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    flash = (request.args.get("flash") or "").strip()
    with _db._conexion_directa(timeout=5) as conn:
        rows = _rows(conn,
            "SELECT telefono, nota, creado_en "
            "FROM petra_staging_whitelist ORDER BY creado_en DESC")
    router_url = (os.environ.get("PETRA_STAGING_URL") or "").strip()
    is_staging_panel = (os.environ.get("MODO_STAGING") or "").strip() == "1"
    return render_template(
        "petra_panel_v2_whitelist.html",
        rows=rows, token=token, flash=flash,
        router_url=router_url, is_staging_panel=is_staging_panel,
    )


@petra_panel_bp.get("/v2/despliegues")
def panel_v2_despliegues():
    """v2: Despliegues — PR develop→main, ventana, approve+merge con PIN."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    cmp = _gh_compare(base="main", head="develop")
    spec = (os.environ.get("PETRA_DEPLOY_WINDOW") or _DEPLOY_WINDOW_DEFAULT).strip()
    inicio, fin = _parse_window(spec)
    return render_template(
        "petra_panel_v2_despliegues.html",
        cmp=cmp, token=token,
        is_staging=(os.environ.get("MODO_STAGING") or "").strip() == "1",
        ventana_abierta=_en_ventana_despliegue(),
        ventana_inicio=inicio,
        ventana_fin=fin,
        hora_bogota=_ahora_bogota_hora(),
        prs_abiertos=_gh_prs_abiertos_a_main(),
    )


@petra_panel_bp.get("/v2/buscadores")
def panel_v2_buscadores():
    """v2: Buscadores — qué inmuebles cliqueó/pidió cada visitante para re-contactarlo.

    Combina:
      - visitante_contactos (pidió contacto directo desde ficha)
      - petra_interesados_qr (flow multi-select)
    Agrupado por teléfono.
    """
    _check_token()
    token = (request.args.get("token") or "").strip()
    conj_f = (request.args.get("conjunto") or "").strip()

    where = []
    params = []
    if conj_f.isdigit():
        where.append("conjunto_id = %s")
        params.append(int(conj_f))
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with _db._conexion_directa(timeout=12) as conn:
        # Combinar: por teléfono, listar inmuebles que tocó
        sql = """
          WITH clicks AS (
            -- Solicitudes individuales (ficha → pedir contacto)
            SELECT vc.telefono AS tel, vc.contacto_nombre AS nombre,
                   vc.inmueble_id, vc.conjunto_id, vc.creado_en AS fecha,
                   'ficha' AS origen
              FROM visitante_contactos vc
            UNION ALL
            -- Flow multi-select: expandir inmueble_ids
            SELECT iq.interesado_telefono AS tel, iq.interesado_nombre AS nombre,
                   unnest(iq.inmueble_ids) AS inmueble_id,
                   iq.conjunto_id, iq.creado_en AS fecha,
                   'qr_flow' AS origen
              FROM petra_interesados_qr iq
             WHERE iq.inmueble_ids IS NOT NULL
          ),
          enriquecido AS (
            SELECT c.tel, c.nombre, c.inmueble_id, c.conjunto_id, c.fecha, c.origen,
                   iv.nro AS inmueble_nro, iv.tipo, iv.operacion,
                   iv.precio, iv.m2, iv.activo,
                   cv.codigo AS conjunto_codigo, cv.nombre AS conjunto_nombre
              FROM clicks c
              LEFT JOIN inmuebles_visitante iv ON iv.id = c.inmueble_id
              LEFT JOIN conjuntos_visitante cv ON cv.id = c.conjunto_id
          )
          SELECT tel,
                 MAX(nombre) AS nombre,
                 COUNT(*) AS n_clicks,
                 COUNT(DISTINCT inmueble_id) AS n_inmuebles,
                 COUNT(DISTINCT conjunto_id) AS n_conjuntos,
                 MAX(fecha) AS ultimo,
                 MIN(fecha) AS primero,
                 array_agg(DISTINCT inmueble_id ORDER BY inmueble_id) AS inmueble_ids,
                 array_agg(DISTINCT conjunto_codigo) AS conjuntos,
                 array_agg(DISTINCT operacion) FILTER (WHERE operacion IS NOT NULL) AS operaciones,
                 array_agg(DISTINCT tipo) FILTER (WHERE tipo IS NOT NULL) AS tipos,
                 AVG(precio) FILTER (WHERE precio IS NOT NULL) AS precio_avg
            FROM enriquecido
        """ + where_sql + """
           GROUP BY tel
           ORDER BY MAX(fecha) DESC
           LIMIT 500
        """
        buscadores = _rows(conn, sql, tuple(params))
        for b in buscadores:
            b["precio_avg_fmt"] = _fmt_precio_cop(int(b["precio_avg"])) if b.get("precio_avg") else None
        conjuntos = _rows(conn,
            "SELECT id, codigo, nombre FROM conjuntos_visitante ORDER BY codigo")
    return render_template(
        "petra_panel_v2_buscadores.html",
        buscadores=buscadores, conjuntos=conjuntos, token=token,
        conj=conj_f,
        n_total=len(buscadores),
    )


@petra_panel_bp.get("/v2/conjunto/<int:cid>/qr")
def panel_v2_conjunto_qr(cid):
    """v2: QR imprimible de un conjunto. Lift del v1 con base_panel_v2."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT id, codigo, nombre, ciudad FROM conjuntos_visitante "
            "WHERE id=%s", (cid,),
        ).fetchone()
    if not row:
        abort(404)
    conjunto = {"id": row[0], "codigo": row[1], "nombre": row[2],
                "ciudad": row[3] or ""}
    wa_phone = (os.environ.get("WA_PILOT_PHONE") or "").strip()
    wa_phone_clean = wa_phone.lstrip("+").replace(" ", "")
    from urllib.parse import quote as _urlquote
    texto_prefill = (
        f"Estoy en el edificio {conjunto['nombre']} en "
        f"{conjunto['ciudad'] or 'Colombia'}. Cod: {conjunto['codigo']}"
    )
    wa_link = (f"https://wa.me/{wa_phone_clean}?text="
               f"{_urlquote(texto_prefill)}") if wa_phone_clean else ""
    return render_template(
        "petra_panel_v2_conjunto_qr.html",
        conjunto=conjunto, token=token,
        wa_phone=wa_phone, wa_link=wa_link,
        texto_prefill=texto_prefill,
    )


@petra_panel_bp.get("/v2/agente/<int:cid>")
def panel_v2_agente_ficha(cid):
    """v2: Ficha de un agente Petra."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        ctx = _cargar_ficha_agente(conn, cid)
    if not ctx:
        abort(404)
    ctx["token"] = token
    return render_template("petra_panel_v2_agente.html", **ctx)


@petra_panel_bp.get("/v2/usuario/<tel>")
def panel_v2_usuario(tel):
    """v2: Perfil de un usuario del flujo visitante (por teléfono).

    Si el usuario es agente_petra, redirige a /v2/agente/<cid>. Si no,
    muestra un mini-perfil: datos, inmuebles publicados, solicitudes
    que hizo, interesados_qr, mensajes recientes.
    """
    _check_token()
    token = (request.args.get("token") or "").strip()
    tel = (tel or "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        # 1) ¿Es agente Petra? → redirect a /v2/agente/<cid>
        row = conn.execute(
            "SELECT c.id FROM petra_contactos c "
            "JOIN petra_contacto_roles r ON r.contacto_id = c.id "
            "WHERE c.telefono = %s AND r.rol = 'agente_petra' LIMIT 1",
            (tel,)).fetchone()
        if row:
            return redirect(url_for("petra_panel.panel_v2_agente_ficha",
                                    cid=row[0], token=token))

        contacto = _rows(conn,
            "SELECT id, telefono, nombre, username, email, created_at, "
            "       updated_at, meta "
            "  FROM petra_contactos WHERE telefono = %s LIMIT 1", (tel,))
        contacto = contacto[0] if contacto else None

        inm_pub = _rows(conn,
            "SELECT i.id, i.nro, i.tipo, i.operacion, i.precio, i.m2, "
            "       i.activo, i.creado_en, "
            "       cv.codigo AS conjunto_codigo, cv.nombre AS conjunto_nombre "
            "  FROM inmuebles_visitante i "
            "  LEFT JOIN conjuntos_visitante cv ON cv.id = i.conjunto_id "
            " WHERE i.propietario_telefono = %s "
            " ORDER BY i.creado_en DESC LIMIT 100", (tel,))
        for it in inm_pub:
            it["precio_fmt"] = _fmt_precio_cop(it.get("precio"))

        pedidos = _rows(conn,
            "SELECT vc.id, vc.creado_en, vc.inmueble_id, "
            "       im.nro AS inmueble_nro, im.operacion, im.precio, im.tipo, "
            "       cv.codigo AS conjunto_codigo, cv.nombre AS conjunto_nombre "
            "  FROM visitante_contactos vc "
            "  JOIN inmuebles_visitante im ON im.id = vc.inmueble_id "
            "  LEFT JOIN conjuntos_visitante cv ON cv.id = vc.conjunto_id "
            " WHERE vc.telefono = %s "
            " ORDER BY vc.creado_en DESC LIMIT 100", (tel,))
        for p in pedidos:
            p["precio_fmt"] = _fmt_precio_cop(p.get("precio"))

        interesados_qr = _rows(conn,
            "SELECT iq.id, iq.creado_en, iq.estado, iq.inmueble_ids, "
            "       cv.codigo AS conjunto_codigo, cv.nombre AS conjunto_nombre "
            "  FROM petra_interesados_qr iq "
            "  LEFT JOIN conjuntos_visitante cv ON cv.id = iq.conjunto_id "
            " WHERE iq.interesado_telefono = %s "
            " ORDER BY iq.creado_en DESC LIMIT 50", (tel,))

        mensajes = _rows(conn,
            "SELECT direccion, tipo, LEFT(resumen, 180) AS r, fecha "
            "  FROM mensajes WHERE telefono = %s "
            " ORDER BY fecha DESC LIMIT 20", (tel,))

    return render_template(
        "petra_panel_v2_usuario.html",
        tel=tel, token=token, contacto=contacto,
        inm_pub=inm_pub, pedidos=pedidos,
        interesados_qr=interesados_qr, mensajes=mensajes,
    )


@petra_panel_bp.get("/v2/contenidos")
def panel_v2_contenidos():
    """v2: Contenidos (videos capacitación, bienvenida, etc.)."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    flash = (request.args.get("flash") or "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        contenidos = _rows(conn,
            "SELECT id, tipo, orden, titulo, url, texto, duracion_seg, "
            "       descripcion, activo, created_at, updated_at "
            "  FROM petra_contenidos "
            " WHERE tipo <> 'faq' "
            " ORDER BY tipo, orden, created_at DESC")
    # Agrupar por tipo
    por_tipo = {}
    for c in contenidos:
        por_tipo.setdefault(c["tipo"], []).append(c)
    return render_template(
        "petra_panel_v2_contenidos.html",
        por_tipo=por_tipo, tipos=_TIPOS_CONTENIDO, token=token, flash=flash,
    )


@petra_panel_bp.get("/v2/metricas-alias")
def panel_v2_metricas_alias():
    """Alias viejo. Ahora /v2/metricas sirve el dashboard de KPIs directo."""
    from urllib.parse import quote
    token = (request.args.get("token") or "").strip()
    return redirect(f"/panel/petra/v2/metricas?token={quote(token)}")


@petra_panel_bp.get("/v2/salud")
def panel_v2_salud():
    """v2: Salud del sistema (checks por componente, tipo githubstatus)."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    checks = _run_checks()
    estado, mensaje = _global_status(checks)
    from datetime import datetime
    return render_template(
        "petra_panel_v2_salud.html",
        checks=checks, estado=estado, mensaje=mensaje,
        verificado_en=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        token=token,
    )


@petra_panel_bp.get("/v2/observabilidad")
def panel_v2_observabilidad():
    """v2: Observabilidad por etapa (prod vs staging)."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    horas = int(request.args.get("horas") or 24)
    prod = _stats_por_etapa("prod", horas)
    staging = _stats_por_etapa("staging", horas)
    etapas = sorted(set(
        [r["etapa"] for r in prod if "etapa" in r] +
        [r["etapa"] for r in staging if "etapa" in r]
    ))
    prod_by = {r["etapa"]: r for r in prod if "etapa" in r}
    staging_by = {r["etapa"]: r for r in staging if "etapa" in r}
    rows = []
    for e in etapas:
        rows.append({
            "etapa": e,
            "prod": prod_by.get(e),
            "staging": staging_by.get(e),
        })
    err_prod = next((r.get("error_global") for r in prod if "error_global" in r), None)
    err_staging = next((r.get("error_global") for r in staging if "error_global" in r), None)
    return render_template(
        "petra_panel_v2_observabilidad.html",
        rows=rows, horas=horas, token=token,
        total_prod=sum(r.get("total", 0) for r in prod if "etapa" in r),
        total_staging=sum(r.get("total", 0) for r in staging if "etapa" in r),
        err_prod=err_prod, err_staging=err_staging,
    )


@petra_panel_bp.get("/v2/activos")
def panel_v2_activos():
    """v2: Oferta → Activos. Vista operativa por conjunto con cohortes
    temporales (cuántos inmuebles llevan N días en cada etapa)."""
    _check_token()
    token = (request.args.get("token") or "").strip()

    def _bucketize(rows, ts_key):
        """Agrupa rows por días calendario en zona Bogotá (UTC-5) desde
        ts_key hasta hoy. Retorna lista [{d, n}] ordenada DESC."""
        from collections import Counter
        bogota = _dt.timezone(_dt.timedelta(hours=-5))
        hoy = _dt.datetime.now(tz=bogota).date()
        c = Counter()
        for r in rows:
            ts = r.get(ts_key)
            if not ts:
                continue
            try:
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=_dt.timezone.utc)
                fecha_bog = ts.astimezone(bogota).date()
                d = (hoy - fecha_bog).days
                if d < 0:
                    d = 0
            except Exception:
                continue
            c[d] += 1
        return [{"d": d, "n": n} for d, n in sorted(c.items(), reverse=True)]

    with _db._conexion_directa(timeout=12) as conn:
        try:
            _bv_slot = _leer_slots().get("bienvenida") or ""
        except Exception:
            _bv_slot = ""
        # Garantizar columnas de control QR en conjuntos_visitante.
        for col in ("qr_impreso_at", "qr_bodega_at", "qr_asignado_at",
                    "qr_enviado_at", "inventario_recibido_at",
                    "material_recibido_at"):
            try:
                conn.execute(
                    f"ALTER TABLE conjuntos_visitante "
                    f"  ADD COLUMN IF NOT EXISTS {col} TIMESTAMPTZ")
            except Exception:
                pass
        conjuntos = _rows(conn,
            "SELECT id, codigo, nombre, ciudad, qr_instalado, qr_instalado_en, "
            "       qr_impreso_at, qr_bodega_at, qr_asignado_at, "
            "       qr_enviado_at, inventario_recibido_at, material_recibido_at "
            "  FROM conjuntos_visitante "
            " WHERE qr_instalado = TRUE "
            " ORDER BY codigo NULLS LAST, id")
        # También traer los NO activados para la sección QR control
        conjuntos_todos = _rows(conn,
            "SELECT id, codigo, nombre, ciudad, qr_instalado, qr_instalado_en, "
            "       qr_impreso_at, qr_bodega_at, qr_asignado_at, "
            "       qr_enviado_at, inventario_recibido_at, material_recibido_at "
            "  FROM conjuntos_visitante "
            " ORDER BY codigo NULLS LAST, id")
        inmuebles = _rows(conn,
            "SELECT id, conjunto_id, activo, propietario_telefono, creado_en, "
            "       m2, precio, "
            "       bienvenida_at, datos_confirmado_at, "
            "       ofrecer_petra_at, mandato_at "
            "  FROM inmuebles_visitante")
        bv_rows = []
        if _bv_slot:
            try:
                bv_rows = _rows(conn,
                    "SELECT DISTINCT ON (inmueble_id) "
                    "       inmueble_id, estado, sent_at, failed_at, "
                    "       error_detalle "
                    "  FROM petra_bienvenidas_enviadas "
                    " WHERE template_name = %s "
                    " ORDER BY inmueble_id, enviado_en DESC",
                    (_bv_slot,))
            except Exception:
                bv_rows = []
        bv_por_iid = {r["inmueble_id"]: r for r in bv_rows}

    def _wa_status(bv):
        """Devuelve 'con_wa' | 'sin_wa' | 'bloqueo_mkt' | 'fallo_otro'
        | None (si no hay historial). Se basa en estado + error_detalle."""
        if not bv:
            return None
        estado = (bv.get("estado") or "").lower()
        if estado in ("delivered", "read", "clickeado", "clicked"):
            return "con_wa"
        if estado == "fallido":
            err = (bv.get("error_detalle") or "")
            if "131026" in err:
                return "sin_wa"
            if "131049" in err:
                return "bloqueo_mkt"
            return "fallo_otro"
        return None

    tot_activos = 0
    tot_pausados = 0
    salida = []
    for c in conjuntos:
        cid = c["id"]
        inms = [i for i in inmuebles if i.get("conjunto_id") == cid]
        activos = [i for i in inms if i.get("activo")]
        pausados = [i for i in inms if not i.get("activo")]
        if not activos and not pausados:
            continue

        datos_fmt_ok = 0
        wa_con = 0
        wa_sin = 0
        wa_bloqueo = 0
        wa_fallo_otro = 0
        wa_sin_probar = 0
        datos_completos = 0

        bienv_fallos = 0
        bienv_sent_ts = []
        for i in activos:
            tel_ok = bool(_normalizar_celular_co(i.get("propietario_telefono")))
            if tel_ok:
                datos_fmt_ok += 1
            if i.get("m2") and i.get("precio"):
                datos_completos += 1
            bv = bv_por_iid.get(i["id"])
            st = _wa_status(bv)
            if st == "con_wa":
                wa_con += 1
            elif st == "sin_wa":
                wa_sin += 1
            elif st == "bloqueo_mkt":
                wa_bloqueo += 1
            elif st == "fallo_otro":
                wa_fallo_otro += 1
            elif tel_ok:
                wa_sin_probar += 1

            if bv:
                if (bv.get("estado") or "") == "fallido":
                    bienv_fallos += 1
                elif bv.get("sent_at"):
                    bienv_sent_ts.append({"sent_at": bv["sent_at"]})
                elif i.get("bienvenida_at"):
                    bienv_sent_ts.append({"sent_at": i["bienvenida_at"]})
            elif i.get("bienvenida_at"):
                bienv_sent_ts.append({"sent_at": i["bienvenida_at"]})

        n_act = len(activos)
        salida.append({
            "id": cid,
            "codigo": c.get("codigo") or "",
            "nombre": c.get("nombre") or "",
            "activos": n_act,
            "pausados": len(pausados),
            "datos_fmt_ok": datos_fmt_ok,
            "datos_total": n_act,
            "wa_con": wa_con,
            "wa_sin": wa_sin,
            "wa_bloqueo": wa_bloqueo,
            "wa_fallo_otro": wa_fallo_otro,
            "wa_sin_probar": wa_sin_probar,
            "datos_completos": datos_completos,
            "en_sistema": _bucketize(activos, "creado_en"),
            "bienvenida": _bucketize(bienv_sent_ts, "sent_at"),
            "bienvenida_fallos": bienv_fallos,
            "confirmacion": _bucketize(activos, "datos_confirmado_at"),
            "oferta": _bucketize(activos, "ofrecer_petra_at"),
            "mandato": _bucketize(activos, "mandato_at"),
        })
        tot_activos += n_act
        tot_pausados += len(pausados)

    # Para la tabla de control QR, mapeo simple con las columnas nuevas.
    qr_control = []
    for c in conjuntos_todos:
        qr_control.append({
            "id": c["id"],
            "codigo": c.get("codigo") or "",
            "nombre": c.get("nombre") or "",
            "ciudad": c.get("ciudad") or "",
            "impreso": bool(c.get("qr_impreso_at")),
            "bodega": bool(c.get("qr_bodega_at")),
            "asignado": bool(c.get("qr_asignado_at")),
            "enviado": bool(c.get("qr_enviado_at")),
            "inventario": bool(c.get("inventario_recibido_at")),
            "material": bool(c.get("material_recibido_at")),
            "conectado": bool(c.get("qr_instalado")),
        })

    return render_template(
        "petra_panel_v2_activos.html",
        conjuntos=salida,
        qr_control=qr_control,
        total_activos=tot_activos,
        total_pausados=tot_pausados,
        token=token,
    )


@petra_panel_bp.post("/v2/conjuntos/qr-paso-bulk")
def panel_v2_conjunto_qr_paso_bulk():
    """Marca/desmarca un paso para TODOS los conjuntos a la vez.
    body: paso=<slug>  mode=mark|unmark"""
    _check_token()
    from flask import jsonify
    paso = (request.form.get("paso") or "").strip()
    mode = (request.form.get("mode") or "mark").strip()
    col_map = {
        "impreso":    "qr_impreso_at",
        "bodega":     "qr_bodega_at",
        "asignado":   "qr_asignado_at",
        "enviado":    "qr_enviado_at",
        "inventario": "inventario_recibido_at",
        "material":   "material_recibido_at",
    }
    col = col_map.get(paso)
    if paso == "conectado":
        try:
            with _db._conexion_directa(timeout=15) as conn:
                if mode == "mark":
                    conn.execute(
                        "UPDATE conjuntos_visitante "
                        "   SET qr_instalado = TRUE, "
                        "       qr_instalado_en = COALESCE(qr_instalado_en, NOW()) "
                        " WHERE qr_instalado = FALSE")
                else:
                    conn.execute(
                        "UPDATE conjuntos_visitante "
                        "   SET qr_instalado = FALSE, qr_instalado_en = NULL "
                        " WHERE qr_instalado = TRUE")
                conn.commit()
            return jsonify({"ok": True, "paso": paso, "mode": mode})
        except Exception:
            import logging as _lg
            _lg.getLogger(__name__).exception("[qr_paso bulk] conectado fallo")
            return jsonify({"error": "db_error"}), 500
    if not col:
        return jsonify({"error": "paso_invalido"}), 400
    try:
        with _db._conexion_directa(timeout=15) as conn:
            try:
                conn.execute(
                    f"ALTER TABLE conjuntos_visitante "
                    f"  ADD COLUMN IF NOT EXISTS {col} TIMESTAMPTZ")
            except Exception:
                pass
            if mode == "mark":
                conn.execute(
                    f"UPDATE conjuntos_visitante SET {col} = NOW() "
                    f" WHERE {col} IS NULL")
            else:
                conn.execute(
                    f"UPDATE conjuntos_visitante SET {col} = NULL "
                    f" WHERE {col} IS NOT NULL")
            conn.commit()
        return jsonify({"ok": True, "paso": paso, "mode": mode})
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[qr_paso bulk] %s fallo", paso)
        return jsonify({"error": "db_error"}), 500


@petra_panel_bp.post("/v2/conjuntos/<int:cid>/toggle-qr-paso")
def panel_v2_conjunto_toggle_qr_paso(cid):
    """Togglea uno de los pasos del flujo QR del conjunto.
    body/query: paso=impreso|bodega|asignado|enviado|inventario|material|conectado
    Devuelve {ok, paso, marcado}."""
    _check_token()
    from flask import jsonify, request as _req
    paso = ((_req.form.get("paso") or _req.args.get("paso")) or "").strip()
    col_map = {
        "impreso":    "qr_impreso_at",
        "bodega":     "qr_bodega_at",
        "asignado":   "qr_asignado_at",
        "enviado":    "qr_enviado_at",
        "inventario": "inventario_recibido_at",
        "material":   "material_recibido_at",
    }
    if paso == "conectado":
        # Reutiliza el toggle existente del flag qr_instalado.
        try:
            with _db._conexion_directa(timeout=10) as conn:
                row = conn.execute(
                    "UPDATE conjuntos_visitante "
                    "   SET qr_instalado = NOT qr_instalado, "
                    "       qr_instalado_en = CASE WHEN NOT qr_instalado "
                    "                               THEN NOW() ELSE NULL END "
                    " WHERE id = %s RETURNING qr_instalado",
                    (cid,)).fetchone()
                conn.commit()
            if not row:
                return jsonify({"error": "not_found"}), 404
            return jsonify({"ok": True, "paso": paso, "marcado": bool(row[0])})
        except Exception:
            import logging as _lg
            _lg.getLogger(__name__).exception("[qr_paso] toggle conectado fallo")
            return jsonify({"error": "db_error"}), 500
    col = col_map.get(paso)
    if not col:
        return jsonify({"error": "paso_invalido"}), 400
    try:
        with _db._conexion_directa(timeout=10) as conn:
            try:
                conn.execute(
                    f"ALTER TABLE conjuntos_visitante "
                    f"  ADD COLUMN IF NOT EXISTS {col} TIMESTAMPTZ")
            except Exception:
                pass
            row = conn.execute(
                f"UPDATE conjuntos_visitante "
                f"   SET {col} = CASE WHEN {col} IS NULL THEN NOW() ELSE NULL END "
                f" WHERE id = %s RETURNING {col}",
                (cid,)).fetchone()
            conn.commit()
        if not row:
            return jsonify({"error": "not_found"}), 404
        return jsonify({"ok": True, "paso": paso, "marcado": row[0] is not None})
    except Exception:
        import logging as _lg
        _lg.getLogger(__name__).exception("[qr_paso] toggle %s fallo", paso)
        return jsonify({"error": "db_error"}), 500


@petra_panel_bp.get("/v2/salud-bot")
def panel_v2_salud_bot():
    """v2: Bot → Salud. Para cada número conectado del proyecto trae
    toda la info disponible de Kapso: detalles, health, funding (pago)
    y uso del día."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    import requests as _rq
    api_key = (os.environ.get("KAPSO_API_KEY") or "").strip()
    platform = (os.environ.get("KAPSO_PLATFORM_URL")
                or "https://api.kapso.ai/platform/v1").rstrip("/")

    def _get(path, timeout=10):
        try:
            r = _rq.get(f"{platform}{path}",
                        headers={"X-API-Key": api_key}, timeout=timeout)
            return r
        except Exception as e:
            class _E:
                status_code = 0
                text = f"{type(e).__name__}: {e}"
                def json(self): return {}
            return _E()

    numeros = []
    error = ""
    if not api_key:
        error = "Falta KAPSO_API_KEY en variables de entorno."
    else:
        r = _get("/whatsapp/phone_numbers")
        if r.status_code != 200:
            error = f"Kapso respondió {r.status_code}"
        else:
            for n in (r.json() or {}).get("data") or []:
                pid = str(n.get("phone_number_id") or n.get("id") or "")
                if not pid:
                    continue
                item = {
                    "id": pid,
                    "display": n.get("display_phone_number") or "",
                    "nombre": n.get("verified_name") or n.get("name") or "",
                    # Health
                    "status": "unknown", "timestamp": None,
                    "quality": "", "throughput": "", "connection": "",
                    "can_send": "", "limited_reasons": [],
                    "webhook_ok": None, "webhook_verified": None,
                    "error": "",
                    # Detalles
                    "waba_id": "", "portfolio_id": "", "kind": "",
                    "name_status": "", "code_verification": "",
                    "messaging_limit": "", "calls_enabled": None,
                    "is_official": None, "inbound_enabled": None,
                    "pin_enabled": None, "is_coexistence": None,
                    # Business verification
                    "biz_verify_status": "", "biz_verify_name": "",
                    "biz_verify_attempts_left": None,
                    # Funding
                    "funding_status": "", "funding_reason": "",
                    "funding_currency": "", "paid_paused": None,
                    "paid_pause_reasons": [],
                    "funding_last_check": "",
                    # Uso últimos 30 días
                    "usage_total_usd": None,
                    "usage_msgs": None, "usage_calls_usd": None,
                    "usage_err": "",
                }

                # 1. Health (ya existente)
                hr = _get(f"/whatsapp/phone_numbers/{pid}/health", timeout=15)
                if hr.status_code == 200:
                    h = hr.json() or {}
                    item["status"] = h.get("status") or "unknown"
                    item["timestamp"] = h.get("timestamp") or ""
                    chks = h.get("checks") or {}
                    pna = (chks.get("phone_number_access") or {}).get("details") or {}
                    item["quality"] = pna.get("quality_rating") or ""
                    item["throughput"] = pna.get("throughput_tier") or ""
                    item["connection"] = pna.get("status") or ""
                    mh = (chks.get("messaging_health") or {})
                    item["can_send"] = (mh.get("details") or {}).get("can_send_message") or mh.get("overall_status") or ""
                    for ent in (mh.get("details") or {}).get("entities") or []:
                        for info in ent.get("additional_info") or []:
                            item["limited_reasons"].append(
                                f"{ent.get('entity_type','?')}: {info}")
                    wh = (chks.get("webhook_subscription") or {})
                    item["webhook_ok"] = bool((wh.get("details") or {}).get("subscribed"))
                    wv = (chks.get("webhook_verified") or {})
                    item["webhook_verified"] = bool(wv.get("passed"))
                else:
                    item["error"] = f"health HTTP {hr.status_code}"

                # 2. Detalles del número
                dr = _get(f"/whatsapp/phone_numbers/{pid}", timeout=10)
                if dr.status_code == 200:
                    d = (dr.json() or {}).get("data") or {}
                    item["waba_id"] = str(d.get("business_account_id") or "")
                    item["portfolio_id"] = str(d.get("business_portfolio_id") or "")
                    item["kind"] = d.get("kind") or ""
                    item["name_status"] = d.get("name_status") or ""
                    item["code_verification"] = d.get("code_verification_status") or ""
                    item["messaging_limit"] = str(d.get("whatsapp_business_manager_messaging_limit") or "")
                    item["calls_enabled"] = d.get("calls_enabled")
                    item["is_official"] = d.get("is_official_business_account")
                    item["inbound_enabled"] = d.get("inbound_processing_enabled")
                    item["pin_enabled"] = d.get("is_pin_enabled")
                    item["is_coexistence"] = d.get("is_coexistence")

                # 2b. Business verification (del portfolio)
                if item["portfolio_id"]:
                    br = _get(
                        f"/whatsapp/portfolios/{item['portfolio_id']}"
                        f"/business_verification",
                        timeout=10)
                    if br.status_code == 200:
                        b = (br.json() or {}).get("data") or {}
                        item["biz_verify_status"] = b.get("status") or ""
                        item["biz_verify_name"] = b.get("business_name") or ""
                        item["biz_verify_attempts_left"] = b.get("attempts_left")

                # 3. Funding (pago) — requiere waba_id
                if item["waba_id"]:
                    fr = _get(f"/whatsapp/accounts/{item['waba_id']}/funding",
                              timeout=10)
                    if fr.status_code == 200:
                        f = (fr.json() or {}).get("data") or {}
                        item["funding_status"] = f.get("status") or ""
                        item["funding_reason"] = f.get("reason") or ""
                        item["funding_currency"] = f.get("currency") or ""
                        item["funding_last_check"] = f.get("last_checked_at") or ""
                        pm = f.get("paid_messages") or {}
                        item["paid_paused"] = pm.get("paused")
                        item["paid_pause_reasons"] = pm.get("reasons") or []

                    # 4. Uso últimos 30 días
                    try:
                        end = _dt.datetime.now(tz=_dt.timezone.utc)
                        start = end - _dt.timedelta(days=30)
                        ur = _get(
                            f"/whatsapp/accounts/{item['waba_id']}/usage"
                            f"?start_time={start.strftime('%Y-%m-%dT%H:%M:%SZ')}"
                            f"&end_time={end.strftime('%Y-%m-%dT%H:%M:%SZ')}",
                            timeout=10)
                        if ur.status_code == 200:
                            u = (ur.json() or {}).get("data") or {}
                            tot = (u.get("totals") or {}).get("customer_charge_micro_usd") or 0
                            item["usage_total_usd"] = round(tot / 1_000_000.0, 2)
                            for br in u.get("breakdown") or []:
                                if br.get("usage_kind") == "messaging":
                                    item["usage_msgs"] = br.get("billable_messages")
                                elif br.get("usage_kind") == "calling":
                                    cc = br.get("customer_charge_micro_usd") or 0
                                    item["usage_calls_usd"] = round(cc / 1_000_000.0, 2)
                        else:
                            item["usage_err"] = f"HTTP {ur.status_code}"
                    except Exception as e:
                        item["usage_err"] = f"{type(e).__name__}: {e}"

                numeros.append(item)

    return render_template(
        "petra_panel_v2_salud_bot.html",
        numeros=numeros, error=error, token=token,
    )


@petra_panel_bp.get("/v2/embudo")
def panel_v2_embudo():
    """v2: Ventas → Embudo. Reutiliza _run_funnels() del v1."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    try:
        funnels = _run_funnels()
    except Exception as e:
        funnels = [{"titulo": "Error", "total": 0, "subtotal_label": "",
                    "extra": f"{type(e).__name__}: {e}", "pasos": []}]
    return render_template(
        "petra_panel_v2_embudo.html",
        funnels=funnels, token=token,
    )


@petra_panel_bp.get("/v2/visitas")
def panel_v2_visitas():
    """v2: Operaciones → Visitas (petra_visitas)."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    estado = (request.args.get("estado") or "").strip()
    tipo = (request.args.get("tipo") or "").strip()

    where = []
    params = []
    if estado:
        where.append("v.estado = %s")
        params.append(estado)
    if tipo:
        where.append("v.tipo = %s")
        params.append(tipo)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with _db._conexion_directa(timeout=12) as conn:
        visitas = _rows(conn,
            "SELECT v.id, v.tipo, v.estado, v.programada_at, "
            "       v.inmueble_id, v.observaciones, v.created_at, "
            "       ca.nombre AS agente_nombre, ca.telefono AS agente_tel, "
            "       ci.nombre AS interesado_nombre, ci.telefono AS interesado_tel, "
            "       cv.codigo AS conjunto_codigo, cv.nombre AS conjunto_nombre, "
            "       im.nro AS inmueble_nro "
            "  FROM petra_visitas v "
            "  LEFT JOIN petra_contactos ca ON ca.id = v.agente_id "
            "  LEFT JOIN petra_contactos ci ON ci.id = v.interesado_id "
            "  LEFT JOIN inmuebles_visitante im ON im.id = v.inmueble_id "
            "  LEFT JOIN conjuntos_visitante cv ON cv.id = im.conjunto_id "
            + where_sql +
            " ORDER BY v.programada_at DESC NULLS LAST, v.created_at DESC LIMIT 200",
            tuple(params))
        totales = _rows(conn,
            "SELECT "
            "  COUNT(*) AS total, "
            "  COUNT(*) FILTER (WHERE estado = 'programada')  AS programadas, "
            "  COUNT(*) FILTER (WHERE estado = 'confirmada')  AS confirmadas, "
            "  COUNT(*) FILTER (WHERE estado = 'realizada')   AS realizadas, "
            "  COUNT(*) FILTER (WHERE estado = 'cancelada')   AS canceladas, "
            "  COUNT(*) FILTER (WHERE estado = 'no_show')     AS no_show, "
            "  COUNT(*) FILTER (WHERE programada_at >= NOW() "
            "                   AND programada_at < NOW() + INTERVAL '7 days' "
            "                   AND estado IN ('programada','confirmada')) AS proximas_7d "
            "  FROM petra_visitas")
    t = totales[0] if totales else {}

    return render_template(
        "petra_panel_v2_visitas.html",
        visitas=visitas, token=token,
        estado=estado, tipo=tipo,
        n_total=t.get("total", 0),
        n_programadas=t.get("programadas", 0),
        n_confirmadas=t.get("confirmadas", 0),
        n_realizadas=t.get("realizadas", 0),
        n_canceladas=t.get("canceladas", 0),
        n_no_show=t.get("no_show", 0),
        n_proximas=t.get("proximas_7d", 0),
    )


@petra_panel_bp.get("/v2/agentes")
def panel_v2_agentes():
    """v2: Contenido → Agentes (Petra sellers en capacitación)."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    estado = (request.args.get("estado") or "").strip() or None
    q = (request.args.get("q") or "").strip() or None

    with _db._conexion_directa(timeout=12) as conn:
        agentes = _cargar_agentes(conn, estado=estado, q=q)
        resumen = _resumen_estados_agentes(conn)

    # Totales por tramo del flow
    n_total = sum(x["count"] for x in resumen)
    n_insc = sum(x["count"] for x in resumen
                 if x["estado"] in ("recolectando", "inscrito", "bienvenida_enviada"))
    n_cap = sum(x["count"] for x in resumen
                if x["estado"] in ("esperando_capacitacion_dia1",
                                   "en_capacitacion", "capacitacion_completa"))
    n_activas = sum(x["count"] for x in resumen
                    if x["estado"] in ("kit_enviado", "activa", "certificado"))

    return render_template(
        "petra_panel_v2_agentes.html",
        agentes=agentes, resumen=resumen, token=token,
        estado=estado or "", q=q or "",
        labels=_ESTADOS_LABEL,
        n_total=n_total, n_insc=n_insc, n_cap=n_cap, n_activas=n_activas,
    )


@petra_panel_bp.get("/visitante/contactos")
def visitante_contactos_vista():
    """Solicitudes de contacto generadas desde el flujo visitante."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        rows = _rows(conn,
            """SELECT vc.id, vc.creado_en, vc.telefono, vc.contacto_nombre,
                      cj.id AS conjunto_id, cj.codigo AS conjunto_codigo,
                      cj.nombre AS conjunto_nombre,
                      im.id AS inmueble_id, im.nro AS inmueble_nro,
                      im.operacion, im.precio
                 FROM visitante_contactos vc
                 JOIN conjuntos_visitante cj ON cj.id = vc.conjunto_id
                 JOIN inmuebles_visitante im ON im.id = vc.inmueble_id
                ORDER BY vc.creado_en DESC
                LIMIT 500""")
    for r in rows:
        r["precio_fmt"] = _fmt_precio_cop(r.get("precio"))
    return render_template(
        "petra_visitante_contactos.html",
        contactos=rows, token=token,
    )


@petra_panel_bp.get("/visitante/usuarios")
def visitante_usuarios_vista():
    """Lista todos los usuarios que han interactuado con el flujo visitante.

    Por cada teléfono muestra:
      - número
      - nombre (si lo capturamos)
      - última vez conectado (updated_at de petra_contactos)
      - anunciante = publicó al menos 1 inmueble activo
      - buscando = pidió contacto por al menos 1 inmueble
      - edificio sticky (si lo tiene en meta.visitante_conjunto_id)
    """
    _check_token()
    token = (request.args.get("token") or "").strip()
    filtro = (request.args.get("rol") or "").strip()  # all|anun|busc
    with _db._conexion_directa(timeout=15) as conn:
        rows = _rows(conn,
            """
            WITH anunciantes AS (
              SELECT DISTINCT propietario_telefono AS tel, COUNT(*) AS n_inm
                FROM inmuebles_visitante
               WHERE activo = TRUE
                 AND propietario_telefono IS NOT NULL
                 AND propietario_telefono <> ''
               GROUP BY propietario_telefono
            ),
            buscando AS (
              SELECT DISTINCT telefono AS tel, COUNT(*) AS n_cont
                FROM visitante_contactos
               WHERE telefono IS NOT NULL AND telefono <> ''
               GROUP BY telefono
            ),
            interesados_qr AS (
              SELECT DISTINCT interesado_telefono AS tel, COUNT(*) AS n_int
                FROM petra_interesados_qr
               WHERE interesado_telefono IS NOT NULL
                 AND interesado_telefono <> ''
               GROUP BY interesado_telefono
            ),
            telefonos AS (
              SELECT telefono FROM petra_contactos
                WHERE meta ? 'visitante_estado'
                   OR meta ? 'visitante_conjunto_id'
                   OR meta ? 'flow_publicar_conjunto_id'
              UNION
              -- Todas las agentes Petra (tengan o no interacción visitante).
              SELECT pc.telefono
                FROM petra_contactos pc
                JOIN petra_contacto_roles r ON r.contacto_id = pc.id
               WHERE r.rol = 'agente_petra'
              UNION
              SELECT tel AS telefono FROM anunciantes
              UNION
              SELECT tel AS telefono FROM buscando
              UNION
              SELECT tel AS telefono FROM interesados_qr
            )
            SELECT t.telefono,
                   pc.nombre,
                   pc.username,
                   pc.updated_at AS ultima_conexion,
                   cv.ciudad AS ciudad,
                   COALESCE(a.n_inm, 0) AS n_inmuebles_publicados,
                   COALESCE(b.n_cont, 0) + COALESCE(i.n_int, 0) AS n_contactos_pedidos,
                   EXISTS (
                     SELECT 1 FROM petra_contacto_roles r
                      WHERE r.contacto_id = pc.id
                        AND r.rol = 'agente_petra'
                   ) AS es_agente
              FROM telefonos t
              LEFT JOIN petra_contactos pc ON pc.telefono = t.telefono
              LEFT JOIN anunciantes a ON a.tel = t.telefono
              LEFT JOIN buscando b ON b.tel = t.telefono
              LEFT JOIN interesados_qr i ON i.tel = t.telefono
              LEFT JOIN conjuntos_visitante cv
                ON cv.id = NULLIF(pc.meta->>'visitante_conjunto_id', '')::int
             ORDER BY pc.updated_at DESC NULLS LAST, t.telefono
             LIMIT 1000
            """)
    for r in rows:
        r["es_anunciante"] = (r.get("n_inmuebles_publicados") or 0) > 0
        r["es_buscando"] = (r.get("n_contactos_pedidos") or 0) > 0
    if filtro == "anun":
        rows = [r for r in rows if r["es_anunciante"]]
    elif filtro == "busc":
        rows = [r for r in rows if r["es_buscando"]]
    elif filtro == "agente":
        rows = [r for r in rows if r.get("es_agente")]
    total = len(rows)
    n_anun = sum(1 for r in rows if r["es_anunciante"])
    n_busc = sum(1 for r in rows if r["es_buscando"])
    n_agente = sum(1 for r in rows if r.get("es_agente"))
    return render_template(
        "petra_visitante_usuarios.html",
        usuarios=rows, token=token, filtro=filtro,
        total=total, n_anun=n_anun, n_busc=n_busc, n_agente=n_agente,
    )


@petra_panel_bp.get("/v2/usuarios")
def panel_v2_usuarios():
    """v2: Base de usuarios. Reusa la query de /visitante/usuarios."""
    # Reutilizamos la lógica de la ruta v1 llamando su función.
    _check_token()
    token = (request.args.get("token") or "").strip()
    filtro = (request.args.get("rol") or "").strip()
    with _db._conexion_directa(timeout=15) as conn:
        rows = _rows(conn,
            """
            WITH anunciantes AS (
              SELECT DISTINCT propietario_telefono AS tel, COUNT(*) AS n_inm
                FROM inmuebles_visitante
               WHERE activo = TRUE
                 AND propietario_telefono IS NOT NULL
                 AND propietario_telefono <> ''
               GROUP BY propietario_telefono
            ),
            buscando AS (
              SELECT DISTINCT telefono AS tel, COUNT(*) AS n_cont
                FROM visitante_contactos
               WHERE telefono IS NOT NULL AND telefono <> ''
               GROUP BY telefono
            ),
            interesados_qr AS (
              SELECT DISTINCT interesado_telefono AS tel, COUNT(*) AS n_int
                FROM petra_interesados_qr
               WHERE interesado_telefono IS NOT NULL
                 AND interesado_telefono <> ''
               GROUP BY interesado_telefono
            ),
            telefonos AS (
              SELECT telefono FROM petra_contactos
                WHERE meta ? 'visitante_estado'
                   OR meta ? 'visitante_conjunto_id'
                   OR meta ? 'flow_publicar_conjunto_id'
              UNION
              SELECT pc.telefono FROM petra_contactos pc
                JOIN petra_contacto_roles r ON r.contacto_id = pc.id
               WHERE r.rol = 'agente_petra'
              UNION SELECT tel FROM anunciantes
              UNION SELECT tel FROM buscando
              UNION SELECT tel FROM interesados_qr
            )
            SELECT t.telefono, pc.nombre, pc.username,
                   pc.updated_at AS ultima_conexion,
                   cv.nombre AS conjunto_nombre,
                   COALESCE(a.n_inm, 0) AS n_inmuebles_publicados,
                   COALESCE(b.n_cont, 0) + COALESCE(i.n_int, 0) AS n_contactos_pedidos,
                   EXISTS (
                     SELECT 1 FROM petra_contacto_roles r
                      WHERE r.contacto_id = pc.id AND r.rol = 'agente_petra'
                   ) AS es_agente
              FROM telefonos t
              LEFT JOIN petra_contactos pc ON pc.telefono = t.telefono
              LEFT JOIN anunciantes a ON a.tel = t.telefono
              LEFT JOIN buscando b ON b.tel = t.telefono
              LEFT JOIN interesados_qr i ON i.tel = t.telefono
              LEFT JOIN conjuntos_visitante cv
                ON cv.id = NULLIF(pc.meta->>'visitante_conjunto_id', '')::int
             ORDER BY pc.updated_at DESC NULLS LAST, t.telefono
             LIMIT 1000
            """)
    for r in rows:
        r["es_anunciante"] = (r.get("n_inmuebles_publicados") or 0) > 0
        r["es_buscando"] = (r.get("n_contactos_pedidos") or 0) > 0
    if filtro == "anun":
        rows = [r for r in rows if r["es_anunciante"]]
    elif filtro == "busc":
        rows = [r for r in rows if r["es_buscando"]]
    elif filtro == "agente":
        rows = [r for r in rows if r.get("es_agente")]
    total_all = len(rows) if not filtro else None
    n_anun = sum(1 for r in rows if r["es_anunciante"])
    n_busc = sum(1 for r in rows if r["es_buscando"])
    n_agente = sum(1 for r in rows if r.get("es_agente"))
    return render_template(
        "petra_panel_v2_usuarios.html",
        token=token, usuarios=rows, filtro=filtro,
        total=len(rows), n_anun=n_anun, n_busc=n_busc, n_agente=n_agente,
    )


@petra_panel_bp.get("/visitante/usuario/<telefono>")
def visitante_usuario_detalle(telefono):
    """Historial completo de lo que ha hecho un usuario del flujo visitante.

    Muestra:
      - datos básicos + roles
      - inmuebles que publicó
      - solicitudes de contacto que hizo (visitante_contactos)
      - interesados QR (multi-select del Flow)
      - estado agente (si lo es)
      - línea de tiempo unificada ordenada por fecha
    """
    _check_token()
    token = (request.args.get("token") or "").strip()
    tel = (telefono or "").strip()
    if not tel:
        return redirect(url_for("petra_panel.visitante_usuarios_vista",
                                 token=token))
    with _db._conexion_directa(timeout=15) as conn:
        _contacto_rows = _rows(conn,
            """SELECT pc.id, pc.telefono, pc.nombre, pc.username, pc.updated_at,
                      pc.created_at,
                      pc.meta->>'visitante_conjunto_id' AS conjunto_id_sticky,
                      pc.meta->>'visitante_estado' AS estado_visitante,
                      cv.nombre AS conjunto_nombre,
                      COALESCE(cv.ciudad, ra.metadata->>'ciudad') AS ciudad,
                      ra.metadata->>'estado_agente' AS estado_agente,
                      COALESCE((ra.metadata->>'videos_vistos')::int, 0) AS videos_vistos,
                      ra.metadata->>'inscrito_at' AS inscrito_at,
                      ra.metadata->>'origen' AS origen_agente,
                      ra.metadata->>'bot_pausado' AS bot_pausado,
                      (ra.id IS NOT NULL) AS es_agente,
                      (SELECT COUNT(*) FROM conjuntos_visitante
                        WHERE creado_por_cid = pc.id) AS n_edificios_agente,
                      (SELECT COUNT(*) FROM inmuebles_visitante iv
                         JOIN conjuntos_visitante cv2 ON cv2.id = iv.conjunto_id
                        WHERE cv2.creado_por_cid = pc.id
                          AND iv.activo = TRUE) AS n_inmuebles_agente
                 FROM petra_contactos pc
                 LEFT JOIN conjuntos_visitante cv
                   ON cv.id = NULLIF(pc.meta->>'visitante_conjunto_id', '')::int
                 LEFT JOIN petra_contacto_roles ra
                   ON ra.contacto_id = pc.id AND ra.rol = 'agente_petra'
                WHERE pc.telefono = %s""",
            (tel,))
        contacto = _contacto_rows[0] if _contacto_rows else None
        if not contacto:
            contacto = {"telefono": tel, "nombre": None,
                        "updated_at": None, "created_at": None,
                        "es_agente": False, "conjunto_nombre": None,
                        "ciudad": None, "estado_visitante": None}

        publicados = _rows(conn,
            """SELECT iv.id, iv.tipo, iv.nro, iv.operacion, iv.precio,
                      iv.m2, iv.admin_valor, iv.admin_incluida,
                      iv.activo, iv.creado_en,
                      cv.nombre AS conjunto_nombre, cv.codigo AS conjunto_codigo
                 FROM inmuebles_visitante iv
                 LEFT JOIN conjuntos_visitante cv ON cv.id = iv.conjunto_id
                WHERE iv.propietario_telefono = %s
                ORDER BY iv.creado_en DESC""",
            (tel,))
        for p in publicados:
            p["precio_fmt"] = _fmt_precio_cop(p.get("precio"))

        contactos_pedidos = _rows(conn,
            """SELECT vc.id, vc.creado_en,
                      cv.nombre AS conjunto_nombre, cv.codigo AS conjunto_codigo,
                      iv.id AS inmueble_id, iv.tipo, iv.nro,
                      iv.operacion, iv.precio
                 FROM visitante_contactos vc
                 LEFT JOIN conjuntos_visitante cv ON cv.id = vc.conjunto_id
                 LEFT JOIN inmuebles_visitante iv ON iv.id = vc.inmueble_id
                WHERE vc.telefono = %s
                ORDER BY vc.creado_en DESC""",
            (tel,))
        for c in contactos_pedidos:
            c["precio_fmt"] = _fmt_precio_cop(c.get("precio"))

        edificios_agente = []
        inmuebles_agente_total = 0
        if contacto.get("es_agente"):
            edificios_agente = _rows(conn,
                """SELECT id, codigo, nombre, ciudad, creado_en,
                          (SELECT COUNT(*) FROM inmuebles_visitante iv
                            WHERE iv.conjunto_id = cv.id AND iv.activo = TRUE)
                          AS n_inmuebles
                     FROM conjuntos_visitante cv
                    WHERE creado_por_cid = %s
                    ORDER BY creado_en DESC""",
                (contacto.get("id"),))
            inmuebles_agente_total = sum(e.get("n_inmuebles") or 0
                                         for e in edificios_agente)

        mensajes = _rows(conn,
            """SELECT direccion, tipo, resumen, fecha,
                      wa_msg_id, estado_entrega, estado_entrega_at,
                      estado_entrega_error
                 FROM mensajes
                WHERE telefono = %s
                ORDER BY fecha DESC
                LIMIT 200""",
            (tel,))
        # Invertimos para render (oldest first dentro del chat).
        mensajes = list(reversed(mensajes))

        interesados = _rows(conn,
            """SELECT id, creado_en, estado, inmueble_ids,
                      conjunto_id,
                      (SELECT cv.nombre FROM conjuntos_visitante cv
                        WHERE cv.id = i.conjunto_id) AS conjunto_nombre
                 FROM petra_interesados_qr i
                WHERE interesado_telefono = %s
                ORDER BY creado_en DESC""",
            (tel,))

        # Timeline unificada: mezcla eventos por fecha descendente.
        timeline = []
        for p in publicados:
            tipo_lbl = (p.get("tipo") or "inmueble").capitalize()
            timeline.append({
                "fecha": p["creado_en"],
                "icono": "🏠",
                "titulo": f"Publicó {tipo_lbl}"
                          + (f" #{p['nro']}" if p.get("nro")
                             and p["nro"] != "(sin especificar)" else ""),
                "detalle": (f"{p.get('conjunto_nombre') or '—'} · "
                            f"{p.get('operacion') or ''} · "
                            f"{p.get('precio_fmt') or ''}"),
                "activo": p.get("activo"),
            })
        for c in contactos_pedidos:
            tipo_lbl = (c.get("tipo") or "inmueble").capitalize()
            timeline.append({
                "fecha": c["creado_en"],
                "icono": "💬",
                "titulo": f"Pidió hablar por {tipo_lbl}"
                          + (f" #{c['nro']}" if c.get("nro")
                             and c["nro"] != "(sin especificar)" else ""),
                "detalle": (f"{c.get('conjunto_nombre') or '—'} · "
                            f"{c.get('operacion') or ''} · "
                            f"{c.get('precio_fmt') or ''}"),
                "activo": True,
            })
        for i in interesados:
            n = len(i.get("inmueble_ids") or [])
            timeline.append({
                "fecha": i["creado_en"],
                "icono": "✨",
                "titulo": f"Pidió contacto por {n} inmuebles (Flow)",
                "detalle": (f"{i.get('conjunto_nombre') or '—'} · "
                            f"estado: {i.get('estado') or 'enviado'}"),
                "activo": True,
            })
        # Mensajes: OUT/IN con estado + revokes ("mensaje borrado").
        _ICONO_MSG = {
            "kapso_template":    "📩",
            "kapso_text":        "💬",
            "kapso_interactive": "🔘",
            "kapso_image":       "🖼",
            "kapso_video":       "🎬",
            "kapso_audio":       "🎧",
            "kapso_document":    "📎",
            "kapso_location":    "📍",
            "kapso_contacts":    "👤",
            "kapso_sticker":     "🏷",
            "kapso_reaction":    "❤",
            "call_in":           "📞",
        }
        _ESTADO_LBL = {
            "sent":      "✓ enviado",
            "delivered": "✓✓ entregado",
            "read":      "✓✓ leído",
            "failed":    "✗ falló",
        }
        for m in (mensajes or []):
            tipo = (m.get("tipo") or "").lower()
            direc = (m.get("direccion") or "").upper()
            fecha = m.get("fecha")
            if not fecha:
                continue
            if tipo == "kapso_revoke":
                timeline.append({
                    "fecha": fecha,
                    "icono": "🗑",
                    "titulo": "Mensaje borrado (revoke)",
                    "detalle": "Petra solicitó borrar un mensaje anterior "
                               "('borrar para todos'). Solo surte efecto "
                               "si el destinatario todavía no lo leyó.",
                    "activo": True,
                })
                continue
            icono = _ICONO_MSG.get(tipo, "💬")
            if direc == "IN":
                flecha = "←"
            else:
                flecha = "→"
            est = _ESTADO_LBL.get(m.get("estado_entrega") or "") or ""
            resumen = (m.get("resumen") or "").strip()
            resumen_corto = resumen[:140] + ("…" if len(resumen) > 140 else "")
            titulo = f"{flecha} {('Enviado' if direc == 'OUT' else 'Recibido')}"
            if est:
                titulo += f" · {est}"
            timeline.append({
                "fecha": fecha,
                "icono": icono,
                "titulo": titulo,
                "detalle": resumen_corto or f"({tipo})",
                "activo": True,
            })
        timeline.sort(key=lambda x: x["fecha"], reverse=True)

    return render_template(
        "petra_visitante_usuario_detalle.html",
        contacto=contacto, publicados=publicados,
        contactos_pedidos=contactos_pedidos, interesados=interesados,
        timeline=timeline, token=token,
        edificios_agente=edificios_agente,
        inmuebles_agente_total=inmuebles_agente_total,
        mensajes=mensajes,
    )


_DIAS_SEMANA = [
    ("", "Diario"),
    ("mon", "Lunes"), ("tue", "Martes"), ("wed", "Miércoles"),
    ("thu", "Jueves"), ("fri", "Viernes"), ("sat", "Sábado"), ("sun", "Domingo"),
]


def _dia_label(dow):
    m = {k: v for k, v in _DIAS_SEMANA}
    return m.get(dow or "", "Diario")


_DISPARADORES_CATALOGO = [
    {
        "id": "viernes_disponible",
        "nombre": "¿Sigue disponible? (viernes)",
        "descripcion": ("Cada viernes 9:00 AM Bogotá pregunta a los "
                         "propietarios si su inmueble sigue disponible."),
        "tipo": "cron",
    },
    {
        "id": "buscador_followup",
        "nombre": "Follow-up buscador (5 días)",
        "descripcion": ("Cada día 10:30 AM pregunta a buscadores (5+ días "
                         "sin respuesta) si siguen buscando o ya encontraron."),
        "tipo": "cron",
    },
    {
        "id": "mejora_busqueda",
        "nombre": "Mejorar búsqueda (tras contacto)",
        "descripcion": ("N minutos después de que el buscador toque 'Hablar "
                         "al dueño', le pide zona, presupuesto y m² para "
                         "mejorar la recomendación."),
        "tipo": "delay",
    },
]


@petra_panel_bp.get("/visitante/disparadores")
def visitante_disparadores_vista():
    """Lista de disparadores (cron jobs) con posibilidad de pausar/reanudar."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    # Horarios default por catálogo (sobrescritos por DB si existe).
    defaults = {
        "viernes_disponible": {"hora": 9, "minuto": 0, "dia_semana": "fri"},
        "buscador_followup":  {"hora": 10, "minuto": 30, "dia_semana": None},
        "mejora_busqueda":    {"delay_minutos": 15},
    }
    with _db._conexion_directa(timeout=10) as conn:
        try:
            rows = _rows(conn,
                "SELECT id, pausado, hora, minuto, dia_semana, "
                "       delay_minutos, updated_at "
                "  FROM petra_disparadores")
        except Exception:
            rows = []
    estado_map = {r["id"]: r for r in rows}
    disparadores = []
    for d in _DISPARADORES_CATALOGO:
        prev = estado_map.get(d["id"], {})
        default = defaults.get(d["id"], {})
        item = {
            **d,
            "pausado": bool(prev.get("pausado", False)),
            "updated_at": prev.get("updated_at"),
        }
        if d["tipo"] == "delay":
            delay = (prev.get("delay_minutos")
                     if prev.get("delay_minutos") is not None
                     else default.get("delay_minutos", 15))
            item["delay_minutos"] = int(delay)
        else:
            hora = prev.get("hora") if prev.get("hora") is not None else default.get("hora", 9)
            minuto = prev.get("minuto") if prev.get("minuto") is not None else default.get("minuto", 0)
            dow = prev.get("dia_semana") if "dia_semana" in prev else default.get("dia_semana")
            if hora == 0:
                hora_12, ampm = 12, "AM"
            elif hora < 12:
                hora_12, ampm = hora, "AM"
            elif hora == 12:
                hora_12, ampm = 12, "PM"
            else:
                hora_12, ampm = hora - 12, "PM"
            item["hora"] = hora
            item["hora_12"] = hora_12
            item["ampm"] = ampm
            item["minuto"] = minuto
            item["dia_semana"] = dow
        disparadores.append(item)
    return render_template(
        "petra_disparadores.html",
        disparadores=disparadores, token=token, dias_semana=_DIAS_SEMANA,
    )


@petra_panel_bp.post("/visitante/disparadores/<disp_id>/toggle")
def visitante_disparadores_toggle(disp_id):
    _check_token()
    token = (request.args.get("token") or "").strip()
    valido = next((d for d in _DISPARADORES_CATALOGO if d["id"] == disp_id),
                  None)
    if not valido:
        abort(404)
    pausado = request.form.get("pausado") == "1"
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "INSERT INTO petra_disparadores (id, nombre, descripcion, pausado) "
            "VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (id) DO UPDATE "
            "SET pausado = EXCLUDED.pausado, updated_at = NOW()",
            (valido["id"], valido["nombre"], valido["descripcion"], pausado),
        )
    return redirect(url_for("petra_panel.visitante_disparadores_vista",
                             token=token))


@petra_panel_bp.post("/visitante/disparadores/<disp_id>/horario")
def visitante_disparadores_horario(disp_id):
    _check_token()
    token = (request.args.get("token") or "").strip()
    valido = next((d for d in _DISPARADORES_CATALOGO if d["id"] == disp_id),
                  None)
    if not valido:
        abort(404)
    try:
        hora_12 = max(1, min(12, int(request.form.get("hora", "9"))))
        minuto = max(0, min(59, int(request.form.get("minuto", "0"))))
    except (ValueError, TypeError):
        hora_12, minuto = 9, 0
    ampm = (request.form.get("ampm") or "AM").upper()
    # Convierte 12h → 24h.
    if ampm == "PM":
        hora = 12 if hora_12 == 12 else hora_12 + 12
    else:
        hora = 0 if hora_12 == 12 else hora_12
    dow = (request.form.get("dia_semana") or "").strip() or None
    valid_dows = {k for k, _ in _DIAS_SEMANA if k}
    if dow and dow not in valid_dows:
        dow = None
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "INSERT INTO petra_disparadores (id, nombre, descripcion, "
            "  hora, minuto, dia_semana) "
            "VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (id) DO UPDATE "
            "SET hora = EXCLUDED.hora, minuto = EXCLUDED.minuto, "
            "    dia_semana = EXCLUDED.dia_semana, updated_at = NOW()",
            (valido["id"], valido["nombre"], valido["descripcion"],
             hora, minuto, dow),
        )
    # Reprograma el job APScheduler en caliente.
    try:
        from app import scheduler as _sch
        _sch.reprogramar_disparador(disp_id)
    except Exception:
        pass
    return redirect(url_for("petra_panel.visitante_disparadores_vista",
                             token=token))


@petra_panel_bp.post("/visitante/disparadores/<disp_id>/disparar")
def visitante_disparadores_disparar(disp_id):
    """Dispara el job inmediatamente sin esperar el horario."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    valido = next((d for d in _DISPARADORES_CATALOGO if d["id"] == disp_id),
                  None)
    if not valido:
        abort(404)
    try:
        from app import scheduler as _sch
        fn_map = {
            "viernes_disponible": _sch._petra_nudge_viernes_disponibles,
            "buscador_followup":  _sch._petra_nudge_buscador_seguimiento,
            "mejora_busqueda":    _sch._petra_nudge_mejora_busqueda,
        }
        fn = fn_map.get(disp_id)
        if fn:
            fn()
    except Exception:
        import logging
        logging.getLogger("petra").exception(
            "[disparadores] disparar manual fallo id=%s", disp_id)
    return redirect(url_for("petra_panel.visitante_disparadores_vista",
                             token=token))


@petra_panel_bp.post("/visitante/disparadores/<disp_id>/delay")
def visitante_disparadores_delay(disp_id):
    _check_token()
    token = (request.args.get("token") or "").strip()
    valido = next((d for d in _DISPARADORES_CATALOGO if d["id"] == disp_id),
                  None)
    if not valido or valido.get("tipo") != "delay":
        abort(404)
    try:
        minutos = max(1, min(1440, int(request.form.get("minutos", "15"))))
    except (ValueError, TypeError):
        minutos = 15
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "INSERT INTO petra_disparadores (id, nombre, descripcion, "
            "  tipo, delay_minutos) "
            "VALUES (%s, %s, %s, 'delay', %s) "
            "ON CONFLICT (id) DO UPDATE "
            "SET delay_minutos = EXCLUDED.delay_minutos, "
            "    tipo = 'delay', updated_at = NOW()",
            (valido["id"], valido["nombre"], valido["descripcion"], minutos),
        )
    return redirect(url_for("petra_panel.visitante_disparadores_vista",
                             token=token))


@petra_panel_bp.get("/visitante/listado")
def visitante_listado_inmuebles():
    """Listado completo de inmuebles con código tipo P0001."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    filtro = (request.args.get("f") or "").strip()  # all|activo|inactivo|arriendo|venta
    with _db._conexion_directa(timeout=15) as conn:
        rows = _rows(conn,
            """SELECT iv.id, iv.tipo, iv.nro, iv.operacion, iv.precio,
                      iv.m2, iv.admin_valor, iv.admin_incluida, iv.activo,
                      iv.fuente, iv.propietario_telefono, iv.creado_en,
                      cv.codigo AS conjunto_codigo, cv.nombre AS conjunto_nombre,
                      cv.ciudad AS conjunto_ciudad
                 FROM inmuebles_visitante iv
                 LEFT JOIN conjuntos_visitante cv ON cv.id = iv.conjunto_id
                ORDER BY iv.id DESC""")
    for r in rows:
        r["codigo"] = f"P{r['id']:04d}"
        r["precio_fmt"] = _fmt_precio_cop(r.get("precio"))
    if filtro == "activo":
        rows = [r for r in rows if r.get("activo")]
    elif filtro == "inactivo":
        rows = [r for r in rows if not r.get("activo")]
    elif filtro == "arriendo":
        rows = [r for r in rows if r.get("operacion") == "arriendo"]
    elif filtro == "venta":
        rows = [r for r in rows if r.get("operacion") == "venta"]
    stats = {
        "total": len(rows),
        "activos": sum(1 for r in rows if r.get("activo")),
        "arriendos": sum(1 for r in rows if r.get("operacion") == "arriendo"),
        "ventas": sum(1 for r in rows if r.get("operacion") == "venta"),
    }
    return render_template(
        "petra_visitante_listado.html",
        inmuebles=rows, token=token, filtro=filtro, stats=stats,
    )


# =============================================================================
# Embudo de contacto a propietarios (wa.me click-to-chat).
# 5 etapas gated:
#   1 confirmar_datos  → Sebastián
#   2 bienvenida       → Fabricio (texto + video)
#   3 ofrecer_petra    → Fabricio (texto + imagen)
#   4 ofrecer_credito  → Fabricio (texto + imagen)
#   5 mandato          → Fabricio (toggle, no envía)
# =============================================================================

def _urlencode_min(s):
    import urllib.parse
    return urllib.parse.quote(s or "", safe="")


def _normalizar_celular_co(raw):
    """Devuelve '57XXXXXXXXXX' (listo para wa.me). None si no parseable.
    Si vienen 10 dígitos empezando en 3, agrega '57' adelante.
    """
    if not raw:
        return None
    dig = "".join(c for c in str(raw) if c.isdigit())
    if not dig:
        return None
    if dig.startswith("57") and 12 <= len(dig) <= 13:
        return dig[:12]
    if len(dig) == 10 and dig.startswith("3"):
        return "57" + dig
    if 10 <= len(dig) <= 15:
        return dig
    return None


def _tipo_label(inm):
    return (inm.get("tipo") or "inmueble").lower()


# Tipos de inmueble femeninos (para elegir 'la'/'el'). Todo lo demás masculino.
_TIPOS_FEM = {"casa", "oficina", "bodega", "habitacion", "habitación"}


def _articulo(tipo):
    return "la" if (tipo or "").lower() in _TIPOS_FEM else "el"


def _op_label(op):
    op = (op or "").lower()
    if op == "arriendo":
        return "arrendar"
    if op == "venta":
        return "vender"
    return "arrendar o vender"


# --- Textos de cada etapa ----------------------------------------------------

def _texto_confirmar_datos(inm):
    """Texto precargado para el link wa.me del botón 'Confirmar datos'.

    Lee el body del template asignado al slot `confirmar_datos` (editable
    en el panel → Marketing → Activados) y sustituye las variables {{N}}
    con los datos reales del inmueble. Así, cuando se cambia el template
    del slot o se edita su body, el mensaje del wa.me se actualiza
    automáticamente. El template NO necesita aprobación de Meta: solo se
    usa su body como texto plano.
    """
    conjunto = inm.get("conjunto_nombre") or ""
    # 1. Slot asignado (editable) → nombre del template actual.
    tmpl_name = "pedir_datos_petra"  # default
    try:
        with _db._conexion_directa(timeout=5) as conn:
            row = conn.execute(
                "SELECT template_name FROM template_slots "
                "WHERE slot = 'confirmar_datos'"
            ).fetchone()
            if row and row[0]:
                tmpl_name = row[0]
    except Exception:
        pass
    # 2. Template body (prefiere DB editable; fallback a hardcoded).
    tmpl = None
    try:
        with _db._conexion_directa(timeout=5) as conn:
            rows = _rows(conn,
                "SELECT body, variables FROM campana_templates "
                "WHERE name = %s LIMIT 1",
                (tmpl_name,))
            if rows and rows[0].get("body"):
                tmpl = {"body": rows[0]["body"],
                        "variables": rows[0].get("variables") or []}
    except Exception:
        pass
    if not tmpl:
        tmpl = _tmpl_by_name(tmpl_name) or {}
    body = tmpl.get("body") or ""
    variables = tmpl.get("variables") or []
    return _render_tmpl_body(body, variables, inm, conjunto)


def _texto_bienvenida(inm):
    """Mensaje ② — Notificación transaccional de publicación del inmueble.

    Reformulado en modo "Utility": reconocimiento del evento real (la
    administración instaló Petra y el inmueble del destinatario fue
    publicado). Evita el framing de marketing cold outreach que dispara
    bloqueos de Meta. El propietario ve una notificación esperada, no spam.
    """
    conjunto = inm.get("conjunto_nombre") or "tu conjunto"
    apto = inm.get("codigo") or inm.get("direccion_apto") or "tu inmueble"
    return (
        f"Hola 👋\n\n"
        f"Te notificamos que la administración de *{conjunto}* instaló "
        f"*Petra* para ayudar con la venta y arriendo de inmuebles del conjunto.\n\n"
        f"Tu inmueble *{apto}* fue incluido en el catálogo con los datos "
        f"que la administración nos compartió.\n\n"
        f"Si NO deseas aparecer en Petra, respondé SALIR y lo removemos de inmediato.\n\n"
        f"— Petra Inmobiliaria"
    )


def _texto_ofrecer_petra(inm):
    """Mensaje ③ — Fabricio ofreciendo servicio inmobiliario. Caption de imagen."""
    tipo = _tipo_label(inm)
    conjunto = inm.get("conjunto_nombre") or "tu conjunto"
    op = (inm.get("operacion") or "").lower()
    if op == "venta":
        return (
            f"Hola, soy Fabricio, asesor inmobiliario de *Petra*. "
            f"Vi que quieres vender tu {tipo} en {conjunto}.\n\n"
            f"La mayoría de propietarios tardan meses en el proceso de venta. "
            f"En Petra nos encargamos de todo y podemos hacerlo más rápido.\n\n"
            f"En la imagen te explico cómo.\n\n"
            f"¿Te interesa?"
        )
    # arriendo (o default)
    return (
        f"Hola, soy Fabricio, asesor inmobiliario de *Petra*. "
        f"Vi que querés arrendar tu {tipo} en {conjunto}.\n\n"
        f"Arrendar por tu cuenta toma tiempo y riesgos. Inquilinos que no "
        f"pagan, visitas infinitas, trámites de administración. En Petra "
        f"lo hacemos rápido y seguro.\n\n"
        f"En la imagen te explico cómo.\n\n"
        f"¿Te interesa?"
    )


def _texto_ofrecer_credito(inm):
    """Mensaje ④ — Fabricio ofreciendo crédito. Caption de imagen."""
    return (
        f"Hola, soy Fabricio, asesor inmobiliario de *Petra*.\n\n"
        f"Dale impulso a eso que tienes en mente. ¿Necesitas liquidez? "
        f"En la imagen te muestro cómo te podemos ayudar.\n\n"
        f"¿Te interesa?"
    )


# --- Lookup de wa.me URL por etapa -------------------------------------------

def _wa_url(cel_e164, texto):
    """URL de WhatsApp pre-cargado con el texto, sin página intermedia.
    web.whatsapp.com/send abre WhatsApp Web directo en escritorio y la app
    en mobile (redirect transparente). vs wa.me que pasa por
    api.whatsapp.com y muestra una landing con 'Abrir aplicación'."""
    return (f"https://web.whatsapp.com/send?phone={cel_e164}"
            f"&text={_urlencode_min(texto)}") if cel_e164 else ""


def _etapa_inmueble_v2(inm):
    """Clasifica el inmueble en una de las 10 etapas del flujo nuevo.

    Reglas (primera que coincide gana):
      no_publicar       → activo=False
      proceso_arriendo  → mandato_at AND operacion='arriendo'
      proceso_venta     → mandato_at AND operacion='venta'
      oferta_credito    → ofrecer_credito_at AND NOT mandato_at
      oferta_servicio   → ofrecer_petra_at AND NOT ofrecer_credito_at
      confirmar_datos   → bienvenida_at AND (precio o m2 vacios) AND NOT ofrecer_petra_at
      bienvenida        → bienvenida_at AND NOT ofrecer_petra_at
      nuevo             → default
      proceso_credito y no_contactar → todavia sin regla automatica.
    """
    if inm.get("activo") is False:
        return 'no_publicar'
    if inm.get("mandato_at"):
        op = (inm.get("operacion") or "").lower()
        return 'proceso_venta' if op == 'venta' else 'proceso_arriendo'
    if inm.get("ofrecer_credito_at"):
        return 'oferta_credito'
    if inm.get("ofrecer_petra_at"):
        return 'oferta_servicio'
    if inm.get("datos_confirmado_at"):
        return 'confirmar_datos'
    if inm.get("bienvenida_at"):
        return 'bienvenida'
    return 'nuevo'


_ETAPAS_V2 = (
    'nuevo', 'bienvenida', 'confirmar_datos',
    'oferta_servicio', 'oferta_credito',
    'proceso_venta', 'proceso_arriendo', 'proceso_credito',
    'no_publicar', 'no_contactar',
)


def _etapa_inmueble(inm):
    """Clasifica el inmueble en la etapa actual del embudo.
    Flag embudo_requiere_bienvenida: si está OFF, se salta la etapa
    bienvenida — un inmueble con datos completos pasa directo al estado
    'post_bienvenida' (listo para ofrecer Petra). Reversible desde
    /panel/petra/flags.
    """
    if not inm.get("activo"):
        return 'desactivado'
    if inm.get("mandato_at"):
        return 'mandato'
    if inm.get("ofrecer_credito_at"):
        return 'post_credito'
    if inm.get("ofrecer_petra_at"):
        return 'post_petra'
    if inm.get("bienvenida_at"):
        return 'post_bienvenida'
    if inm.get("datos_confirmado_at"):
        tiene_precio = (inm.get("precio") or 0) > 0
        tiene_m2 = (inm.get("m2") or 0) > 0
        if tiene_precio and tiene_m2:
            # Si el flag está OFF, saltar bienvenida: tratar como listo
            # para ofrecer Petra directamente.
            if not _flag("embudo_requiere_bienvenida", default=True):
                return 'post_bienvenida'
            return 'confirmado_completo'
        return 'confirmado_sin_datos'
    return 'pendiente_confirmar'


# Imagen asociada por etapa (para el thumbnail del botón).
_IMG_ETAPA = {
    'ofrecer_petra_venta': '/static/images/propietarios/venta.webp',
    'ofrecer_petra_arriendo': '/static/images/propietarios/arriendo.webp',
    'ofrecer_credito': '/static/images/propietarios/credito.webp',
}


# -----------------------------------------------------------------------------
# Embudo: endpoint único para avanzar una etapa. El gate real es el PIN por
# rol (PIN_SEBASTIAN para confirmar_datos; PIN_FABRICIO para el resto).
# Token del panel = acceso a la pantalla; PIN = permiso de ejecución.
# -----------------------------------------------------------------------------

_ACCIONES_EMBUDO = {
    # accion         : (rol_requerido, columna_timestamp)
    'confirmar_datos':  ('sebastian', 'datos_confirmado_at'),
    'pedir_datos':      ('sebastian', 'datos_pedidos_a_propietario_at'),
    'bienvenida':       ('fabricio',  'bienvenida_at'),
    'ofrecer_petra':    ('fabricio',  'ofrecer_petra_at'),
    'ofrecer_credito':  ('fabricio',  'ofrecer_credito_at'),
    'mandato':          ('fabricio',  'mandato_at'),
}


def _verificar_pin(rol):
    """PIN de 4 dígitos por rol, configurable en env:
      PIN_SEBASTIAN, PIN_FABRICIO
    El PIN viaja en el form POST como 'pin'. Si el env no está configurado,
    no se exige (dev mode). Devuelve True/False.
    """
    env_key = 'PIN_SEBASTIAN' if rol == 'sebastian' else 'PIN_FABRICIO'
    expected = (os.environ.get(env_key) or "").strip()
    if not expected:
        return True  # dev mode: sin PIN exigido
    got = (request.form.get("pin") or "").strip()
    return got == expected


@petra_panel_bp.post("/pin/verificar")
def pin_verificar():
    """AJAX: valida PIN sin ejecutar acción. Usado por el JS para decidir si
    guardar el PIN en sessionStorage antes de enviar el form real.
    Request body: rol=fabricio|sebastian, pin=1234
    Response: 200 {"ok": true} o 401 {"ok": false}
    """
    from flask import jsonify
    rol = (request.form.get("rol") or "").strip()
    pin = (request.form.get("pin") or "").strip()
    env_key = 'PIN_SEBASTIAN' if rol == 'sebastian' else 'PIN_FABRICIO'
    expected = (os.environ.get(env_key) or "").strip()
    if not expected:
        return jsonify({"ok": True, "dev": True})
    if pin == expected:
        return jsonify({"ok": True})
    return jsonify({"ok": False}), 401


@petra_panel_bp.post("/inmueble/<int:iid>/etapa/<accion>")
def inmueble_etapa_avanzar(iid, accion):
    """Marca la etapa como completada (timestamp = NOW()). Idempotente:
    si ya estaba marcada, no la pisa. El PIN es el gate de ejecución."""
    _check_token()
    if accion not in _ACCIONES_EMBUDO:
        abort(400)
    req_role, col = _ACCIONES_EMBUDO[accion]
    token = (request.form.get("token") or "").strip()
    if not _verificar_pin(req_role):
        ref = request.form.get("volver") or request.referrer or url_for(
            "petra_panel.visitante_conjuntos", token=token)
        sep = "&" if "?" in ref else "?"
        return redirect(f"{ref}{sep}flash=pin_malo")
    # pedir_datos puede re-pedirse: siempre actualiza el timestamp
    cond = "" if accion == "pedir_datos" else f"AND {col} IS NULL"
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            f"UPDATE inmuebles_visitante "
            f"   SET {col} = NOW() "
            f" WHERE id = %s {cond}",
            (iid,))
    ref = request.form.get("volver") or request.referrer
    if ref:
        return redirect(ref)
    return redirect(url_for("petra_panel.visitante_conjuntos", token=token))


@petra_panel_bp.post("/inmueble/<int:iid>/etapa/<accion>/deshacer")
def inmueble_etapa_deshacer(iid, accion):
    _check_token()
    if accion not in _ACCIONES_EMBUDO:
        abort(400)
    req_role, col = _ACCIONES_EMBUDO[accion]
    if not _verificar_pin(req_role):
        ref = request.form.get("volver") or request.referrer or "/"
        sep = "&" if "?" in ref else "?"
        return redirect(f"{ref}{sep}flash=pin_malo")
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            f"UPDATE inmuebles_visitante SET {col} = NULL WHERE id = %s",
            (iid,))
    token = (request.form.get("token") or "").strip()
    ref = request.form.get("volver") or request.referrer
    if ref:
        return redirect(ref)
    return redirect(url_for("petra_panel.visitante_conjuntos", token=token))


# =============================================================================
# SALUD — Dashboard de estado tipo githubstatus.com
# =============================================================================

def _check_db():
    import time
    try:
        t0 = time.time()
        with _db._conexion_directa(timeout=3) as conn:
            conn.execute("SELECT 1").fetchone()
        ms = int((time.time() - t0) * 1000)
        return {"nombre": "Base de datos (Postgres)",
                "status": "ok" if ms < 500 else "warn",
                "detalle": f"respondió en {ms} ms",
                "bars": 4 if ms < 150 else (3 if ms < 500 else 2)}
    except Exception as e:
        return {"nombre": "Base de datos (Postgres)",
                "status": "down", "detalle": f"error: {type(e).__name__}",
                "bars": 0}


def _check_whatsapp_api():
    import requests
    tok = (os.environ.get("META_ACCESS_TOKEN") or "").strip()
    pid = (os.environ.get("META_PHONE_NUMBER_ID") or "").strip()
    if not tok or not pid:
        return {"nombre": "WhatsApp API (Meta)",
                "status": "down",
                "detalle": "faltan credenciales en env",
                "bars": 0,
                "diagnostico": {
                    "titulo": "Variables de entorno faltantes",
                    "lineas": [
                        f"• META_ACCESS_TOKEN: {'OK' if tok else 'VACÍO'}",
                        f"• META_PHONE_NUMBER_ID: {'OK' if pid else 'VACÍO'}",
                    ],
                    "accion": ("Configurá las dos variables en Render → "
                               "Environment → Add Environment Variable. "
                               "Las obtenés en Meta Business Manager → "
                               "WhatsApp → API Setup."),
                    "link": "https://dashboard.render.com",
                    "link_label": "Render dashboard",
                }}
    try:
        r = requests.get(
            f"https://graph.facebook.com/v20.0/{pid}",
            params={"fields": "verified_name,quality_rating,code_verification_status"},
            headers={"Authorization": f"Bearer {tok}"},
            timeout=5)
        if r.status_code != 200:
            body = r.text[:300]
            return {"nombre": "WhatsApp API (Meta)",
                    "status": "down",
                    "detalle": f"HTTP {r.status_code}",
                    "bars": 0,
                    "diagnostico": {
                        "titulo": f"Meta devolvió HTTP {r.status_code}",
                        "lineas": [f"• {body}"],
                        "accion": ("Probablemente el token expiró o fue "
                                   "revocado. Regenerá META_ACCESS_TOKEN "
                                   "en Meta Business Manager."),
                        "link": "https://business.facebook.com",
                        "link_label": "Meta Business Manager",
                    }}
        d = r.json()
        name = d.get("verified_name", "?")
        qual = d.get("quality_rating", "?")
        result = {"nombre": "WhatsApp API (Meta)",
                  "status": "ok" if qual.upper() in ("GREEN", "UNKNOWN") else "warn",
                  "detalle": f"{name} · quality: {qual}",
                  "bars": 4 if qual.upper() == "GREEN" else 3}
        if qual.upper() not in ("GREEN", "UNKNOWN"):
            result["diagnostico"] = {
                "titulo": f"Quality rating degradado: {qual}",
                "lineas": [
                    "• Los propietarios bloquean/reportan los mensajes",
                    "• O enviás a gente que no te escribió primero sin template",
                ],
                "accion": ("Bajá el volumen outbound, mejorá los templates, "
                           "y nunca mandes mensajes libres fuera de 24h. "
                           "Meta puede bajarte a amarillo/rojo si sigue."),
                "link": "https://business.facebook.com",
                "link_label": "Meta Business Manager",
            }
        return result
    except Exception as e:
        return {"nombre": "WhatsApp API (Meta)",
                "status": "down", "detalle": f"{type(e).__name__}",
                "bars": 0,
                "diagnostico": {
                    "titulo": "No se pudo contactar a Meta",
                    "lineas": [f"• {type(e).__name__}: {str(e)[:200]}"],
                    "accion": ("Puede ser timeout de red, token revocado, o "
                               "Meta caído. Reintentá en 1 min."),
                }}


def _check_scheduler():
    try:
        from app import scheduler as _sch
        s = getattr(_sch, "_scheduler", None)
        if s is None or not getattr(s, "running", False):
            return {"nombre": "Scheduler (APScheduler)",
                    "status": "down", "detalle": "no corre",
                    "bars": 0,
                    "diagnostico": {
                        "titulo": "APScheduler no está corriendo",
                        "lineas": ["• Todos los disparadores quedan congelados",
                                   "• Normalmente se arranca al boot de la app"],
                        "accion": ("Redeploy en Render para reiniciar la app. "
                                   "Si persiste, revisá los logs al boot "
                                   "— puede haber un job mal configurado."),
                        "link": "https://dashboard.render.com",
                        "link_label": "Render dashboard",
                    }}
        jobs = s.get_jobs()
        n = len(jobs)
        proximos = [j.next_run_time for j in jobs if j.next_run_time]
        prox = min(proximos).strftime("%Y-%m-%d %H:%M") if proximos else "—"
        return {"nombre": "Scheduler (APScheduler)",
                "status": "ok" if n > 0 else "warn",
                "detalle": f"{n} jobs · próximo {prox}",
                "bars": 4 if n > 0 else 2}
    except Exception as e:
        return {"nombre": "Scheduler (APScheduler)",
                "status": "down", "detalle": f"{type(e).__name__}",
                "bars": 0}


def _check_webhook_queue():
    try:
        with _db._conexion_directa(timeout=3) as conn:
            pending = conn.execute(
                "SELECT COUNT(*) FROM webhook_queue WHERE estado='pending'"
            ).fetchone()[0] or 0
            atrasado = conn.execute(
                "SELECT COUNT(*) FROM webhook_queue "
                "WHERE estado='pending' AND recibido_at < NOW() - INTERVAL '2 minutes'"
            ).fetchone()[0] or 0
            ultimo_error = conn.execute(
                "SELECT ultimo_error FROM webhook_queue "
                "WHERE ultimo_error IS NOT NULL "
                "ORDER BY recibido_at DESC LIMIT 1").fetchone()
        if atrasado > 0:
            return {"nombre": "Cola de webhooks",
                    "status": "warn",
                    "detalle": f"{pending} pendientes · {atrasado} atrasados",
                    "bars": 1 if atrasado > 20 else 2,
                    "diagnostico": {
                        "titulo": "El worker no está drenando",
                        "lineas": ([f"• último error: {ultimo_error[0][:200]}"]
                                   if ultimo_error else
                                   ["• sin errores registrados — probablemente el worker está parado"]),
                        "accion": ("Si el worker está parado, un redeploy en "
                                   "Render lo re-arranca. Si hay errores, "
                                   "revisá los logs del servicio."),
                        "link": "https://dashboard.render.com",
                        "link_label": "Render logs",
                    }}
        return {"nombre": "Cola de webhooks",
                "status": "ok",
                "detalle": f"{pending} en cola · drena bien",
                "bars": 4}
    except Exception as e:
        return {"nombre": "Cola de webhooks",
                "status": "down", "detalle": f"{type(e).__name__}",
                "bars": 0}


def _check_disco():
    import shutil
    try:
        t, u, f = shutil.disk_usage("/")
        pct_libre = int(f * 100 / t)
        gb_libre = f / (1024 ** 3)
        if pct_libre < 10:
            return {"nombre": "Disco",
                    "status": "down" if pct_libre < 5 else "warn",
                    "detalle": f"solo {pct_libre}% libre ({gb_libre:.1f} GB)",
                    "bars": 1 if pct_libre < 5 else 2}
        return {"nombre": "Disco",
                "status": "ok",
                "detalle": f"{pct_libre}% libre ({gb_libre:.1f} GB)",
                "bars": 4}
    except Exception as e:
        return {"nombre": "Disco", "status": "down",
                "detalle": str(e), "bars": 0}


def _check_mensajes_out_24h():
    try:
        with _db._conexion_directa(timeout=3) as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM mensajes WHERE direccion='out' "
                "AND fecha > NOW() - INTERVAL '24 hours'").fetchone()[0] or 0
            fallidos = conn.execute(
                "SELECT COUNT(*) FROM mensajes WHERE direccion='out' "
                "AND fecha > NOW() - INTERVAL '24 hours' AND estado_entrega='failed'"
            ).fetchone()[0] or 0
        if total == 0:
            return {"nombre": "Mensajes saliendo (24h)",
                    "status": "warn", "detalle": "0 enviados — flujo quieto",
                    "bars": 2}
        pct_fail = int(fallidos * 100 / total) if total else 0
        status = "ok" if pct_fail < 10 else ("warn" if pct_fail < 50 else "down")
        bars = 4 if pct_fail < 5 else (3 if pct_fail < 10 else (2 if pct_fail < 50 else 1))
        result = {"nombre": "Mensajes saliendo (24h)",
                  "status": status,
                  "detalle": f"{total} enviados · {pct_fail}% fallidos",
                  "bars": bars}
        if status != "ok":
            # Diagnóstico: contar por tipo de error
            with _db._conexion_directa(timeout=3) as conn:
                errores = _rows(conn,
                    """SELECT COALESCE(estado_entrega_error, 'sin detalle') AS err,
                              COUNT(*) AS n
                         FROM mensajes
                        WHERE direccion='out'
                          AND fecha > NOW() - INTERVAL '24 hours'
                          AND estado_entrega='failed'
                        GROUP BY err ORDER BY n DESC LIMIT 5""")
            diag_lineas = [f"• {e['n']}× {e['err'][:100]}" for e in errores]
            # Sugerencia según el error dominante
            dominante = (errores[0]["err"] if errores else "").lower()
            if "re-engagement" in dominante or "re_engagement" in dominante:
                accion = ("Fuera de la ventana de 24h. Meta rechaza mensajes "
                          "libres a propietarios que no te escribieron en las "
                          "últimas 24h. Solución: crear un **template** "
                          "aprobado en Meta Business y usarlo para el primer "
                          "contacto outbound.")
            elif "undeliverable" in dominante:
                accion = ("Número inválido o no registrado en WhatsApp. "
                          "Revisá que los teléfonos tengan '57' adelante y "
                          "que sean celulares reales.")
            elif "rate" in dominante or "limit" in dominante:
                accion = ("Rate-limit de Meta. Esperá o aumentá tu tier en "
                          "Meta Business Manager.")
            else:
                accion = ("Revisá el detalle de error arriba y consultá la "
                          "doc de Meta Cloud API.")
            result["diagnostico"] = {
                "titulo": "Errores dominantes (últimas 24h):",
                "lineas": diag_lineas,
                "accion": accion,
                "link": "https://developers.facebook.com/docs/whatsapp/cloud-api/support/error-codes",
                "link_label": "Códigos de error Meta",
            }
        return result
    except Exception as e:
        return {"nombre": "Mensajes saliendo (24h)",
                "status": "down", "detalle": str(e), "bars": 0}


def _check_embudo():
    try:
        with _db._conexion_directa(timeout=3) as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM inmuebles_visitante WHERE activo=TRUE"
            ).fetchone()[0] or 0
            confirmados = conn.execute(
                "SELECT COUNT(*) FROM inmuebles_visitante WHERE activo=TRUE "
                "AND datos_confirmado_at IS NOT NULL").fetchone()[0] or 0
            mandatos = conn.execute(
                "SELECT COUNT(*) FROM inmuebles_visitante WHERE activo=TRUE "
                "AND mandato_at IS NOT NULL").fetchone()[0] or 0
        return {"nombre": "Embudo propietarios",
                "status": "ok",
                "detalle": f"{total} activos · {confirmados} confirmados · {mandatos} mandatos",
                "bars": 4}
    except Exception as e:
        return {"nombre": "Embudo propietarios",
                "status": "down", "detalle": str(e), "bars": 0}


def _check_deploy_git():
    try:
        import subprocess
        sha = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            timeout=2).decode().strip()
        ts = subprocess.check_output(
            ["git", "log", "-1", "--format=%cr"],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            timeout=2).decode().strip()
        return {"nombre": "Deploy actual",
                "status": "ok",
                "detalle": f"commit {sha} · {ts}",
                "bars": 4}
    except Exception as e:
        return {"nombre": "Deploy actual",
                "status": "warn", "detalle": str(e)[:60], "bars": 2}


def _run_checks():
    """Corre todos los checks. Cada uno es isolated — si uno falla no tumba al resto."""
    checks = []
    for fn in [_check_db, _check_whatsapp_api, _check_scheduler,
               _check_webhook_queue, _check_disco, _check_mensajes_out_24h,
               _check_embudo, _check_deploy_git]:
        try:
            checks.append(fn())
        except Exception as e:
            checks.append({"nombre": fn.__name__,
                           "status": "down",
                           "detalle": f"check crasheó: {e}",
                           "bars": 0})
    return checks


def _global_status(checks):
    """Agrega el estado general: OK si todos OK, WARN si algún warn, DOWN si alguno down."""
    if any(c["status"] == "down" for c in checks):
        return "down", "Algo está caído"
    if any(c["status"] == "warn" for c in checks):
        return "warn", "Operativo con advertencias"
    return "ok", "Todo operativo"


@petra_panel_bp.get("/salud")
def salud_dashboard():
    """Dashboard de estado tipo githubstatus.com. Protegido por PANEL_TOKEN."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    checks = _run_checks()
    funnels = _run_funnels()
    estado, mensaje = _global_status(checks)
    from datetime import datetime
    return render_template(
        "petra_salud.html",
        checks=checks, funnels=funnels,
        estado=estado, mensaje=mensaje,
        verificado_en=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        token=token,
    )


@petra_panel_bp.get("/salud.json")
def salud_json():
    """Mismo check pero en JSON para que el frontend haga auto-refresh sin recargar."""
    _check_token()
    from flask import jsonify
    from datetime import datetime
    checks = _run_checks()
    funnels = _run_funnels()
    estado, mensaje = _global_status(checks)
    return jsonify({
        "estado": estado,
        "mensaje": mensaje,
        "verificado_en": datetime.now().strftime("%H:%M:%S"),
        "checks": checks,
        "funnels": funnels,
    })


@petra_panel_bp.post("/salud/smoke/wa")
def salud_smoke_wa():
    """Smoke test: manda un WA de prueba al número de Fabricio."""
    _check_token()
    if not _verificar_pin("fabricio"):
        from flask import jsonify
        return jsonify({"ok": False, "error": "PIN incorrecto"}), 401
    destino = (os.environ.get("PETRA_OPERADOR_PHONE") or "").strip()
    if not destino:
        from flask import jsonify
        return jsonify({"ok": False, "error": "PETRA_OPERADOR_PHONE no configurado"}), 400
    try:
        from app import whatsapp as _wa
        from datetime import datetime
        marca = datetime.now().strftime("%H:%M:%S")
        resp = _wa.send_text(
            destino,
            f"🧪 Smoke test de Petra — {marca}\n\nSi ves este mensaje, la salida WA funciona end-to-end.")
        from flask import jsonify
        wa_id = (resp or {}).get("messages", [{}])[0].get("id", "?")
        return jsonify({"ok": True, "wa_msg_id": wa_id,
                        "destino": destino, "hora": marca})
    except Exception as e:
        from flask import jsonify
        return jsonify({"ok": False, "error": str(e)}), 500


# =============================================================================
# SALUD — Funnels de progreso por tipo de persona
# =============================================================================

def _funnel_propietarios():
    sql = """
      SELECT
        COUNT(*) FILTER (WHERE activo)                                          AS total,
        COUNT(*) FILTER (WHERE activo AND datos_confirmado_at IS NULL)          AS pendiente,
        COUNT(*) FILTER (WHERE activo AND datos_confirmado_at IS NOT NULL
                         AND bienvenida_at IS NULL)                             AS confirmado,
        COUNT(*) FILTER (WHERE activo AND bienvenida_at IS NOT NULL
                         AND ofrecer_petra_at IS NULL)                          AS bienvenida,
        COUNT(*) FILTER (WHERE activo AND ofrecer_petra_at IS NOT NULL
                         AND ofrecer_credito_at IS NULL
                         AND mandato_at IS NULL)                                AS ofrecer_petra,
        COUNT(*) FILTER (WHERE activo AND ofrecer_credito_at IS NOT NULL
                         AND mandato_at IS NULL)                                AS ofrecer_credito,
        COUNT(*) FILTER (WHERE activo AND mandato_at IS NOT NULL)               AS mandato,
        COUNT(*) FILTER (WHERE NOT activo)                                      AS desactivados
      FROM inmuebles_visitante
    """
    with _db._conexion_directa(timeout=5) as conn:
        r = conn.execute(sql).fetchone()
    total = r[0] or 0
    requiere_bienvenida = _flag("embudo_requiere_bienvenida", default=True)
    if requiere_bienvenida:
        pasos = [
            ("⚪ Pendiente contacto (Sebas)",   r[1] or 0),
            ("🟡 Contactado · faltan datos",    r[2] or 0),
            ("✉️ Bienvenida enviada",           r[3] or 0),
            ("🏠 Ofrecida Petra",               r[4] or 0),
            ("💵 Ofrecida Crédito",             r[5] or 0),
            ("🤝 Mandato firmado",              r[6] or 0),
        ]
    else:
        # Flag OFF: ocultar paso bienvenida. Lo que estaba en "bienvenida"
        # se visualiza como "listo para ofrecer" (sin cambiar la DB).
        pasos = [
            ("⚪ Pendiente contacto (Sebas)",   r[1] or 0),
            ("🟡 Contactado · faltan datos",    r[2] or 0),
            ("🏠 Ofrecida Petra",               (r[4] or 0) + (r[3] or 0)),
            ("💵 Ofrecida Crédito",             r[5] or 0),
            ("🤝 Mandato firmado",              r[6] or 0),
        ]
    extra = f"{r[7] or 0} desactivados (no cuentan)"
    if not requiere_bienvenida:
        extra += " · paso bienvenida desactivado (flag)"
    return {
        "titulo": "🏠 Propietarios — Embudo",
        "total": total, "subtotal_label": "activos",
        "extra": extra,
        "pasos": [{"nombre": n, "n": v,
                   "pct": int(v * 100 / total) if total else 0} for n, v in pasos],
    }


def _funnel_agentes():
    # El rol y estado_agente viven en petra_contacto_roles (no en petra_contactos).
    sql = """
      SELECT
        COUNT(*)                                                                  AS total,
        COUNT(*) FILTER (WHERE r.metadata->>'estado_agente' = 'recolectando')             AS recolec,
        COUNT(*) FILTER (WHERE r.metadata->>'estado_agente' = 'en_capacitacion')          AS capa,
        COUNT(*) FILTER (WHERE r.metadata->>'estado_agente' = 'autorizacion_pendiente')   AS auto,
        COUNT(*) FILTER (WHERE r.metadata->>'estado_agente' IN ('activa','activo'))       AS activa,
        COUNT(*) FILTER (WHERE r.metadata->>'estado_agente' = 'pausada')                  AS pausada,
        COUNT(*) FILTER (WHERE r.metadata->>'estado_agente' IS NULL
                         OR r.metadata->>'estado_agente' = '')                             AS sin_estado
      FROM petra_contacto_roles r
      WHERE r.rol = 'agente_petra'
    """
    with _db._conexion_directa(timeout=5) as conn:
        r = conn.execute(sql).fetchone()
    total = r[0] or 0
    pasos = [
        ("🌱 Recolectando datos",        r[1] or 0),
        ("🎓 En capacitación",           r[2] or 0),
        ("📋 Autorización pendiente",    r[3] or 0),
        ("✅ Activa",                    r[4] or 0),
        ("⏸ Pausada",                   r[5] or 0),
    ]
    extra = ""
    if (r[6] or 0) > 0:
        extra = f"{r[6]} sin estado definido"
    return {
        "titulo": "👤 Agentes Petra — Flujo",
        "total": total, "subtotal_label": "agentes",
        "extra": extra,
        "pasos": [{"nombre": n, "n": v,
                   "pct": int(v * 100 / total) if total else 0} for n, v in pasos],
    }


def _funnel_visitantes():
    # Visitantes = contactos que NO tienen rol agente_petra.
    sql = """
      SELECT
        COUNT(DISTINCT pc.id)                                                    AS total,
        COUNT(DISTINCT pc.id) FILTER (WHERE pc.updated_at > NOW() - INTERVAL '7 days') AS activos_7d,
        COUNT(DISTINCT pc.id) FILTER (WHERE pc.meta->>'visitante_conjunto_id' IS NOT NULL) AS escaneo_qr,
        COUNT(DISTINCT i.interesado_telefono)                                    AS pidieron_contacto,
        COUNT(DISTINCT i.interesado_telefono) FILTER (WHERE i.estado = 'enviado') AS enviados_al_prop
      FROM petra_contactos pc
      LEFT JOIN petra_interesados_qr i ON i.interesado_telefono = pc.telefono
      WHERE NOT EXISTS (
        SELECT 1 FROM petra_contacto_roles r
        WHERE r.contacto_id = pc.id AND r.rol = 'agente_petra'
      )
    """
    try:
        with _db._conexion_directa(timeout=5) as conn:
            r = conn.execute(sql).fetchone()
    except Exception as e:
        return {"titulo": "👀 Visitantes QR", "total": 0, "subtotal_label": "",
                "extra": f"error: {type(e).__name__}", "pasos": []}
    total = r[0] or 0
    pasos = [
        ("👋 Escaneó QR en algún conjunto",          r[2] or 0),
        ("💬 Pidió contacto al propietario",          r[3] or 0),
        ("📤 Contacto enviado al propietario",        r[4] or 0),
    ]
    return {
        "titulo": "👀 Visitantes QR",
        "total": total, "subtotal_label": "contactos totales",
        "extra": f"{r[1] or 0} activos últimos 7 días",
        "pasos": [{"nombre": n, "n": v,
                   "pct": int(v * 100 / total) if total else 0} for n, v in pasos],
    }


def _run_funnels():
    """Corre los 3 funnels aislados."""
    fallbacks = {
        "_funnel_propietarios": "🏠 Propietarios — Embudo",
        "_funnel_agentes":      "👤 Agentes Petra — Flujo",
        "_funnel_visitantes":   "👀 Visitantes QR",
    }
    funnels = []
    for fn in [_funnel_propietarios, _funnel_agentes, _funnel_visitantes]:
        try:
            funnels.append(fn())
        except Exception as e:
            funnels.append({"titulo": fallbacks.get(fn.__name__, fn.__name__),
                            "total": 0, "subtotal_label": "",
                            "extra": f"error al consultar: {type(e).__name__}",
                            "pasos": []})
    return funnels


# =============================================================================
# FEATURE FLAGS — switches on/off desde /panel/petra/flags
# =============================================================================

import time as _time
_FLAGS_CACHE = {"data": {}, "ts": 0.0, "ttl": 30.0}


def _flag(nombre, default=False):
    """Lee un feature flag. Cachea 30s para no hammer DB en hot paths.
    Si el flag no existe en DB, devuelve `default`.
    Uso típico:
        from app.petra_panel import _flag
        if _flag("disparador_viernes_propietarios"):
            ...
    """
    now = _time.time()
    cache = _FLAGS_CACHE
    if now - cache["ts"] > cache["ttl"] or not cache["data"]:
        try:
            with _db._conexion_directa(timeout=3) as conn:
                rows = conn.execute(
                    "SELECT nombre, activo FROM petra_flags").fetchall()
            cache["data"] = {r[0]: bool(r[1]) for r in rows}
            cache["ts"] = now
        except Exception:
            # Si falla la DB, usar lo que haya cacheado (o default)
            pass
    return cache["data"].get(nombre, default)


def _flags_cache_bust():
    """Fuerza la próxima lectura a ir a DB. Se llama después de toggle."""
    _FLAGS_CACHE["ts"] = 0.0


@petra_panel_bp.get("/flags")
def flags_dashboard():
    """UI de feature flags. Grupos por categoría, toggle con PIN."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    flash = (request.args.get("flash") or "").strip()
    with _db._conexion_directa(timeout=5) as conn:
        rows = _rows(conn,
            "SELECT nombre, activo, categoria, descripcion, updated_at "
            "FROM petra_flags ORDER BY categoria, nombre")
    # Agrupar por categoría
    grupos = {}
    for f in rows:
        grupos.setdefault(f["categoria"], []).append(f)
    return render_template(
        "petra_flags.html",
        grupos=grupos, token=token, flash=flash,
    )


@petra_panel_bp.post("/flags/<nombre>/toggle")
def flags_toggle(nombre):
    """Toggle activo/inactivo. Requiere PIN de Fabricio."""
    _check_token()
    token = (request.form.get("token") or "").strip()
    if not _verificar_pin("fabricio"):
        return redirect(url_for("petra_panel.flags_dashboard",
                                token=token, flash="pin_malo"))
    with _db._conexion_directa(timeout=5) as conn:
        row = conn.execute(
            "SELECT activo FROM petra_flags WHERE nombre=%s", (nombre,)
        ).fetchone()
        if not row:
            return redirect(url_for("petra_panel.flags_dashboard",
                                    token=token, flash="no_existe"))
        nuevo = not bool(row[0])
        conn.execute(
            "UPDATE petra_flags SET activo=%s, updated_at=NOW() "
            "WHERE nombre=%s", (nuevo, nombre))
    _flags_cache_bust()
    ref = (request.headers.get("Referer") or "")
    if "/v2/automatizaciones" in ref:
        return redirect(url_for("petra_panel.panel_v2_automatizaciones",
                                token=token, flash="ok"))
    return redirect(url_for("petra_panel.flags_dashboard",
                            token=token, flash="ok"))


# =============================================================================
# PASOS — Detalle persona-a-persona de propietarios, agentes y visitantes
# con su etapa actual, agrupados por paso del embudo.
# =============================================================================

def _detalle_propietarios():
    """Lista inmuebles activos con dueño + paso actual + última actividad."""
    sql = """
      SELECT iv.id, iv.tipo, iv.nro, iv.operacion, iv.precio, iv.m2,
             iv.propietario_telefono,
             iv.datos_confirmado_at, iv.bienvenida_at,
             iv.ofrecer_petra_at, iv.ofrecer_credito_at, iv.mandato_at,
             iv.creado_en,
             cv.nombre AS conjunto_nombre,
             cv.codigo AS conjunto_codigo
        FROM inmuebles_visitante iv
        LEFT JOIN conjuntos_visitante cv ON cv.id = iv.conjunto_id
       WHERE iv.activo = TRUE
       ORDER BY iv.creado_en DESC
    """
    with _db._conexion_directa(timeout=5) as conn:
        rows = _rows(conn, sql)
    for r in rows:
        if r.get("mandato_at"):
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "mandato", "🤝 Mandato firmado", "mandato"
            r["ult_actividad"] = r["mandato_at"]
        elif r.get("ofrecer_credito_at"):
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "credito", "💵 Ofrecido Crédito", "credito"
            r["ult_actividad"] = r["ofrecer_credito_at"]
        elif r.get("ofrecer_petra_at"):
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "ofrecer", "🏠 Ofrecida Petra", "ofrecer"
            r["ult_actividad"] = r["ofrecer_petra_at"]
        elif r.get("bienvenida_at"):
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "bienvenida", "✉️ Bienvenida enviada", "bienvenida"
            r["ult_actividad"] = r["bienvenida_at"]
        elif r.get("datos_confirmado_at"):
            tiene_datos = (r.get("precio") or 0) > 0 and (r.get("m2") or 0) > 0
            r["etapa"] = "confirmado"
            r["etapa_label"] = "📝 Datos completos · listo bienvenida" if tiene_datos \
                else "🟡 Contactado · faltan datos"
            r["etapa_cls"] = "confirmado"
            r["ult_actividad"] = r["datos_confirmado_at"]
        else:
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "pendiente", "⚪ Pendiente contacto (Sebas)", "pendiente"
            r["ult_actividad"] = r["creado_en"]
        r["codigo"] = f"P{r['id']:04d}"
    # Agrupar por etapa en orden del embudo
    orden = ["pendiente", "confirmado", "bienvenida", "ofrecer",
             "credito", "mandato"]
    grupos = {k: [] for k in orden}
    for r in rows:
        grupos[r["etapa"]].append(r)
    return [(k, grupos[k]) for k in orden if grupos[k]]


def _detalle_agentes():
    """Lista agentes Petra con su estado + última actividad."""
    sql = """
      SELECT c.telefono, c.nombre, c.updated_at,
             r.metadata->>'estado_agente' AS estado_agente,
             r.metadata->>'ciudad' AS ciudad,
             r.metadata->>'videos_vistos' AS videos_vistos,
             c.created_at
        FROM petra_contacto_roles r
        JOIN petra_contactos c ON c.id = r.contacto_id
       WHERE r.rol = 'agente_petra'
       ORDER BY c.updated_at DESC NULLS LAST
    """
    with _db._conexion_directa(timeout=5) as conn:
        rows = _rows(conn, sql)
    for r in rows:
        est = (r.get("estado_agente") or "").lower()
        if est == "recolectando":
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "recolectando", "🌱 Recolectando datos", "pendiente"
        elif est == "en_capacitacion":
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "capacitacion", "🎓 En capacitación", "confirmado"
        elif est == "autorizacion_pendiente":
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "autorizacion", "📋 Autorización pendiente", "bienvenida"
        elif est in ("activa", "activo"):
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "activa", "✅ Activa", "mandato"
        elif est == "pausada":
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "pausada", "⏸ Pausada", "credito"
        else:
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "sin_estado", "❓ Sin estado", "pendiente"
    orden = ["recolectando", "capacitacion", "autorizacion", "activa",
             "pausada", "sin_estado"]
    grupos = {k: [] for k in orden}
    for r in rows:
        grupos[r["etapa"]].append(r)
    return [(k, grupos[k]) for k in orden if grupos[k]]


def _detalle_visitantes():
    """Visitantes QR (contactos NO-agentes) activos último mes."""
    sql = """
      SELECT pc.telefono, pc.nombre, pc.updated_at, pc.created_at,
             pc.meta->>'visitante_conjunto_id' AS conjunto_id,
             pc.meta->>'visitante_estado' AS estado_v,
             (SELECT COUNT(*) FROM petra_interesados_qr i
               WHERE i.interesado_telefono = pc.telefono) AS n_pidio
        FROM petra_contactos pc
       WHERE NOT EXISTS (
         SELECT 1 FROM petra_contacto_roles r
         WHERE r.contacto_id = pc.id AND r.rol = 'agente_petra'
       )
         AND pc.updated_at > NOW() - INTERVAL '30 days'
       ORDER BY pc.updated_at DESC
       LIMIT 500
    """
    try:
        with _db._conexion_directa(timeout=5) as conn:
            rows = _rows(conn, sql)
    except Exception:
        rows = []
    for r in rows:
        if (r.get("n_pidio") or 0) > 0:
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "pidio_contacto", "💬 Pidió contacto a propietario", "mandato"
            r["ult_actividad"] = r["updated_at"]
        elif r.get("conjunto_id"):
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "escaneo", "👋 Escaneó QR", "confirmado"
            r["ult_actividad"] = r["updated_at"]
        else:
            r["etapa"], r["etapa_label"], r["etapa_cls"] = \
                "sin_actividad", "👀 Sin actividad clara", "pendiente"
            r["ult_actividad"] = r["updated_at"]
    orden = ["pidio_contacto", "escaneo", "sin_actividad"]
    grupos = {k: [] for k in orden}
    for r in rows:
        grupos[r["etapa"]].append(r)
    return [(k, grupos[k]) for k in orden if grupos[k]]


@petra_panel_bp.get("/pasos")
def pasos_personas():
    """Detalle persona-a-persona de propietarios, agentes y visitantes QR."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    tipo = (request.args.get("tipo") or "propietarios").strip()
    if tipo == "agentes":
        grupos = _detalle_agentes()
        titulo = "👤 Agentes Petra"
    elif tipo == "visitantes":
        grupos = _detalle_visitantes()
        titulo = "👀 Visitantes QR"
    else:
        tipo = "propietarios"
        grupos = _detalle_propietarios()
        titulo = "🏠 Propietarios"
    total = sum(len(g[1]) for g in grupos)
    return render_template(
        "petra_pasos.html",
        tipo=tipo, grupos=grupos, titulo=titulo,
        total=total, token=token,
    )


# =============================================================================
# DESPLIEGUES — Botón "Promover staging → prod"
# =============================================================================

def _gh_compare(base="main", head="develop"):
    """GitHub API: compara base vs head. Devuelve dict con ahead_by,
    behind_by, commits (lista). Sin auth necesaria si el repo es público,
    pero con GITHUB_TOKEN evita rate-limit de 60 req/h."""
    import requests as _rq
    tok = (os.environ.get("GITHUB_TOKEN") or "").strip()
    headers = {"Accept": "application/vnd.github+json"}
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    r = _rq.get(
        f"https://api.github.com/repos/fabricio754/petra-inmuebles/compare/{base}...{head}",
        headers=headers, timeout=10,
    )
    if r.status_code != 200:
        return {"error": f"HTTP {r.status_code}: {r.text[:200]}"}
    d = r.json()
    return {
        "ahead_by": d.get("ahead_by", 0),
        "behind_by": d.get("behind_by", 0),
        "commits": [
            {
                "sha": c.get("sha", "")[:7],
                "message": (c.get("commit", {}).get("message") or "").split("\n")[0][:120],
                "author": c.get("commit", {}).get("author", {}).get("name", ""),
                "date": c.get("commit", {}).get("author", {}).get("date", "")[:10],
            }
            for c in d.get("commits", [])[-30:]  # máximo 30 commits
        ],
    }


def _gh_merge_dev_into_main(commit_message=None):
    """Mergea develop → main via GitHub API. Requires GITHUB_TOKEN con
    permiso de push a main."""
    import requests as _rq
    tok = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not tok:
        return {"ok": False, "error": "GITHUB_TOKEN no configurado en env"}
    from datetime import datetime
    msg = commit_message or f"🚀 Promoción staging → prod · {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    r = _rq.post(
        "https://api.github.com/repos/fabricio754/petra-inmuebles/merges",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {tok}",
            "Content-Type": "application/json",
        },
        json={"base": "main", "head": "develop", "commit_message": msg},
        timeout=20,
    )
    if r.status_code == 201:
        d = r.json()
        return {"ok": True, "sha": d.get("sha", "")[:7], "message": msg}
    if r.status_code == 204:
        return {"ok": True, "noop": True, "message": "Nada para mergear — ya está todo en prod"}
    if r.status_code == 409:
        return {"ok": False, "error": "Conflicto de merge. Resolvé a mano."}
    return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:200]}"}


# Ventana horaria de despliegue: por default 23:00–06:00 Colombia (America/Bogota).
# Configurable con PETRA_DEPLOY_WINDOW="23-6" o similar. Fuera de la ventana el
# botón promover se deshabilita (el bot está siendo usado, no queremos caídas).
# Override de emergencia: pasar fuerza=1 en el POST (requiere PIN igual).
_DEPLOY_WINDOW_DEFAULT = "20-6"


def _parse_window(spec):
    """'23-6' → (23, 6). Rango cruza medianoche si inicio > fin."""
    try:
        a, b = spec.split("-")
        return int(a) % 24, int(b) % 24
    except Exception:
        return 23, 6


def _ahora_bogota_hora():
    """Devuelve la hora (0-23) en America/Bogota (UTC-5, sin DST)."""
    from datetime import datetime, timezone, timedelta
    return (datetime.now(timezone.utc) + timedelta(hours=-5)).hour


def _en_ventana_despliegue():
    """True si la hora local (Bogotá) cae en la ventana configurada."""
    spec = (os.environ.get("PETRA_DEPLOY_WINDOW") or _DEPLOY_WINDOW_DEFAULT).strip()
    inicio, fin = _parse_window(spec)
    h = _ahora_bogota_hora()
    if inicio <= fin:
        return inicio <= h < fin
    # Cruza medianoche: 23-6 = [23,24) ∪ [0,6)
    return h >= inicio or h < fin


def _gh_prs_abiertos_a_main():
    """Lista PRs abiertos con base=main. Devuelve [{number, title, head, url}]."""
    import requests as _rq
    tok = (os.environ.get("GITHUB_TOKEN_FABRICIO")
           or os.environ.get("GITHUB_TOKEN") or "").strip()
    headers = {"Accept": "application/vnd.github+json"}
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    r = _rq.get(
        "https://api.github.com/repos/fabricio754/petra-inmuebles/pulls"
        "?state=open&base=main", headers=headers, timeout=10,
    )
    if r.status_code != 200:
        return []
    return [{
        "number": p.get("number"),
        "title": p.get("title", "")[:120],
        "head": (p.get("head") or {}).get("ref", ""),
        "url": p.get("html_url", ""),
    } for p in r.json()]


@petra_panel_bp.get("/deploys")
def deploys_dashboard():
    """Pantalla: ver pendientes + PRs abiertos para aprobar+mergear."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    cmp = _gh_compare(base="main", head="develop")
    spec = (os.environ.get("PETRA_DEPLOY_WINDOW") or _DEPLOY_WINDOW_DEFAULT).strip()
    inicio, fin = _parse_window(spec)
    return render_template(
        "petra_deploys.html",
        cmp=cmp, token=token,
        is_staging=(os.environ.get("MODO_STAGING") or "").strip() == "1",
        ventana_abierta=_en_ventana_despliegue(),
        ventana_inicio=inicio,
        ventana_fin=fin,
        hora_bogota=_ahora_bogota_hora(),
        prs_abiertos=_gh_prs_abiertos_a_main(),
    )


def _gh_aprobar_y_mergear_pr(pr_number):
    """Aprueba el PR como @fabricio754 y lo mergea. Requiere
    GITHUB_TOKEN_FABRICIO (PAT personal, scope repo). Si falta, falla."""
    import requests as _rq
    tok = (os.environ.get("GITHUB_TOKEN_FABRICIO")
           or os.environ.get("GITHUB_TOKEN") or "").strip()
    if not tok:
        return {"ok": False, "error": "GITHUB_TOKEN_FABRICIO no configurado en env"}
    repo = "fabricio754/petra-inmuebles"
    headers = {"Accept": "application/vnd.github+json",
               "Authorization": f"Bearer {tok}",
               "Content-Type": "application/json"}
    # 1) Aprobar como Fabricio.
    r = _rq.post(
        f"https://api.github.com/repos/{repo}/pulls/{pr_number}/reviews",
        headers=headers, json={"event": "APPROVE"}, timeout=20,
    )
    if r.status_code not in (200, 201):
        return {"ok": False, "error": f"Approve fallo HTTP {r.status_code}: {r.text[:200]}"}
    # 2) Mergear.
    r = _rq.put(
        f"https://api.github.com/repos/{repo}/pulls/{pr_number}/merge",
        headers=headers, json={"merge_method": "merge"}, timeout=20,
    )
    if r.status_code == 200:
        return {"ok": True, "sha": (r.json().get("sha") or "")[:7]}
    return {"ok": False, "error": f"Merge fallo HTTP {r.status_code}: {r.text[:200]}"}


@petra_panel_bp.post("/deploys/aprobar")
def deploys_aprobar():
    """Aprueba+mergea un PR develop→main. Requiere PIN de Fabricio.

    Este es el ÚNICO camino para mergear a prod. GitHub tiene branch
    protection con CODEOWNERS=@fabricio754 → ningún otro merge pasa.
    El panel usa GITHUB_TOKEN_FABRICIO (PAT personal) para aprobar
    como Fabricio y mergear en una sola acción atómica."""
    _check_token()
    from flask import jsonify
    if not _verificar_pin("fabricio"):
        return jsonify({"ok": False, "error": "PIN incorrecto"}), 401
    if (os.environ.get("MODO_STAGING") or "").strip() == "1":
        return jsonify({"ok": False,
                        "error": "No se puede aprobar desde staging. Hacelo desde prod."}), 400
    if not _en_ventana_despliegue() and not (request.form.get("fuerza") or "").strip() == "1":
        return jsonify({"ok": False, "error": "Fuera de ventana (20–06 Bogotá). "
                        "Si es emergencia, mandá fuerza=1.", "fuera_ventana": True}), 423
    try:
        pr_number = int((request.form.get("pr") or "").strip())
    except Exception:
        return jsonify({"ok": False, "error": "Falta ?pr=NNN"}), 400
    return jsonify(_gh_aprobar_y_mergear_pr(pr_number))


# =============================================================================
# OBSERVABILIDAD — dashboard que agrega petra_paso_eventos
# =============================================================================

def _stats_por_etapa(ambiente, horas):
    """Devuelve lista de etapas con stats (últimas N horas), ordenadas por
    volumen descendente."""
    sql = """
      SELECT etapa,
             COUNT(*)                                       AS total,
             COUNT(*) FILTER (WHERE resultado='ok')         AS ok,
             COUNT(*) FILTER (WHERE resultado='fallo')      AS fallo,
             COUNT(*) FILTER (WHERE resultado='timeout')    AS timeout,
             PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY tiempo_ms)   AS p50,
             PERCENTILE_DISC(0.95) WITHIN GROUP (ORDER BY tiempo_ms)  AS p95,
             MAX(tiempo_ms)                                 AS p_max,
             (SELECT error FROM petra_paso_eventos p2
               WHERE p2.etapa = p.etapa AND p2.ambiente = p.ambiente
                 AND p2.resultado = 'fallo'
                 AND p2.ts > NOW() - INTERVAL '%s hours'
               ORDER BY p2.ts DESC LIMIT 1)                 AS ultimo_error
        FROM petra_paso_eventos p
       WHERE ambiente = %s
         AND ts > NOW() - INTERVAL '%s hours'
       GROUP BY etapa, ambiente
       ORDER BY total DESC
       LIMIT 50
    """
    try:
        with _db._conexion_directa(timeout=5) as conn:
            rows = _rows(conn, sql, (horas, ambiente, horas))
    except Exception as e:
        return [{"error_global": str(e)}]
    for r in rows:
        total = r.get("total") or 0
        ok = r.get("ok") or 0
        r["pct_ok"] = int(ok * 100 / total) if total else 0
        if r["pct_ok"] >= 95:
            r["status"] = "ok"
        elif r["pct_ok"] >= 80:
            r["status"] = "warn"
        else:
            r["status"] = "down"
    return rows


@petra_panel_bp.get("/observabilidad")
def observabilidad_dashboard():
    """Dashboard de observabilidad por paso. Muestra comparación lado a
    lado prod vs staging con % éxito, latencias, último error por etapa."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    horas = int(request.args.get("horas") or 24)
    prod = _stats_por_etapa("prod", horas)
    staging = _stats_por_etapa("staging", horas)
    # Unificar lista de etapas que apararecen en cualquiera de los dos
    etapas = sorted(set(
        [r["etapa"] for r in prod if "etapa" in r] +
        [r["etapa"] for r in staging if "etapa" in r]
    ))
    prod_by = {r["etapa"]: r for r in prod if "etapa" in r}
    staging_by = {r["etapa"]: r for r in staging if "etapa" in r}
    rows = []
    for e in etapas:
        rows.append({
            "etapa": e,
            "prod": prod_by.get(e),
            "staging": staging_by.get(e),
        })
    return render_template(
        "petra_observabilidad.html",
        rows=rows, horas=horas, token=token,
        total_eventos_prod=sum(r.get("total", 0) for r in prod if "etapa" in r),
        total_eventos_staging=sum(r.get("total", 0) for r in staging if "etapa" in r),
    )


@petra_panel_bp.get("/observabilidad.json")
def observabilidad_json():
    """JSON para auto-refresh del dashboard sin recargar."""
    _check_token()
    from flask import jsonify
    horas = int(request.args.get("horas") or 24)
    return jsonify({
        "horas": horas,
        "prod": _stats_por_etapa("prod", horas),
        "staging": _stats_por_etapa("staging", horas),
    })


# =============================================================================
# STAGING WHITELIST — gestión desde el panel
# =============================================================================

@petra_panel_bp.get("/staging-whitelist")
def staging_whitelist_dashboard():
    """Pantalla para gestionar la whitelist del router staging."""
    _check_token()
    token = (request.args.get("token") or "").strip()
    flash = (request.args.get("flash") or "").strip()
    with _db._conexion_directa(timeout=5) as conn:
        rows = _rows(conn,
            "SELECT telefono, nota, creado_en "
            "FROM petra_staging_whitelist ORDER BY creado_en DESC")
    router_url = (os.environ.get("PETRA_STAGING_URL") or "").strip()
    is_staging_panel = (os.environ.get("MODO_STAGING") or "").strip() == "1"
    return render_template(
        "petra_staging_whitelist.html",
        rows=rows, token=token, flash=flash,
        router_url=router_url, is_staging_panel=is_staging_panel,
    )


def _whitelist_redirect(token, flash):
    """Vuelve a /v2/whitelist si venimos de ahí; si no, al v1."""
    ref = (request.headers.get("Referer") or "")
    if "/v2/whitelist" in ref:
        return redirect(url_for("petra_panel.panel_v2_whitelist",
                                token=token, flash=flash))
    return redirect(url_for("petra_panel.staging_whitelist_dashboard",
                            token=token, flash=flash))


@petra_panel_bp.post("/staging-whitelist/agregar")
def staging_whitelist_agregar():
    """Agrega un teléfono a la whitelist. Requiere PIN de Fabricio."""
    _check_token()
    token = (request.form.get("token") or "").strip()
    if not _verificar_pin("fabricio"):
        return _whitelist_redirect(token, "pin_malo")
    telefono = (request.form.get("telefono") or "").strip()
    nota = (request.form.get("nota") or "").strip() or None
    # Normalizar: solo dígitos, debe empezar con 57 (Colombia)
    import re as _re
    tel_limpio = _re.sub(r"\D", "", telefono)
    if not tel_limpio or len(tel_limpio) < 10:
        return _whitelist_redirect(token, "telefono_invalido")
    if len(tel_limpio) == 10 and tel_limpio.startswith("3"):
        tel_limpio = "57" + tel_limpio
    try:
        with _db._conexion_directa(timeout=5) as conn:
            conn.execute(
                "INSERT INTO petra_staging_whitelist (telefono, nota) "
                "VALUES (%s, %s) ON CONFLICT (telefono) DO UPDATE "
                "SET nota = EXCLUDED.nota",
                (tel_limpio, nota))
        # Invalidar cache del router
        try:
            from app.staging_router import whitelist_cache_bust
            whitelist_cache_bust()
        except Exception:
            pass
    except Exception:
        return _whitelist_redirect(token, "error")
    return _whitelist_redirect(token, "agregado")


@petra_panel_bp.post("/staging-whitelist/<telefono>/eliminar")
def staging_whitelist_eliminar(telefono):
    """Quita un teléfono de la whitelist. Requiere PIN de Fabricio."""
    _check_token()
    token = (request.form.get("token") or "").strip()
    if not _verificar_pin("fabricio"):
        return _whitelist_redirect(token, "pin_malo")
    try:
        with _db._conexion_directa(timeout=5) as conn:
            conn.execute("DELETE FROM petra_staging_whitelist WHERE telefono=%s",
                         (telefono,))
        try:
            from app.staging_router import whitelist_cache_bust
            whitelist_cache_bust()
        except Exception:
            pass
    except Exception:
        return _whitelist_redirect(token, "error")
    return _whitelist_redirect(token, "eliminado")


# ────────────────────────────────────────────────────────────────────
# Kapso — endpoint de prueba para enviar templates via el BSP.
# ────────────────────────────────────────────────────────────────────
@petra_panel_bp.get("/kapso/test-template")
def kapso_test_template():
    """Dispara un envío de template vía Kapso para probar la integración.

    Query params:
      token    = PANEL_TOKEN (requerido).
      to       = destinatario E.164 (ej. +573001301331).
      template = nombre del template (default: petra_test_hola).
      lang     = código idioma (default: es_ES).

    Devuelve JSON con el resultado del POST a Kapso para debug.
    """
    from flask import jsonify
    from app import petra_kapso as _kapso
    _check_token()

    to = (request.args.get("to") or "").strip()
    if not to:
        return jsonify({"error": "falta ?to=+57..."}), 400
    tpl = (request.args.get("template") or "petra_test_hola").strip()
    lang = (request.args.get("lang") or "es_ES").strip()

    if not _kapso._is_ready():
        return jsonify({
            "error": "kapso_no_configurado",
            "msg": "Faltan env vars KAPSO_API_KEY, KAPSO_BASE_URL o KAPSO_PHONE_NUMBER_ID",
        }), 500

    resultado = _kapso.send_template(to=to, template_name=tpl, language=lang)
    return jsonify(resultado), (200 if resultado.get("ok") else 502)


@petra_panel_bp.get("/v2/kapso/test-create-template")
def panel_v2_kapso_test_create_template():
    """Diagnostico: intenta crear una template minima en la WABA activa
    via el proxy de Kapso. Devuelve el status y body crudo de Meta/Kapso.
    """
    _check_token()
    from flask import jsonify
    from app import petra_kapso as _kapso_mod
    import json as _json
    import requests as _req

    k_base, k_api_key, _k_phone, k_version = _kapso_mod._config()
    waba_id = (_kapso_mod._waba_id_activo()
               or (os.environ.get("KAPSO_WABA_ID") or "").strip())
    if not (k_api_key and waba_id):
        return jsonify({"ok": False, "msg": "falta api key o waba"}), 500

    payload = {
        "name": "diag_test_coex_" + str(int(_time.time())),
        "language": "es",
        "category": "MARKETING",
        "components": [{"type": "BODY", "text": "Hola, prueba diagnostico."}],
    }
    try:
        r = _req.post(
            f"{k_base}/{k_version}/{waba_id}/message_templates",
            headers={"X-API-Key": k_api_key,
                     "Content-Type": "application/json"},
            data=_json.dumps(payload),
            timeout=30,
        )
        try:
            body = r.json()
        except Exception:
            body = r.text[:500]
        return jsonify({
            "waba_id": waba_id,
            "url": f"{k_base}/{k_version}/{waba_id}/message_templates",
            "status": r.status_code,
            "body": body,
            "sent_payload": payload,
        })
    except Exception as e:
        return jsonify({"ok": False, "exception": str(e)}), 500


def _kapso_sync_numeros_con_db():
    """Pide a Kapso los numeros actualmente conectados y reconcilia
    con petra_kapso_numeros: inserta los que faltan, borra los que
    Kapso ya no tiene, y si solo queda uno lo marca activo.

    Se corre al abrir /v2/kapso para que la vista nunca muestre
    numeros fantasma.
    """
    from app import petra_kapso as _kapso_mod
    import requests as _rq
    import logging as _lg
    log = _lg.getLogger(__name__)

    base, api_key, _k_phone, version = _kapso_mod._config()
    if not api_key:
        return
    # WABAs posibles: la activa en DB + la del env + las ya guardadas
    wabas = set()
    for w in (_kapso_mod._waba_id_activo(),
              (os.environ.get("KAPSO_WABA_ID") or "").strip()):
        if w:
            wabas.add(w)
    try:
        with _db._conexion_directa() as conn, conn.cursor() as cur:
            cur.execute("SELECT DISTINCT waba_id FROM petra_kapso_numeros "
                        "WHERE waba_id IS NOT NULL")
            for (w,) in cur.fetchall():
                if w:
                    wabas.add(w.strip())
    except Exception:
        pass
    if not wabas:
        return

    vistos = {}  # phone_id -> {waba_id, e164, label}
    for waba in wabas:
        url = f"{base}/{version}/{waba}/phone_numbers"
        try:
            r = _rq.get(url, headers={"X-API-Key": api_key}, timeout=15)
        except Exception as e:
            log.debug("[kapso-sync] GET %s fallo: %s", url, e)
            continue
        if not r.ok:
            continue
        for num in (r.json() or {}).get("data") or []:
            pid = str(num.get("id") or "").strip()
            if not pid:
                continue
            raw = (num.get("display_phone_number") or "").replace(" ", "")
            e164 = ("+" + raw.lstrip("+")) if raw else None
            vistos[pid] = {
                "waba_id": waba,
                "e164": e164,
                "label": (num.get("verified_name") or e164 or "Número Kapso"),
            }

    if not vistos:
        return  # ninguna WABA respondio bien, no toco DB

    try:
        with _db._conexion_directa() as conn, conn.cursor() as cur:
            # Upsert de lo que vimos
            for pid, info in vistos.items():
                cur.execute("""
                    INSERT INTO petra_kapso_numeros (phone_id, waba_id, e164, label)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (phone_id) DO UPDATE
                      SET waba_id = EXCLUDED.waba_id,
                          e164    = COALESCE(EXCLUDED.e164, petra_kapso_numeros.e164),
                          label   = COALESCE(EXCLUDED.label, petra_kapso_numeros.label)
                """, (pid, info["waba_id"], info["e164"], info["label"]))
            # Borrar los que Kapso ya no reporta
            cur.execute("SELECT id, phone_id FROM petra_kapso_numeros")
            for row_id, pid in cur.fetchall():
                if pid not in vistos:
                    cur.execute(
                        "DELETE FROM petra_kapso_numeros WHERE id = %s",
                        (row_id,))
            # Si queda exactamente uno y nadie activo, actívalo
            cur.execute(
                "SELECT COUNT(*) FROM petra_kapso_numeros WHERE activo")
            activos = cur.fetchone()[0] or 0
            if activos == 0:
                cur.execute(
                    "SELECT COUNT(*), MIN(id) FROM petra_kapso_numeros")
                total, first_id = cur.fetchone()
                if total == 1 and first_id:
                    cur.execute(
                        "UPDATE petra_kapso_numeros SET activo = TRUE "
                        "WHERE id = %s", (first_id,))
            conn.commit()
    except Exception as e:
        log.warning("[kapso-sync] reconciliacion DB fallo: %s", e)


@petra_panel_bp.get("/v2/kapso")
def panel_v2_kapso():
    """Panel v2: página de Kapso. Muestra el estado del número conectado
    al BSP y permite enviar un template manual de prueba. Sincroniza
    automaticamente con Kapso al abrir la vista.
    """
    from app import petra_kapso as _kapso
    _check_token()
    token = (request.args.get("token") or "").strip()

    # Auto-sync con Kapso antes de renderizar (best effort)
    try:
        _kapso_sync_numeros_con_db()
    except Exception as e:
        logging.getLogger(__name__).warning(
            "[kapso-panel] auto-sync fallo: %s", e)

    base, api_key, phone_id, _version = _kapso._config()
    waba_id = _kapso._waba_id_activo() or (os.environ.get("KAPSO_WABA_ID") or "").strip()
    cfg = {
        "ready": bool(api_key and phone_id),
        "phone_id": phone_id or "—",
        "waba_id": waba_id or "",
        "base": base or "—",
    }

    numeros = []
    try:
        with _db._conexion_directa() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT k.id, k.phone_id, k.waba_id,
                       COALESCE(w.phone_e164, k.e164)      AS e164,
                       COALESCE(w.display_name, k.label)   AS label,
                       k.activo
                  FROM petra_kapso_numeros k
                  LEFT JOIN waba_conectadas w
                         ON w.phone_number_id = k.phone_id
                 ORDER BY k.activo DESC, k.creado_en ASC""")
            for r in cur.fetchall():
                numeros.append({
                    "id": r[0], "phone_id": r[1], "waba_id": r[2],
                    "e164": r[3], "label": r[4], "activo": bool(r[5]),
                })
    except Exception as e:
        logging.getLogger(__name__).warning(
            "[kapso-panel] no pude leer numeros: %s", e)

    return render_template("petra_panel_v2_kapso.html",
                           token=token, cfg=cfg, numeros=numeros)


@petra_panel_bp.post("/v2/kapso/numeros/agregar")
def panel_v2_kapso_numeros_agregar():
    from flask import jsonify
    _check_token()
    phone_id = (request.form.get("phone_id") or "").strip()
    waba_id = (request.form.get("waba_id") or "").strip() or None
    e164 = (request.form.get("e164") or "").strip() or None
    label = (request.form.get("label") or "").strip() or None
    if not phone_id:
        return jsonify({"ok": False, "msg": "phone_id requerido"}), 400
    with _db._conexion_directa() as conn, conn.cursor() as cur:
        cur.execute("""INSERT INTO petra_kapso_numeros (phone_id, waba_id, e164, label)
                       VALUES (%s, %s, %s, %s)
                       ON CONFLICT (phone_id) DO UPDATE
                         SET waba_id = EXCLUDED.waba_id,
                             e164    = EXCLUDED.e164,
                             label   = EXCLUDED.label
                       RETURNING id""",
                    (phone_id, waba_id, e164, label))
        nid = cur.fetchone()[0]
        conn.commit()
    return jsonify({"ok": True, "id": nid})


@petra_panel_bp.post("/v2/kapso/numeros/<int:nid>/activar")
def panel_v2_kapso_numeros_activar(nid):
    from flask import jsonify
    _check_token()
    with _db._conexion_directa() as conn, conn.cursor() as cur:
        cur.execute("UPDATE petra_kapso_numeros SET activo = FALSE WHERE activo")
        cur.execute("UPDATE petra_kapso_numeros SET activo = TRUE WHERE id = %s", (nid,))
        if cur.rowcount == 0:
            conn.rollback()
            return jsonify({"ok": False, "msg": "no existe"}), 404
        conn.commit()
    return jsonify({"ok": True})


@petra_panel_bp.post("/v2/kapso/numeros/<int:nid>/eliminar")
def panel_v2_kapso_numeros_eliminar(nid):
    from flask import jsonify
    _check_token()
    with _db._conexion_directa() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM petra_kapso_numeros WHERE id = %s", (nid,))
        conn.commit()
    return jsonify({"ok": True})
