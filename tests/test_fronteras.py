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


# Tablas que ya viven en un schema de servicio (fase 1). El código del
# servicio DUEÑO debe nombrarlas con el schema. `solo_en`: archivos/carpetas
# del dueño (los demás servicios leen por la vista de public); None = todo
# app/ (no quedan vistas). `fuera_de`: el dueño es todo app/ menos eso.
TABLAS_MOVIDAS = {
    "propietarios": {
        "tablas": ("asistente_borradores", "asistente_guia", "asistente_ignorados"),
        "solo_en": None,
    },
    "panel": {
        "tablas": ("petra_flags", "campana_templates", "waba_conectadas",
                   "petra_kapso_numeros", "petra_contenidos", "petra_media_estacion",
                   "template_slots", "petra_disparadores"),
        "solo_en": ("app/petra_panel.py", "app/panel/"),
    },
    # Fase 1 paso 3 (014): propietarios lee y escribe solo su parte de
    # `mensajes`. El resto lee la vista unificada public.mensajes.
    "propietarios_mensajes": {
        "esquema": "propietarios",
        "tablas": ("mensajes",),
        "solo_en": ("app/propietarios/",),
    },
    # El bot QR es todo app/ menos panel y propietarios (que leen por la vista).
    "qr": {
        "tablas": (
            "webhook_queue", "petra_llm_logs",
            "petra_mensajes_vistos", "petra_textos",
            "petra_paso_eventos", "petra_auditoria_eventos",
            "petra_interesados_qr", "petra_tool_calls",
            "petra_outbound_queue", "petra_oportunidades",
            "petra_edificios", "visitante_contactos",
            "petra_botones_estacion",
            "petra_integracion_errores",
            "petra_autorizaciones_admin",
            "petra_mensajes_pendientes_llm",
            "petra_conjunto_media", "petra_agente_link_hits",
            "petra_comisiones", "petra_contratos",
            "petra_agente_conjuntos",
            "petra_conversacion_estado", "petra_mandatos",
            "petra_consentimientos", "petra_pagos_arriendo",
            "petra_remarketing_eventos", "petra_busquedas",
            "petra_mensajes_extra",
            "petra_postulaciones_arriendo", "petra_ofertas",
            "petra_slots_visita",
            "petra_administraciones_arriendo",
            "petra_dashboard_tokens"
        ),
        "fuera_de": ("app/petra_panel.py", "app/panel/", "app/propietarios/"),
    },
}


def test_sql_usa_nombres_calificados():
    import re
    malos = []
    for base, _, archivos in os.walk(os.path.join(RAIZ, "app")):
        for nombre in archivos:
            if not nombre.endswith(".py"):
                continue
            ruta = os.path.join(base, nombre)
            rel = os.path.relpath(ruta, RAIZ)
            texto = open(ruta, encoding="utf-8").read()
            for clave, cfg in TABLAS_MOVIDAS.items():
                esquema = cfg.get("esquema", clave)
                if cfg.get("solo_en") and not rel.startswith(cfg["solo_en"]):
                    continue
                if cfg.get("fuera_de") and rel.startswith(cfg["fuera_de"]):
                    continue
                for t in cfg["tablas"]:
                    patron = rf"\b(FROM|INTO|UPDATE|JOIN)\s+(?!{esquema}\.){t}\b"
                    for m in re.finditer(patron, texto):
                        linea = texto.count("\n", 0, m.start()) + 1
                        malos.append(f"{rel}:{linea} {t}")
    assert not malos, "Usar el nombre con schema:\n" + "\n".join(malos)


# Tablas de servicio (ya movidas o por mover). schema.sql y el código no
# pueden hacerles ALTER TABLE / CREATE INDEX directo: en public son vistas.
# Usar petra_ddl() en schema.sql o db.tabla_real() en Python.
TABLAS_DE_SERVICIO = (
    "asistente_borradores", "asistente_guia", "asistente_ignorados",
    "petra_flags", "campana_templates", "waba_conectadas", "petra_kapso_numeros",
    "petra_contenidos", "petra_media_estacion", "template_slots", "petra_disparadores",
    # bot QR (grupo 3)
    "webhook_queue", "petra_llm_logs", "petra_mensajes_vistos", "petra_textos",
    "petra_paso_eventos", "petra_auditoria_eventos", "petra_interesados_qr",
    "petra_tool_calls", "petra_outbound_queue", "petra_oportunidades",
    "petra_edificios", "visitante_contactos", "petra_botones_estacion",
    "petra_integracion_errores", "petra_autorizaciones_admin",
    "petra_mensajes_pendientes_llm", "petra_conjunto_media", "petra_agente_link_hits",
    "petra_comisiones", "petra_contratos", "petra_agente_conjuntos",
    "petra_conversacion_estado", "petra_mandatos", "petra_consentimientos",
    "petra_pagos_arriendo", "petra_remarketing_eventos", "petra_busquedas",
    "petra_mensajes_extra", "petra_postulaciones_arriendo", "petra_ofertas",
    "petra_slots_visita", "petra_administraciones_arriendo", "petra_dashboard_tokens",
)


def test_sin_ddl_directo_sobre_tablas_de_servicio():
    import re
    malos = []
    nombres = "|".join(TABLAS_DE_SERVICIO)
    patron = re.compile(rf"(ALTER TABLE(?: IF EXISTS)?|\bON)\s+({nombres})\b")
    for base, _, archivos in os.walk(os.path.join(RAIZ, "app")):
        for nombre in archivos:
            if not nombre.endswith((".py", ".sql")) or "migraciones" in base:
                continue
            ruta = os.path.join(base, nombre)
            for i, linea in enumerate(open(ruta, encoding="utf-8"), 1):
                sin_coment = linea.split("--")[0] if nombre.endswith(".sql") else linea
                if "petra_ddl(" in sin_coment:
                    continue
                for m in patron.finditer(sin_coment):
                    if m.group(1).strip() == "ON" and not re.search(
                            r"INDEX|^\s*ON\b", sin_coment):
                        continue  # ON CONFLICT / JOIN ... ON, no es DDL
                    malos.append(f"{os.path.relpath(ruta, RAIZ)}:{i} {linea.strip()[:90]}")
    assert not malos, ("DDL directo sobre tabla de servicio; usar petra_ddl() "
                       "(schema.sql) o db.tabla_real() (Python):\n" + "\n".join(malos))


def test_meta_por_servicio():
    """Migración 015: cada servicio usa su `meta` vía db.tabla_meta()."""
    import re
    malos = []
    patron = re.compile(r"\b(FROM|INTO|UPDATE|JOIN)\s+(public\.)?meta\b")
    for base, _, archivos in os.walk(os.path.join(RAIZ, "app")):
        for nombre in archivos:
            if nombre.endswith(".py"):
                ruta = os.path.join(base, nombre)
                for i, linea in enumerate(open(ruta, encoding="utf-8"), 1):
                    if patron.search(linea):
                        malos.append(f"{os.path.relpath(ruta, RAIZ)}:{i}")
    assert not malos, "Usar db.tabla_meta(conn, servicio):\n" + "\n".join(malos)
