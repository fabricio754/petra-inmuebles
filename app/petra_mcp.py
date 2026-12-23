"""MCP server para Petra — expone tools de agentes vía JSON-RPC HTTP.

Sofía lo agrega en claude.ai → Settings → Custom MCP servers:
  URL: https://petra-staging.onrender.com/mcp (o prod)
  Auth: Authorization: Bearer <PETRA_MCP_KEY>

Transport: Streamable HTTP (POST /mcp con JSON-RPC 2.0).
"""

from __future__ import annotations

import hmac
import json
import re
import logging
import os

import psycopg

from flask import Blueprint, Response, jsonify, request

from app import db as _db

log = logging.getLogger("petra.mcp")

petra_mcp_bp = Blueprint("petra_mcp", __name__)


# ---------------------------------------------------------------------------
# Tools definidos
# ---------------------------------------------------------------------------

_TIPOS_INMUEBLE = {"apartamento", "casa", "oficina", "parqueadero",
                   "deposito", "habitacion", "local"}

_TOOLS = [
    {
        "name": "listar_agentes",
        "description": (
            "Lista agentes Petra, opcionalmente filtrando por estado, "
            "ciudad o búsqueda de texto (nombre o teléfono). Devuelve hasta "
            "100 agentes con sus datos básicos."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "estado": {
                    "type": "string",
                    "description": (
                        "Filtra por estado. Valores: pendiente, recolectando, "
                        "inscrito, bienvenida_enviada, en_capacitacion, "
                        "capacitacion_completa, autorizacion_pendiente, "
                        "autorizacion_rechazada, kit_pendiente, kit_enviado, "
                        "activa, pausada, certificado."
                    ),
                },
                "ciudad": {"type": "string", "description": "Ej: 'Bogotá'."},
                "q": {"type": "string", "description": "Texto libre en nombre o teléfono."},
            },
        },
    },
    {
        "name": "ficha_agente",
        "description": "Devuelve toda la info conocida de un agente por teléfono E.164.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string", "description": "Ej: '573196287568'."},
            },
            "required": ["telefono"],
        },
    },
    {
        "name": "cambiar_estado_agente",
        "description": (
            "Cambia el estado de un agente. Útil para 'pasar a inscrito', "
            "'marcar como activa', etc."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string"},
                "estado": {
                    "type": "string",
                    "description": "Nuevo estado (ver listar_agentes para valores).",
                },
            },
            "required": ["telefono", "estado"],
        },
    },
    {
        "name": "crear_agente",
        "description": (
            "Da de alta una agente con estado inicial 'pendiente'. Si el número "
            "ya existe (p. ej. la persona escribió al bot), le suma el rol de "
            "agente a esa misma ficha en vez de crear otra."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "nombre": {"type": "string"},
                "telefono": {"type": "string", "description": "E.164, ej '573001234567'."},
                "ciudad": {"type": "string"},
            },
            "required": ["nombre", "telefono"],
        },
    },
    {
        "name": "listar_conjuntos",
        "description": ("Lista conjuntos con su código, nombre, ciudad y "
                        "listo_inm (true si Fabricio lo marcó listo para "
                        "Petra Inmobiliaria)."),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "listar_listos_inm",
        "description": ("Conjuntos e inmuebles que Fabricio marcó como listos "
                        "para Petra Inmobiliaria; los agentes solo trabajan estos. "
                        "Cada conjunto trae inmuebles_mandato_petra (cuántos de sus "
                        "inmuebles activos tienen mandato Petra) y mandato_petra "
                        "(true si hay al menos 1). Cada inmueble trae mandato_petra "
                        "(botón «✓ Petra» del panel; en la DB "
                        "inmuebles_visitante.gestionado_por_petra). Solo lectura."),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "crear_conjunto",
        "description": (
            "Crea un CONJUNTO nuevo. No necesita QR instalado: la agente puede "
            "mandar primero el inventario, después el video de zonas comunes "
            "y al final la evidencia del QR (se marcan con actualizar_conjunto "
            "y agregar_media). Si no se pasa codigo, asigna el siguiente libre "
            "desde 1052 (del 1001 al 1051 se manejan a mano). Devuelve el "
            "código creado."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "nombre": {"type": "string"},
                "ciudad": {"type": "string"},
                "barrio": {"type": "string"},
                "direccion": {"type": "string"},
                "ubicacion_maps": {"type": "string", "description": "Link de Google Maps."},
                "notas": {"type": "string"},
                "codigo": {"type": "string", "description": "Opcional. Si no se pasa, se asigna solo (>= 1052)."},
            },
            "required": ["nombre"],
        },
    },
    {
        "name": "asignar_codigo",
        "description": (
            "Asigna un código de conjunto (ej. '1024') a una agente por su "
            "teléfono. Una agente puede tener varios códigos. Si no se pasa "
            "fecha_envio, usa hoy."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string", "description": "Teléfono E.164 de la agente."},
                "codigo": {"type": "string", "description": "Código del conjunto (ej. '1024')."},
                "fecha_envio": {
                    "type": "string",
                    "description": "Fecha real de envío del QR (YYYY-MM-DD). Opcional.",
                },
            },
            "required": ["telefono", "codigo"],
        },
    },
    {
        "name": "ajustar_fecha_envio_codigo",
        "description": (
            "Corrige la fecha de envío de un código ya asignado a una agente. "
            "Útil cuando se asignaron ayer varios códigos pero algunos se "
            "habían mandado en otra fecha. Pasá fecha_envio='' (string vacío) "
            "para dejar el campo SIN FECHA (desconocida)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string"},
                "codigo": {"type": "string"},
                "fecha_envio": {
                    "type": "string",
                    "description": "YYYY-MM-DD o '' para borrar (sin fecha).",
                },
            },
            "required": ["telefono", "codigo", "fecha_envio"],
        },
    },
    {
        "name": "quitar_codigo",
        "description": "Quita un código de conjunto de una agente.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string"},
                "codigo": {"type": "string"},
            },
            "required": ["telefono", "codigo"],
        },
    },
    {
        "name": "agregar_media",
        "description": (
            "Descarga un archivo (foto/video/PDF) desde una URL y lo guarda "
            "asociado a un conjunto (y opcionalmente a un inmueble). Útil "
            "cuando Del Mar/Valentina adjunta una imagen en el chat: pasá la "
            "URL de la imagen y el código del conjunto. Los archivos quedan "
            "en nuestro repo de media con una URL pública. Hasta 200 MB. Los "
            "videos de más de 20 MB se parten en trozos SIN perder calidad "
            "(cada parte queda como media aparte con '(parte i/n)' en la "
            "nota), en segundo plano: la respuesta trae trabajo_id y las URLs "
            "se consultan con estado_media. En vez de url se puede mandar el "
            "archivo directo en contenido_base64 (con mime y nombre_archivo), "
            "hasta 10 MB: por ejemplo un recorte de foto. O, si el archivo ya "
            "está en el repo petra-inm (git push a una rama claude/*), pasar "
            "rama + ruta_repo (hasta 10 MB): el servidor lo copia a la media. "
            "La respuesta trae url_guardada (/inm-media/...). Para un "
            "archivo de la bandeja del panel (R2) pasar bandeja_id (y "
            "r2_clave para confirmar): no se copia, la media apunta al "
            "archivo en R2 y la url_guardada es /inm-r2/<bandeja_id>."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "codigo_conjunto": {"type": "string", "description": "Ej: '1024'."},
                "url": {"type": "string",
                        "description": "URL de donde descargar el archivo. "
                                       "Usar esto O contenido_base64, no los dos."},
                "contenido_base64": {
                    "type": "string",
                    "description": "El archivo en base64 (alternativa a url). "
                                   "Máximo 10 MB ya decodificado.",
                },
                "mime": {"type": "string",
                         "description": "Con contenido_base64: tipo del archivo, "
                                        "ej. 'image/jpeg'. Si falta se deduce de "
                                        "nombre_archivo."},
                "nombre_archivo": {"type": "string",
                                   "description": "Con contenido_base64: nombre "
                                                  "original, ej. 'recorte.jpg'."},
                "rama": {"type": "string",
                         "description": "Alternativa a url: rama de "
                                        "fabricio754/petra-inm donde ya está el "
                                        "archivo. Solo ramas claude/*. Va con ruta_repo."},
                "ruta_repo": {"type": "string",
                              "description": "Con rama: ruta del archivo en esa rama, "
                                             "ej. 'recortes/1024/foto1.jpg'. Sin '..'."},
                "bandeja_id": {"type": "string",
                               "description": "Alternativa a url: id del archivo en la "
                                              "bandeja del panel (bandeja_pendientes). "
                                              "No se copia: queda apuntando a R2."},
                "r2_clave": {"type": "string",
                             "description": "Con bandeja_id: la r2_clave que trae la "
                                            "bandeja; si no coincide, no se guarda."},
                "tipo": {
                    "type": "string",
                    "description": (
                        "Categoría. Específicas (preferir cuando aplique): "
                        "qr_instalado | zonas_comunes | frente_conjunto | inventario | "
                        "libro_arriendos | libro_ventas. "
                        "Genéricas: foto_conjunto | foto_inmueble | foto_agente | "
                        "video_conjunto | video_inmueble | video_agente | "
                        "documento | otro. Default: foto_conjunto."
                    ),
                },
                "codigo_inmueble": {
                    "type": "string",
                    "description": "Si la media es de un inmueble específico, ej. 'P0165'.",
                },
                "nota": {"type": "string", "description": "Descripción corta."},
            },
            "required": ["codigo_conjunto"],
        },
    },
    {
        "name": "metricas_guardar",
        "description": (
            "Productora: guarda las métricas de videos de Soy Petra (marca SP) o "
            "Petra Inmobiliaria (marca INM) en el panel. Hasta 200 filas por "
            "llamada. Una fila por video, red y día: si llega otra vez el mismo "
            "día (misma red + id_publicacion + fecha_medicion) se actualiza, y lo "
            "que no mandes (null) no borra lo que ya estaba. Un video no puede "
            "cambiar de marca. Las filas malas no frenan a las buenas. Devuelve "
            "{creadas, actualizadas, rechazadas: [{indice, id_publicacion, error}]}. "
            "No mandes tokens ni claves."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "filas": {
                    "type": "array", "maxItems": 200,
                    "items": {
                        "type": "object",
                        "properties": {
                            "marca": {"type": "string", "enum": ["SP", "INM"]},
                            "red": {"type": "string", "enum": ["tiktok", "instagram", "facebook", "youtube"]},
                            "id_publicacion": {"type": "string", "description": "id del video en la red."},
                            "url": {"type": "string"},
                            "miniatura": {"type": "string", "description": "URL https de la portada (opcional)."},
                            "titulo": {"type": "string"},
                            "publicado_en": {"type": "string", "description": "ISO, ej. 2026-12-20T15:00:00-05:00."},
                            "duracion_s": {"type": "number"},
                            "publico": {"type": "string", "description": "Texto libre, ej. «Compradores». Puede ir vacío."},
                            "fecha_medicion": {"type": "string", "description": "AAAA-MM-DD (obligatorio)."},
                            "vistas": {"type": "integer"}, "alcance": {"type": "integer"},
                            "me_gusta": {"type": "integer"}, "comentarios": {"type": "integer"},
                            "compartidos": {"type": "integer"}, "guardados": {"type": "integer"},
                            "vista_completa_pct": {"type": "number", "description": "0 a 100."},
                            "comentarios_intencion": {"type": "integer",
                                                      "description": "Comentarios con «info», «quiero», «precio»…"},
                            "contactos": {"type": "integer", "description": "Chats o contactos atribuidos."},
                            "tendencia": {"type": "string", "enum": ["sube", "estable", "baja"]},
                            "nota": {"type": "integer", "description": "0 a 100, la calcula el agente."},
                            "presupuesto_sugerido_dia": {"type": "integer", "description": "COP por día."},
                            "costo_contacto_estimado": {"type": "integer", "description": "COP."},
                            "motivo_nota": {"type": "string", "description": "Por qué esa nota (corto)."},
                            "tiene_pauta": {"type": "boolean"},
                        },
                        "required": ["marca", "red", "id_publicacion", "fecha_medicion"],
                    },
                },
            },
            "required": ["filas"],
        },
    },
    {
        "name": "metricas_leer",
        "description": (
            "Productora: lee las métricas guardadas de UNA marca (SP o INM) entre "
            "dos fechas (por defecto los últimos 30 días), opcionalmente de una "
            "red. Nunca mezcla marcas. Devuelve {marca, desde, hasta, filas}."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "marca": {"type": "string", "enum": ["SP", "INM"]},
                "desde": {"type": "string", "description": "AAAA-MM-DD."},
                "hasta": {"type": "string", "description": "AAAA-MM-DD."},
                "red": {"type": "string", "enum": ["tiktok", "instagram", "facebook", "youtube"]},
            },
            "required": ["marca"],
        },
    },
    {
        "name": "pauta_candidatos",
        "description": (
            "Productora: videos de UNA marca (SP o INM) de los últimos 14 días sin "
            "pauta, con su última medición, ordenados por nota (mejor primero). "
            "Trae contactos_por_mil y, si ya hay una propuesta, solicitud. No "
            "trae los que ya tienen pauta ni los que Fabricio descartó con «No»."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"marca": {"type": "string", "enum": ["SP", "INM"]}},
            "required": ["marca"],
        },
    },
    {
        "name": "pauta_proponer",
        "description": (
            "Productora: propone pautar un video (queda en estado «propuesta»). "
            "NO prende nada ni aprueba: Fabricio aprueba con «Activar» en el "
            "panel. El video tiene que tener métricas guardadas con esa marca. "
            "Un video tiene a lo sumo un pedido abierto."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "marca": {"type": "string", "enum": ["SP", "INM"]},
                "red": {"type": "string", "enum": ["tiktok", "instagram", "facebook", "youtube"]},
                "id_publicacion": {"type": "string"},
                "presupuesto_dia": {"type": "integer", "description": "COP por día."},
                "dias": {"type": "integer"},
                "notas": {"type": "string"},
            },
            "required": ["marca", "red", "id_publicacion", "presupuesto_dia", "dias"],
        },
    },
    {
        "name": "pauta_pendientes",
        "description": (
            "Productora, para el agente de pauta: lo que hay que hacer. Cada "
            "pedido trae accion: «prender» (Fabricio lo aprobó: crear la campaña "
            "y avisar con pauta_actualizar estado=activa e id_campana) o «pausar» "
            "(Fabricio pidió pausa: apagarla y avisar con estado=pausada). Trae "
            "aprobado_por y aprobado_en (la constancia). Si mandas marca, solo "
            "esa."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"marca": {"type": "string", "enum": ["SP", "INM"]}},
        },
    },
    {
        "name": "pauta_actualizar",
        "description": (
            "Productora, para el agente de pauta: avisa lo que hizo con un pedido. "
            "Solo aprobada→activa (manda id_campana), activa→pausada o terminada, "
            "y pausada→activa. Nunca puede aprobar. Las notas se suman al "
            "historial del pedido. Si mandas marca y no coincide, falla."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "estado": {"type": "string", "enum": ["activa", "pausada", "terminada"]},
                "id_campana": {"type": "string"},
                "notas": {"type": "string"},
                "marca": {"type": "string", "enum": ["SP", "INM"]},
            },
            "required": ["id", "estado"],
        },
    },
    {
        "name": "piezas_listar",
        "description": (
            "Productora · cadena: lista las piezas (videos) con su etapa, agente "
            "actual, horas en la etapa, bloqueo, urgencia, devoluciones y, si ya "
            "están en vivo, métricas y pauta. estado: activas (por defecto), "
            "bloqueadas, urgentes, archivadas o todas. Filtra por marca, etapa y "
            "agente. Urgentes y bloqueadas primero."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "marca": {"type": "string", "enum": ["SP", "INM"]},
                "etapa": {"type": "string", "enum": ["investigar", "planear", "grabar", "editar",
                                                     "revision", "publicar", "en_vivo", "archivo"]},
                "agente": {"type": "string"},
                "estado": {"type": "string",
                           "enum": ["activas", "bloqueadas", "urgentes", "archivadas", "todas"]},
            },
        },
    },
    {
        "name": "pieza_crear",
        "description": (
            "Productora · cadena: crea una pieza nueva en «investigar». origen: "
            "semanal (la planeación de la semana) o boton_nuevo_video. Una pieza "
            "INM no puede nombrar a Soy Petra, Del Mar ni su número (muralla). "
            "codigo_inmueble como P0165."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "marca": {"type": "string", "enum": ["SP", "INM"]},
                "tipo": {"type": "string", "enum": ["trabajo_desde_casa", "inmueble", "conjunto",
                                                    "como_vender", "inversion"]},
                "publico": {"type": "string", "enum": ["agentes_petra", "administradores",
                                                       "propietarios", "compradores", "inquilinos",
                                                       "inversionistas"]},
                "titulo": {"type": "string"},
                "codigo_inmueble": {"type": "string"},
                "nota": {"type": "string"},
                "origen": {"type": "string", "enum": ["semanal", "boton_nuevo_video"]},
                "agente": {"type": "string", "description": "Quién la crea (para la historia)."},
            },
            "required": ["marca", "tipo", "publico", "titulo", "origen"],
        },
    },
    {
        "name": "pieza_avanzar",
        "description": (
            "Productora · cadena: mueve la pieza hacia adelante y lo anota en su "
            "historia. Orden: investigar → planear → grabar → editar → publicar → "
            "en_vivo → archivo. Al salir de editar, si el editor está en prueba (o "
            "le toca la revisión al azar), la pieza va a «revision» y no a "
            "publicar: la respuesta trae a_revision=true. No se puede mover una "
            "pieza en revisión (la decide Fabricio en el panel) ni una bloqueada. "
            "Al pasar a en_vivo manda red e id_publicacion para enlazar métricas."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "pieza_id": {"type": "integer"},
                "etapa_nueva": {"type": "string", "enum": ["planear", "grabar", "editar", "publicar",
                                                           "en_vivo", "archivo"]},
                "agente": {"type": "string"},
                "nota": {"type": "string"},
                "enlace": {"type": "string", "description": "https:// del guion, video, etc."},
                "red": {"type": "string", "enum": ["tiktok", "instagram", "facebook", "youtube"]},
                "id_publicacion": {"type": "string"},
            },
            "required": ["pieza_id", "etapa_nueva", "agente", "nota"],
        },
    },
    {
        "name": "pieza_bloquear",
        "description": "Productora · cadena: marca la pieza como bloqueada con su motivo (sale en rojo en el panel).",
        "inputSchema": {
            "type": "object",
            "properties": {"pieza_id": {"type": "integer"}, "motivo": {"type": "string"},
                           "agente": {"type": "string"}},
            "required": ["pieza_id", "motivo"],
        },
    },
    {
        "name": "pieza_desbloquear",
        "description": "Productora · cadena: quita el bloqueo de una pieza.",
        "inputSchema": {
            "type": "object",
            "properties": {"pieza_id": {"type": "integer"}, "agente": {"type": "string"}},
            "required": ["pieza_id"],
        },
    },
    {
        "name": "pieza_historia",
        "description": (
            "Productora · cadena: la pieza con toda su historia (eventos), sus "
            "enlaces y sus revisiones (aprobado o devuelto, con nota y segundo)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"pieza_id": {"type": "integer"}},
            "required": ["pieza_id"],
        },
    },
    {
        "name": "revisiones_leer",
        "description": (
            "Productora · cadena: las decisiones de Fabricio (aprobado o devuelto, "
            "nota, segundo del video, si fue regla para siempre). Por pieza_id o "
            "por agente revisado. Solo lectura: aprobar y devolver se hace en el panel."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"pieza_id": {"type": "integer"}, "agente": {"type": "string"},
                           "marca": {"type": "string", "enum": ["SP", "INM"]}},
        },
    },
    {
        "name": "reglas_estilo_leer",
        "description": (
            "Productora · cadena: las reglas de estilo activas de la marca (más las "
            "de ambas marcas). Léelas antes de editar."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"marca": {"type": "string", "enum": ["SP", "INM"]}},
            "required": ["marca"],
        },
    },
    {
        "name": "agentes_confianza_leer",
        "description": (
            "Productora · cadena: estado de confianza de cada agente por marca: "
            "en_prueba (todo va a revisión) o suelto (1 de cada «muestreo» va a "
            "revisión), racha, meta, última devolución. Solo lectura: soltar y "
            "volver a prueba lo hace Fabricio en el panel."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"marca": {"type": "string", "enum": ["SP", "INM"]}},
        },
    },
    {
        "name": "bandeja_pendientes",
        "description": (
            "Videos/fotos que las agentes mandaron por el panel y nadie ha "
            "revisado (estado 'recibido'), del más viejo al más nuevo. Cada "
            "uno trae id, tipo (zonas_comunes | inventario), agente, conjunto, "
            "inmueble_codigo, nombre, mime, tamano, r2_clave y feedback: "
            "[{indice, texto, tipo, visible, creado_en}] (indice es el que usa "
            "bandeja_feedback_cambiar)."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "bandeja_archivo",
        "description": (
            "Link firmado (dura 1 h) para descargar un archivo de la bandeja. "
            "Si todavía no terminó de subir responde error 409: reintentar "
            "más tarde."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string",
                                  "description": "id de la bandeja, ej. '20261220214346-68894c'."}},
            "required": ["id"],
        },
    },
    {
        "name": "bandeja_feedback",
        "description": (
            "Agrega un comentario a un archivo de la bandeja. Por defecto "
            "visible=false: la agente no lo ve hasta que se apruebe con "
            "bandeja_feedback_cambiar(visible=true). Devuelve el indice del "
            "comentario."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "texto": {"type": "string"},
                "tipo": {"type": "string", "description": "Tipo de comentario (lo define el panel)."},
                "visible": {"type": "boolean", "description": "Default false."},
            },
            "required": ["id", "texto"],
        },
    },
    {
        "name": "guia_agentes",
        "description": (
            "Guía oficial «Qué grabar» que ven las agentes en su link (la edita "
            "Fabricio en el panel). Es la lista con la que se revisa cada "
            "material. Devuelve materiales: [{tipo (zonas_comunes | "
            "inventario), tipo_lbl, texto, items (lista de lo que hay que "
            "grabar), de_fabrica (true si nunca se editó), cambiado (fecha "
            "del último cambio o null)}]. Solo lectura."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "bandeja_feedback_leer",
        "description": (
            "Lee un archivo de la bandeja (también los ya revisados) con su "
            "feedback: [{indice, texto, tipo, visible, creado_en}]. Trae además "
            "id, estado, tipo, agente, conjunto, inmueble_codigo, nombre, mime "
            "y r2_clave."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string",
                                  "description": "id de la bandeja, ej. '20261220214346-68894c'."}},
            "required": ["id"],
        },
    },
    {
        "name": "bandeja_feedback_cambiar",
        "description": (
            "Aprueba, oculta o corrige un comentario ya hecho: visible=true "
            "lo muestra a la agente, visible=false lo oculta, texto lo cambia."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "indice": {"type": "integer"},
                "visible": {"type": "boolean"},
                "texto": {"type": "string"},
            },
            "required": ["id", "indice"],
        },
    },
    {
        "name": "bandeja_estado",
        "description": "Marca un archivo de la bandeja como 'revisado' (o lo devuelve a 'recibido').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "estado": {"type": "string", "enum": ["revisado", "recibido"]},
            },
            "required": ["id", "estado"],
        },
    },
    {
        "name": "estado_media",
        "description": (
            "Estado de un agregar_media que quedó en segundo plano (video "
            "grande). Devuelve procesando | ok (con las URLs de cada parte) | "
            "error (con el motivo)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"trabajo_id": {"type": "integer"}},
            "required": ["trabajo_id"],
        },
    },
    {
        "name": "listar_media_conjunto",
        "description": "Lista todas las fotos/videos/documentos de un conjunto. Cada item trae su `id` que podés usar para cambiar el tipo con actualizar_media_tipo.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "codigo_conjunto": {"type": "string"},
                "tipo": {
                    "type": "string",
                    "description": "Filtra por tipo (opcional).",
                },
            },
            "required": ["codigo_conjunto"],
        },
    },
    {
        "name": "actualizar_media_tipo",
        "description": (
            "Cambia el `tipo`, la `nota` o el inmueble de una media ya subida. "
            "Útil cuando una foto se categorizó mal (ej. estaba como "
            "foto_conjunto y en realidad es foto del QR instalado) o quedó en "
            "el inmueble equivocado. codigo_inmueble debe ser del mismo "
            "conjunto (\"\" la desliga del inmueble). Para pasarla a otro "
            "conjunto usar mover_media."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "media_id": {
                    "type": "integer",
                    "description": "ID de la media (lo devuelve listar_media_conjunto en el campo `id`).",
                },
                "tipo": {
                    "type": "string",
                    "description": (
                        "Nuevo tipo. Específicas: qr_instalado | zonas_comunes | "
                        "frente_conjunto | inventario | libro_arriendos | libro_ventas. "
                        "Genéricas: foto_conjunto | foto_inmueble | foto_agente | "
                        "video_conjunto | video_inmueble | video_agente | documento | otro."
                    ),
                },
                "nota": {
                    "type": "string",
                    "description": "Opcional: reemplaza la nota existente.",
                },
                "codigo_inmueble": {
                    "type": "string",
                    "description": "Opcional: inmueble del mismo conjunto, ej. 'P0165'. \"\" = ninguno.",
                },
            },
            "required": ["media_id"],
        },
    },
    {
        "name": "actualizar_agente",
        "description": (
            "Actualiza datos de la AGENTE (persona). Campos soportados: "
            "nombre, cedula, ciudad, direccion_agente, notas. "
            "Los datos del conjunto (dirección, ubicación, fechas, flags "
            "de envío) se editan con actualizar_conjunto."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string"},
                "campos": {
                    "type": "object",
                    "description": "Diccionario con los campos a actualizar.",
                    "properties": {
                        "nombre": {"type": "string"},
                        "cedula": {"type": "string"},
                        "ciudad": {"type": "string"},
                        "direccion_agente": {"type": "string"},
                        "notas": {"type": "string"},
                    },
                },
            },
            "required": ["telefono", "campos"],
        },
    },
    {
        "name": "actualizar_conjunto",
        "description": (
            "Actualiza datos del CONJUNTO (lugar). Campos: nombre, ciudad, "
            "barrio, direccion, ubicacion_maps, fecha_activacion (YYYY-MM-DD), "
            "notas. Flags de lo que la agente ya envió (true/false): "
            "envio_fotos_inventario (inventario / libro de anuncios), "
            "envio_qr_instalado (foto o video del QR ya instalado), "
            "envio_zonas_comunes (foto o video de zonas comunes), "
            "envio_frente_conjunto (foto o video del frente del conjunto). "
            "Chips del panel Control de códigos QR (true marca con la fecha "
            "de hoy, false lo borra): inventario_recibido, material_recibido, "
            "qr_instalado (Conectado). "
            "listo_inm (true/false): marca «Listo para INM», lo mismo que el "
            "toggle del panel y lo que lee listar_listos_inm; true solo si el "
            "conjunto tiene barrio, ciudad y direccion. "
            "Viejos, no usar en registros nuevos: envio_videos_conjunto, "
            "envio_inventario_inmueble."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "codigo": {"type": "string", "description": "Código del conjunto."},
                "campos": {
                    "type": "object",
                    "properties": {
                        "nombre": {"type": "string"},
                        "ciudad": {"type": "string"},
                        "barrio": {"type": "string"},
                        "direccion": {"type": "string"},
                        "ubicacion_maps": {"type": "string"},
                        "fecha_activacion": {"type": "string"},
                        "envio_fotos_inventario": {"type": "boolean"},
                        "envio_qr_instalado": {"type": "boolean"},
                        "envio_zonas_comunes": {"type": "boolean"},
                        "envio_frente_conjunto": {"type": "boolean"},
                        "envio_videos_conjunto": {"type": "boolean"},
                        "envio_inventario_inmueble": {"type": "boolean"},
                        "inventario_recibido": {"type": "boolean"},
                        "material_recibido": {"type": "boolean"},
                        "qr_instalado": {"type": "boolean"},
                        "listo_inm": {"type": "boolean"},
                        "notas": {"type": "string"},
                    },
                },
            },
            "required": ["codigo", "campos"],
        },
    },
    {
        "name": "ficha_conjunto",
        "description": (
            "Devuelve toda la info de un conjunto por código (nombre, "
            "ciudad, barrio, dirección, maps, fecha activación, flags de "
            "envío, notas) + la lista de agentes que tienen asignado ese "
            "código + sus inmuebles activos (con propietario_telefono, "
            "propietario_username y mandato_petra). "
            "mandato_petra (solo lectura): true si Petra gestiona la venta o el "
            "arriendo (botón «✓ Petra» del panel; en la DB es "
            "inmuebles_visitante.gestionado_por_petra). Con mandato, "
            "propietario_telefono es el del operador de Petra."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"codigo": {"type": "string"}},
            "required": ["codigo"],
        },
    },
    {
        "name": "cambiar_telefono_agente",
        "description": (
            "Migra el teléfono de una agente existente (ej. de un placeholder "
            "'570000000001' al real '573001234567'). Conserva estado, códigos "
            "asignados y toda la ficha. Si el número nuevo ya es de otra ficha "
            "(la misma persona como interesada, propietaria...), las fusiona en "
            "una sola con todos sus roles; si los datos chocan, no cambia nada."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "telefono_actual": {"type": "string"},
                "telefono_nuevo": {"type": "string"},
            },
            "required": ["telefono_actual", "telefono_nuevo"],
        },
    },
    {
        "name": "eliminar_agente",
        "description": (
            "Borra la ficha de una agente permanentemente. Requiere confirm=true. "
            "Elimina el contacto, su rol agente, códigos asignados y datos. "
            "Usar sólo para limpiar duplicados o fichas de prueba."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string"},
                "confirm": {
                    "type": "boolean",
                    "description": "Debe ser true para ejecutar el borrado.",
                },
            },
            "required": ["telefono", "confirm"],
        },
    },
    {
        "name": "crear_inmueble",
        "description": (
            "Crea un INMUEBLE dentro de un conjunto (queda publicado y activo). "
            "Obligatorios: codigo (del conjunto) y operacion (arriendo|venta). "
            "El propietario_telefono NO dispara mensajes por sí solo: el "
            "pipeline automático de propietarios está pausado y la bienvenida "
            "se envía a mano desde el panel. Si ya existe un inmueble activo igual (mismo conjunto, "
            "nro, operación y tipo) no lo duplica: devuelve error ya_existe "
            "con su id (forzar=true para crearlo igual). Opcional: descripcion "
            "(texto libre, máx. 1.000 caracteres)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "codigo": {"type": "string", "description": "Código del conjunto."},
                "operacion": {"type": "string", "enum": ["arriendo", "venta"]},
                "tipo": {"type": "string", "enum": sorted(_TIPOS_INMUEBLE),
                         "description": "Default apartamento."},
                "nro": {"type": "string", "description": "Número/torre del inmueble."},
                "habitaciones": {"type": "integer"},
                "banos": {"type": "integer"},
                "m2": {"type": "integer"},
                "precio": {"type": "integer", "description": "En pesos (canon o precio de venta)."},
                "admin_valor": {"type": "integer", "description": "Valor de administración."},
                "admin_incluida": {"type": "boolean"},
                "propietario_telefono": {"type": "string",
                                         "description": "Celular del propietario (la DB lo normaliza a 57...)."},
                "propietario_username": {"type": "string",
                                         "description": "Usuario de WhatsApp del propietario "
                                                        "cuando el aviso no trae número "
                                                        "(se guarda sin la @)."},
                "descripcion": {"type": "string", "maxLength": 1000,
                                "description": "Descripción libre del inmueble "
                                               "(máx. 1.000 caracteres)."},
                "anunciante": {"type": "string", "enum": ["propietario", "inmobiliaria"],
                               "description": "Quién lo anuncia. Default propietario."},
                "forzar": {"type": "boolean", "description": "Crear aunque exista uno igual."},
            },
            "required": ["codigo", "operacion"],
        },
    },
    {
        "name": "listar_inmuebles",
        "description": (
            "Lista los inmuebles de un conjunto (activos por defecto) con sus datos "
            "(incluye descripcion y mandato_petra) y listo_inm (true si está marcado "
            "listo para Petra Inmobiliaria). mandato_petra (solo lectura) = botón "
            "«✓ Petra» del panel (DB: gestionado_por_petra)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "codigo": {"type": "string", "description": "Código del conjunto."},
                "incluir_inactivos": {"type": "boolean"},
            },
            "required": ["codigo"],
        },
    },
    {
        "name": "ficha_inmueble",
        "description": (
            "Ficha completa de un inmueble: datos (incluye descripcion y "
            "mandato_petra), conjunto y su media "
            "(fotos/videos). codigo_inmueble es 'P' + id, ej. 'P0165' (o el id). "
            "mandato_petra (solo lectura): true si Petra gestiona la venta o el "
            "arriendo (botón «✓ Petra» del panel; DB: gestionado_por_petra). "
            "Contrato que Del Mar sube en el panel: contrato_url (link firmado "
            "para bajarlo, vence en 1 h; null si no hay contrato), "
            "contrato_subido_en (fecha o null) y contrato_mime. Los datos del "
            "contrato (número, precio, administración, m², anunciante) se leen "
            "del archivo. Si el panel no responde, viene contrato_error."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"codigo_inmueble": {"type": "string"}},
            "required": ["codigo_inmueble"],
        },
    },
    {
        "name": "actualizar_inmueble",
        "description": (
            "Edita un inmueble. Campos: tipo, nro, operacion, habitaciones, "
            "banos, m2, precio, admin_valor, admin_incluida, "
            "propietario_telefono (uno solo), propietario_username (usuario de "
            "WhatsApp, sin @; \"\" lo borra), descripcion (texto libre, máx. "
            "1.000 caracteres; \"\" la borra), activo (false = despublicado), "
            "anunciante ('propietario' | 'inmobiliaria'). "
            "Para cambiarlo de conjunto usar mover_inmueble."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "codigo_inmueble": {"type": "string"},
                "campos": {
                    "type": "object",
                    "properties": {
                        "tipo": {"type": "string", "enum": sorted(_TIPOS_INMUEBLE)},
                        "nro": {"type": "string"},
                        "operacion": {"type": "string", "enum": ["arriendo", "venta"]},
                        "anunciante": {"type": "string", "enum": ["propietario", "inmobiliaria"]},
                        "habitaciones": {"type": "integer"},
                        "banos": {"type": "integer"},
                        "m2": {"type": "integer"},
                        "precio": {"type": "integer"},
                        "admin_valor": {"type": "integer"},
                        "admin_incluida": {"type": "boolean"},
                        "propietario_telefono": {"type": "string"},
                        "propietario_username": {"type": "string"},
                        "descripcion": {"type": "string", "maxLength": 1000},
                        "activo": {"type": "boolean"},
                    },
                },
            },
            "required": ["codigo_inmueble", "campos"],
        },
    },
    {
        "name": "desactivar_inmueble",
        "description": (
            "Despublica un inmueble (activo=false). No lo borra: se puede "
            "reactivar con actualizar_inmueble activo=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"codigo_inmueble": {"type": "string"}},
            "required": ["codigo_inmueble"],
        },
    },
    {
        "name": "registrar_incentivo",
        "description": (
            "Registra un incentivo ganado por una Agente Petra (queda pendiente "
            "de pago). Tipos y valor por defecto: libro_anuncios $20.000 (uno "
            "por conjunto y mes; pide codigo_conjunto), video_zonas_comunes "
            "$50.000 (pide codigo_conjunto), instalacion_qr $50.000 (pide "
            "codigo_conjunto), visita_inmueble $50.000 (pide codigo_inmueble), "
            "referir_agente $20.000 (pide telefono_referida: la mamá que "
            "refirió). Si ya hay uno igual devuelve ya_existe; para video, QR y "
            "visita se puede repetir con forzar=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string", "description": "Teléfono de la agente que gana el incentivo."},
                "tipo": {"type": "string", "enum": ["libro_anuncios", "video_zonas_comunes",
                         "instalacion_qr", "visita_inmueble", "referir_agente"]},
                "codigo_conjunto": {"type": "string"},
                "codigo_inmueble": {"type": "string", "description": "Ej. 'P0165'."},
                "telefono_referida": {"type": "string", "description": "Solo referir_agente."},
                "fecha": {"type": "string", "description": "YYYY-MM-DD. Default: hoy. En libro_anuncios define el mes."},
                "valor": {"type": "integer", "description": "En pesos. Default: el de la tabla."},
                "nota": {"type": "string"},
                "forzar": {"type": "boolean"},
            },
            "required": ["telefono", "tipo"],
        },
    },
    {
        "name": "marcar_incentivo_pagado",
        "description": (
            "Marca uno o varios incentivos como pagados. fecha_pago YYYY-MM-DD "
            "(default hoy). Con fecha_pago vacía (\"\") los vuelve a dejar "
            "pendientes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "incentivo_id": {"type": "integer"},
                "incentivo_ids": {"type": "array", "items": {"type": "integer"}},
                "fecha_pago": {"type": "string"},
            },
        },
    },
    {
        "name": "listar_incentivos",
        "description": (
            "Lista incentivos con filtros y devuelve totales por agente "
            "(total, pagado y pendiente = lo que se le debe)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string"},
                "pagado": {"type": "boolean", "description": "true: solo pagados; false: solo pendientes."},
                "desde": {"type": "string", "description": "Fecha del incentivo >= (YYYY-MM-DD)."},
                "hasta": {"type": "string", "description": "Fecha del incentivo <= (YYYY-MM-DD)."},
                "codigo_conjunto": {"type": "string"},
                "tipo": {"type": "string"},
                "incluir_anulados": {"type": "boolean",
                                     "description": "Mostrar también los anulados (no suman en los totales)."},
            },
        },
    },
    {
        "name": "actualizar_incentivo",
        "description": "Edita el valor y/o la nota de un incentivo.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "incentivo_id": {"type": "integer"},
                "valor": {"type": "integer", "description": "En pesos."},
                "nota": {"type": "string", "description": "Reemplaza la nota (\"\" la borra)."},
            },
            "required": ["incentivo_id"],
        },
    },
    {
        "name": "anular_incentivo",
        "description": (
            "Anula un incentivo registrado por error: queda en el historial "
            "pero sale de los totales y deja registrar otro igual. "
            "deshacer=true lo vuelve a dejar vigente."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "incentivo_id": {"type": "integer"},
                "motivo": {"type": "string"},
                "deshacer": {"type": "boolean"},
            },
            "required": ["incentivo_id"],
        },
    },
    {
        "name": "borrar_media",
        "description": (
            "Borra DEFINITIVAMENTE una media: el registro y el archivo en el "
            "repo de media (si ningún otro registro usa el mismo archivo). "
            "Pide confirm=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "media_id": {"type": "integer"},
                "confirm": {"type": "boolean"},
            },
            "required": ["media_id", "confirm"],
        },
    },
    {
        "name": "mover_media",
        "description": (
            "Pasa una media a otro conjunto y/o inmueble. codigo_inmueble "
            "(opcional) debe ser del conjunto nuevo; si no se pasa y el "
            "inmueble actual no es de ese conjunto, queda sin inmueble. El "
            "archivo no se mueve (la URL sigue igual)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "media_id": {"type": "integer"},
                "codigo_conjunto_nuevo": {"type": "string"},
                "codigo_inmueble": {"type": "string", "description": "Ej. 'P0165'. \"\" = ninguno."},
            },
            "required": ["media_id", "codigo_conjunto_nuevo"],
        },
    },
    {
        "name": "borrar_inmueble",
        "description": (
            "Borra DEFINITIVAMENTE un inmueble (para despublicar usar "
            "desactivar_inmueble). Su media queda en el conjunto, sin "
            "inmueble; sus incentivos quedan sin inmueble. Si tiene "
            "interesados registrados (se borrarían con él) pide forzar=true. "
            "Pide confirm=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "codigo_inmueble": {"type": "string"},
                "confirm": {"type": "boolean"},
                "forzar": {"type": "boolean"},
            },
            "required": ["codigo_inmueble", "confirm"],
        },
    },
    {
        "name": "eliminar_conjunto",
        "description": (
            "Borra DEFINITIVAMENTE un código de conjunto vacío o de prueba. "
            "Solo si no tiene nada: ni inmuebles, ni interesados, ni media, "
            "ni agentes, ni incentivos, ni bienvenidas; si tiene algo, "
            "responde no_esta_vacio con el conteo y no borra. Pide confirm=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "codigo": {"type": "string", "description": "Código del conjunto."},
                "confirm": {"type": "boolean"},
            },
            "required": ["codigo", "confirm"],
        },
    },
    {
        "name": "mover_inmueble",
        "description": (
            "Pasa un inmueble a otro conjunto conservando todos sus datos. Su "
            "media y sus incentivos se van con él."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "codigo_inmueble": {"type": "string"},
                "codigo_conjunto_nuevo": {"type": "string"},
            },
            "required": ["codigo_inmueble", "codigo_conjunto_nuevo"],
        },
    },
]

# Campos de la AGENTE (persona). Los flags de envío de fotos/videos y
# ubicación/dirección/fecha_activacion ahora viven en el CONJUNTO
# (conjuntos_visitante), no en la agente.
_CAMPOS_METADATA = {
    "cedula",
    "ciudad",
    "direccion_agente",
    "notas",
}

# Campos del CONJUNTO (lugar) que puede editar Del Mar.
_CAMPOS_CONJUNTO = {
    "nombre", "ciudad", "barrio", "direccion", "ubicacion_maps",
    "fecha_activacion", "envio_fotos_inventario",
    "envio_videos_conjunto", "envio_inventario_inmueble",
    "envio_qr_instalado", "envio_zonas_comunes", "envio_frente_conjunto",
    "notas", "inventario_recibido", "material_recibido", "qr_instalado",
    "listo_inm",
}

# Chips del panel (Control de códigos QR): booleano en el MCP, fecha en la DB.
# Igual que el panel (/interno/v1/conjuntos/<id>/qr-paso): marcar conserva la
# fecha si ya estaba marcado; desmarcar la borra.
_CHIPS_CONJUNTO = {
    "inventario_recibido": "inventario_recibido_at = CASE WHEN %s "
                           "THEN COALESCE(inventario_recibido_at, NOW()) END",
    "material_recibido": "material_recibido_at = CASE WHEN %s "
                         "THEN COALESCE(material_recibido_at, NOW()) END",
    "qr_instalado": "qr_instalado = %s, qr_instalado_en = CASE WHEN %s "
                    "THEN COALESCE(CASE WHEN qr_instalado THEN qr_instalado_en END, NOW()) END",
    # «Listo para INM»: misma columna que /interno/v1/conjuntos/<id>/listo-inm
    # (marcar = COALESCE(listo_inm_at, NOW()), limpiar = NULL).
    "listo_inm": "listo_inm_at = CASE WHEN %s THEN COALESCE(listo_inm_at, NOW()) END",
}

# Para marcar listo_inm=true el conjunto tiene que tener estos datos.
_REQUISITOS_LISTO_INM = ("barrio", "ciudad", "direccion")

_ESTADOS_VALIDOS = {
    "pendiente", "recolectando", "inscrito", "bienvenida_enviada",
    "esperando_capacitacion_dia1", "en_capacitacion",
    "capacitacion_completa", "autorizacion_pendiente",
    "autorizacion_rechazada", "kit_pendiente", "kit_enviado",
    "activa", "pausada", "certificado",
}


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def _check_api_key():
    expected = (os.environ.get("PETRA_MCP_KEY") or "").strip()
    if not expected:
        log.warning("[mcp] rechazado %s: PETRA_MCP_KEY no está configurada "
                    "en este servicio", request.method)
        return False  # sin key → bloqueado (no se expone sin password)
    auth = (request.headers.get("Authorization") or "").strip()
    if auth[:7].lower() == "bearer ":
        got, via = auth[7:].strip(), "header"
    else:
        got, via = (request.args.get("key") or "").strip(), "url"
    if not hmac.compare_digest(got.encode(), expected.encode()):
        log.warning("[mcp] rechazado %s: llave %s (vía %s, largo %d)",
                    request.method, "vacía" if not got else "incorrecta",
                    via, len(got))
        return False
    return True


# ---------------------------------------------------------------------------
# Tool implementations
# ---------------------------------------------------------------------------

def _t_listar_agentes(args):
    estado = (args.get("estado") or "").strip()
    ciudad = (args.get("ciudad") or "").strip()
    q = (args.get("q") or "").strip()
    where = ["r.rol = 'agente_petra'"]
    params = []
    if estado:
        where.append("r.metadata->>'estado_agente' = %s")
        params.append(estado)
    if ciudad:
        where.append("LOWER(COALESCE(r.metadata->>'ciudad','')) = LOWER(%s)")
        params.append(ciudad)
    if q:
        where.append("(c.nombre ILIKE %s OR c.telefono ILIKE %s)")
        params.extend([f"%{q}%", f"%{q}%"])
    sql = (
        "SELECT c.id, c.telefono, c.nombre, "
        "       COALESCE(r.metadata->>'estado_agente','pendiente') AS estado, "
        "       COALESCE(r.metadata->>'ciudad','') AS ciudad, "
        "       r.updated_at "
        "  FROM petra_contacto_roles r "
        "  JOIN petra_contactos c ON c.id = r.contacto_id "
        " WHERE " + " AND ".join(where) +
        " ORDER BY r.updated_at DESC LIMIT 100"
    )
    out = []
    with _db._conexion_directa(timeout=10) as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
        ids = [r[0] for r in rows]
        codigos_por_contacto = _codigos_por_contacto(conn, ids) if ids else {}
        for row in rows:
            cid = row[0]
            out.append({
                "telefono": row[1], "nombre": row[2],
                "estado": row[3], "ciudad": row[4],
                "codigos": codigos_por_contacto.get(cid, []),
                "ultima_actualizacion": row[5].isoformat() if row[5] else None,
            })
    return {"count": len(out), "agentes": out}


def _codigos_por_contacto(conn, contacto_ids):
    """Devuelve {contacto_id: [{codigo, nombre, ciudad}]}."""
    if not contacto_ids:
        return {}
    rows = conn.execute(
        "SELECT ac.contacto_id, cv.codigo, cv.nombre, cv.ciudad "
        "  FROM qr.petra_agente_conjuntos ac "
        "  JOIN conjuntos_visitante cv ON cv.id = ac.conjunto_id "
        " WHERE ac.contacto_id = ANY(%s) "
        " ORDER BY cv.codigo ASC", (contacto_ids,)
    ).fetchall()
    out = {}
    for cid, cod, nom, ciu in rows:
        out.setdefault(cid, []).append({
            "codigo": cod, "nombre": nom, "ciudad": ciu or "",
        })
    return out


def _t_ficha_agente(args):
    tel = (args.get("telefono") or "").strip()
    if not tel:
        return {"error": "falta telefono"}
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT c.id, c.telefono, c.nombre, r.metadata, r.updated_at "
            "  FROM petra_contacto_roles r "
            "  JOIN petra_contactos c ON c.id = r.contacto_id "
            " WHERE r.rol='agente_petra' AND c.telefono = %s", (tel,)
        ).fetchone()
        if not row:
            return {"error": "no_encontrada", "telefono": tel}
        # Trae códigos + todos los campos del conjunto + fecha_envio (de la
        # asignación) para que la ficha muestre todo lo del conjunto.
        conjuntos = conn.execute(
            "SELECT cv.codigo, cv.nombre, cv.ciudad, cv.barrio, "
            "       cv.direccion, cv.ubicacion_maps, cv.fecha_activacion, "
            "       cv.envio_fotos_inventario, cv.envio_videos_conjunto, "
            "       cv.envio_inventario_inmueble, cv.notas, ac.asignado_at, "
            "       cv.envio_qr_instalado, cv.envio_zonas_comunes, "
            "       cv.envio_frente_conjunto "
            "  FROM qr.petra_agente_conjuntos ac "
            "  JOIN conjuntos_visitante cv ON cv.id = ac.conjunto_id "
            " WHERE ac.contacto_id = %s ORDER BY cv.codigo", (row[0],)
        ).fetchall()
    meta = row[3] or {}
    return {
        "telefono": row[1],
        "nombre": row[2],
        "estado": meta.get("estado_agente", "pendiente"),
        "cedula": meta.get("cedula", ""),
        "ciudad": meta.get("ciudad", ""),
        "direccion_agente": meta.get("direccion_agente", ""),
        "notas": meta.get("notas", ""),
        "conjuntos": [
            {
                "codigo": c[0], "nombre": c[1], "ciudad": c[2] or "",
                "barrio": c[3] or "", "direccion": c[4] or "",
                "ubicacion_maps": c[5] or "",
                "fecha_activacion": c[6].isoformat() if c[6] else "",
                "envio_fotos_inventario": bool(c[7]),
                "envio_videos_conjunto": bool(c[8]),
                "envio_inventario_inmueble": bool(c[9]),
                "notas": c[10] or "",
                "fecha_envio_qr": c[11].isoformat() if c[11] else "",
                "envio_qr_instalado": bool(c[12]),
                "envio_zonas_comunes": bool(c[13]),
                "envio_frente_conjunto": bool(c[14]),
            }
            for c in conjuntos
        ],
        "ultima_actualizacion": row[4].isoformat() if row[4] else None,
    }


def _t_cambiar_estado_agente(args):
    tel = (args.get("telefono") or "").strip()
    estado = (args.get("estado") or "").strip()
    if not tel or not estado:
        return {"error": "falta telefono o estado"}
    if estado not in _ESTADOS_VALIDOS:
        return {"error": "estado_invalido", "validos": sorted(_ESTADOS_VALIDOS)}
    with _db._conexion_directa(timeout=10) as conn:
        cur = conn.execute(
            "UPDATE petra_contacto_roles r "
            "   SET metadata = jsonb_set(COALESCE(r.metadata,'{}'::jsonb), "
            "                            '{estado_agente}', to_jsonb(%s::text)), "
            "       updated_at = NOW() "
            "  FROM petra_contactos c "
            " WHERE r.contacto_id = c.id "
            "   AND r.rol = 'agente_petra' "
            "   AND c.telefono = %s "
            "RETURNING c.telefono",
            (estado, tel),
        )
        found = cur.fetchone()
        conn.commit()
    if not found:
        return {"error": "no_encontrada", "telefono": tel}
    return {"ok": True, "telefono": tel, "estado": estado}


def _tel_co(raw):
    """Teléfono en formato 57XXXXXXXXXX (como los guarda el bot)."""
    d = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(d) == 10 and d.startswith("3"):
        d = "57" + d
    return d


def _referencias_contacto(conn):
    """(tabla, columna) de todas las FK hacia petra_contactos."""
    return conn.execute(
        "SELECT k.conrelid::regclass::text, a.attname "
        "  FROM pg_constraint k "
        "  JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey) "
        " WHERE k.contype = 'f' AND k.confrelid = ("
        "   SELECT c.oid FROM pg_class c WHERE c.relname = 'petra_contactos' "
        "      AND c.relkind = 'r' LIMIT 1)"
    ).fetchall()


def _fusionar_contacto(conn, destino_id, origen_id):
    """Pasa todo lo del contacto `origen_id` a `destino_id` y borra el origen.
    Si algún dato choca (ej. los dos tienen el mismo rol), lanza ValueError
    con la tabla en conflicto; el que llama debe hacer rollback."""
    for tabla, col in _referencias_contacto(conn):
        conn.execute("SAVEPOINT fusion")
        try:
            conn.execute(f'UPDATE {tabla} SET "{col}" = %s WHERE "{col}" = %s',
                         (destino_id, origen_id))
        except psycopg.errors.UniqueViolation:
            conn.execute("ROLLBACK TO SAVEPOINT fusion")
            raise ValueError(f"choque_en:{tabla}")
        conn.execute("RELEASE SAVEPOINT fusion")
    conn.execute(
        "UPDATE petra_contactos d SET "
        "  meta = COALESCE(o.meta, '{}'::jsonb) || COALESCE(d.meta, '{}'::jsonb), "
        "  email = COALESCE(d.email, o.email), "
        "  username = COALESCE(d.username, o.username), "
        "  opt_out = d.opt_out OR o.opt_out, "
        "  opt_out_at = COALESCE(d.opt_out_at, o.opt_out_at), "
        "  opt_out_motivo = COALESCE(d.opt_out_motivo, o.opt_out_motivo), "
        "  updated_at = NOW() "
        " FROM petra_contactos o WHERE d.id = %s AND o.id = %s",
        (destino_id, origen_id))
    conn.execute("DELETE FROM petra_contactos WHERE id = %s", (origen_id,))


def _t_crear_agente(args):
    nombre = (args.get("nombre") or "").strip()
    tel = _tel_co(args.get("telefono"))
    ciudad = (args.get("ciudad") or "").strip()
    if not nombre or not tel:
        return {"error": "falta nombre o telefono"}
    metadata = {"estado_agente": "pendiente"}
    if ciudad:
        metadata["ciudad"] = ciudad
    with _db._conexion_directa(timeout=10) as conn:
        # Una persona = una ficha: si el número ya existe (p. ej. escribió al
        # bot como interesada), se le suma el rol de agente a esa ficha.
        previos = conn.execute(
            "SELECT r.rol FROM petra_contactos c "
            "  LEFT JOIN petra_contacto_roles r ON r.contacto_id = c.id "
            " WHERE c.telefono = %s", (tel,)
        ).fetchall()
        # 1. upsert contacto
        cur = conn.execute(
            "INSERT INTO petra_contactos (telefono, nombre) VALUES (%s, %s) "
            "ON CONFLICT (telefono) DO UPDATE SET nombre = EXCLUDED.nombre "
            "RETURNING id",
            (tel, nombre),
        )
        contacto_id = cur.fetchone()[0]
        # 2. upsert rol agente_petra
        conn.execute(
            "INSERT INTO petra_contacto_roles (contacto_id, rol, metadata) "
            "VALUES (%s, 'agente_petra', %s::jsonb) "
            "ON CONFLICT (contacto_id, rol, edificio_id) DO UPDATE "
            "   SET metadata = petra_contacto_roles.metadata || EXCLUDED.metadata, "
            "       updated_at = NOW()",
            (contacto_id, json.dumps(metadata)),
        )
        conn.commit()
    out = {"ok": True, "telefono": tel, "nombre": nombre, "estado": "pendiente"}
    if previos:
        out["ficha_existente"] = True
        out["otros_roles"] = sorted({r[0] for r in previos if r[0] and r[0] != "agente_petra"})
    return out


def _t_listar_conjuntos(args):
    with _db._conexion_directa(timeout=10) as conn:
        rows = conn.execute(
            "SELECT codigo, nombre, ciudad, listo_inm_at IS NOT NULL "
            "  FROM conjuntos_visitante "
            " ORDER BY nombre ASC LIMIT 500"
        ).fetchall()
    return {
        "count": len(rows),
        "conjuntos": [
            {"codigo": r[0], "nombre": r[1], "ciudad": r[2] or "",
             "listo_inm": bool(r[3])}
            for r in rows
        ],
    }


def _iso(f):
    return f.isoformat() if f else None


def _t_listar_listos_inm(args):
    """Lo que Fabricio marcó «Listo para INM» (listo_inm_at no NULL)."""
    with _db._conexion_directa(timeout=10) as conn:
        conjuntos = conn.execute(
            "SELECT c.codigo, c.nombre, c.ciudad, c.listo_inm_at, "
            "       (SELECT count(*) FROM inmuebles_visitante i "
            "         WHERE i.conjunto_id = c.id AND i.activo "
            "           AND i.gestionado_por_petra) "
            "  FROM conjuntos_visitante c "
            " WHERE c.listo_inm_at IS NOT NULL "
            " ORDER BY c.listo_inm_at DESC, c.id DESC"
        ).fetchall()
        inmuebles = conn.execute(
            "SELECT i.id, c.codigo, c.nombre, i.tipo, i.nro, i.operacion, i.activo, "
            "       i.listo_inm_at, COALESCE(i.gestionado_por_petra, FALSE) "
            "  FROM inmuebles_visitante i "
            "  JOIN conjuntos_visitante c ON c.id = i.conjunto_id "
            " WHERE i.listo_inm_at IS NOT NULL "
            " ORDER BY i.listo_inm_at DESC, i.id DESC"
        ).fetchall()
    return {
        "conjuntos": [{"codigo": r[0], "nombre": r[1], "ciudad": r[2] or "",
                       "listo_inm_at": _iso(r[3]),
                       "inmuebles_mandato_petra": r[4],
                       "mandato_petra": r[4] > 0} for r in conjuntos],
        "inmuebles": [{"codigo_inmueble": _codigo_inmueble(r[0]),
                       "conjunto": {"codigo": r[1], "nombre": r[2]},
                       "tipo": r[3], "nro": r[4], "operacion": r[5],
                       "activo": bool(r[6]), "listo_inm_at": _iso(r[7]),
                       "mandato_petra": bool(r[8])}
                      for r in inmuebles],
        "total_conjuntos": len(conjuntos),
        "total_inmuebles": len(inmuebles),
    }


def _resolver_agente_y_conjunto(conn, telefono, codigo):
    """Devuelve (contacto_id, conjunto_id) o lanza ValueError con mensaje."""
    row_a = conn.execute(
        "SELECT c.id FROM petra_contacto_roles r "
        "  JOIN petra_contactos c ON c.id = r.contacto_id "
        " WHERE r.rol='agente_petra' AND c.telefono = %s", (telefono,)
    ).fetchone()
    if not row_a:
        raise ValueError(f"agente_no_encontrada:{telefono}")
    row_c = conn.execute(
        "SELECT id FROM conjuntos_visitante WHERE codigo = %s", (str(codigo),)
    ).fetchone()
    if not row_c:
        raise ValueError(f"conjunto_no_encontrado:{codigo}")
    return row_a[0], row_c[0]


def _t_asignar_codigo(args):
    tel = (args.get("telefono") or "").strip()
    codigo = (args.get("codigo") or "").strip()
    fecha = (args.get("fecha_envio") or "").strip()
    if not tel or not codigo:
        return {"error": "falta telefono o codigo"}
    try:
        with _db._conexion_directa(timeout=10) as conn:
            contacto_id, conjunto_id = _resolver_agente_y_conjunto(conn, tel, codigo)
            if fecha:
                # INSERT con fecha custom; si ya existía, UPDATE la fecha.
                conn.execute(
                    "INSERT INTO qr.petra_agente_conjuntos "
                    "  (contacto_id, conjunto_id, asignado_at) "
                    "VALUES (%s, %s, %s::date) "
                    "ON CONFLICT (contacto_id, conjunto_id) "
                    "DO UPDATE SET asignado_at = EXCLUDED.asignado_at",
                    (contacto_id, conjunto_id, fecha),
                )
            else:
                conn.execute(
                    "INSERT INTO qr.petra_agente_conjuntos (contacto_id, conjunto_id) "
                    "VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (contacto_id, conjunto_id),
                )
            conn.commit()
    except ValueError as e:
        return {"error": str(e)}
    return {"ok": True, "telefono": tel, "codigo": codigo,
            "fecha_envio": fecha or "hoy"}


def _t_ajustar_fecha_envio_codigo(args):
    tel = (args.get("telefono") or "").strip()
    codigo = (args.get("codigo") or "").strip()
    # Nota: NO usamos .strip() con default — un string vacío significa "borrar".
    fecha_raw = args.get("fecha_envio")
    if fecha_raw is None:
        return {"error": "falta fecha_envio (usá '' para borrar)"}
    if not tel or not codigo:
        return {"error": "falta telefono o codigo"}
    fecha = str(fecha_raw).strip()
    try:
        with _db._conexion_directa(timeout=10) as conn:
            contacto_id, conjunto_id = _resolver_agente_y_conjunto(conn, tel, codigo)
            if fecha == "":
                cur = conn.execute(
                    "UPDATE qr.petra_agente_conjuntos "
                    "   SET asignado_at = NULL "
                    " WHERE contacto_id = %s AND conjunto_id = %s "
                    "RETURNING contacto_id",
                    (contacto_id, conjunto_id),
                )
            else:
                cur = conn.execute(
                    "UPDATE qr.petra_agente_conjuntos "
                    "   SET asignado_at = %s::date "
                    " WHERE contacto_id = %s AND conjunto_id = %s "
                    "RETURNING contacto_id",
                    (fecha, contacto_id, conjunto_id),
                )
            found = cur.fetchone()
            conn.commit()
    except ValueError as e:
        return {"error": str(e)}
    if not found:
        return {"error": "no_estaba_asignado",
                "mensaje": f"{tel} no tiene asignado el código {codigo}. "
                            "Usá asignar_codigo con fecha_envio directamente."}
    return {"ok": True, "telefono": tel, "codigo": codigo,
            "fecha_envio": fecha or "(sin fecha)"}


def _t_quitar_codigo(args):
    tel = (args.get("telefono") or "").strip()
    codigo = (args.get("codigo") or "").strip()
    if not tel or not codigo:
        return {"error": "falta telefono o codigo"}
    try:
        with _db._conexion_directa(timeout=10) as conn:
            contacto_id, conjunto_id = _resolver_agente_y_conjunto(conn, tel, codigo)
            cur = conn.execute(
                "DELETE FROM qr.petra_agente_conjuntos "
                " WHERE contacto_id = %s AND conjunto_id = %s RETURNING contacto_id",
                (contacto_id, conjunto_id),
            )
            removed = cur.fetchone()
            conn.commit()
    except ValueError as e:
        return {"error": str(e)}
    return {"ok": True, "telefono": tel, "codigo": codigo,
            "estaba_asignado": removed is not None}


def _t_actualizar_agente(args):
    tel = (args.get("telefono") or "").strip()
    campos = args.get("campos") or {}
    if not tel or not isinstance(campos, dict) or not campos:
        return {"error": "falta telefono o campos"}
    nombre = campos.get("nombre")
    meta_patch = {}
    for k, v in campos.items():
        if k == "nombre":
            continue
        if k not in _CAMPOS_METADATA:
            return {"error": f"campo_invalido:{k}",
                    "validos": sorted(_CAMPOS_METADATA | {"nombre"})}
        # Normalización mínima: strings vacíos los removemos para no ensuciar
        if isinstance(v, str) and not v.strip():
            v = ""
        meta_patch[k] = v
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT c.id FROM petra_contacto_roles r "
            "  JOIN petra_contactos c ON c.id = r.contacto_id "
            " WHERE r.rol='agente_petra' AND c.telefono = %s", (tel,)
        ).fetchone()
        if not row:
            return {"error": "no_encontrada", "telefono": tel}
        contacto_id = row[0]
        if nombre is not None and nombre.strip():
            conn.execute(
                "UPDATE petra_contactos SET nombre = %s, updated_at = NOW() "
                "WHERE id = %s", (nombre.strip(), contacto_id))
        if meta_patch:
            conn.execute(
                "UPDATE petra_contacto_roles "
                "   SET metadata = COALESCE(metadata,'{}'::jsonb) || %s::jsonb, "
                "       updated_at = NOW() "
                " WHERE rol='agente_petra' AND contacto_id = %s",
                (json.dumps(meta_patch), contacto_id))
        conn.commit()
    return {"ok": True, "telefono": tel, "actualizado": campos}


_TIPOS_MEDIA_VALIDOS = {
    "foto_conjunto", "foto_inmueble", "foto_agente",
    "video_conjunto", "video_inmueble", "video_agente",
    "libro_arriendos", "libro_ventas",
    "qr_instalado", "zonas_comunes", "frente_conjunto", "inventario",
    "documento", "otro",
}


def _inferir_extension(mime, source_url):
    mime = (mime or "").lower()
    mapa = {
        "image/jpeg": "jpg", "image/jpg": "jpg",
        "image/png": "png", "image/webp": "webp", "image/gif": "gif",
        "video/mp4": "mp4", "video/quicktime": "mov", "video/3gpp": "3gp",
        "application/pdf": "pdf",
    }
    if mime in mapa:
        return mapa[mime]
    # Fallback por URL
    try:
        tail = (source_url or "").split("?")[0].rsplit(".", 1)[-1].lower()
        if 1 <= len(tail) <= 5 and tail.isalnum():
            return tail
    except Exception:
        pass
    return "bin"


BASE64_MAX = 10 * 1024 * 1024  # bytes ya decodificados
RAMA_MAX = 10 * 1024 * 1024    # archivo leído de una rama claude/* de petra-inm


def _guardar_base64(b64, destino, mime, nombre):
    """Decodifica contenido_base64 a `destino`. Devuelve (bytes, mime).
    Acepta el prefijo 'data:<mime>;base64,'. Lanza ErrorMedia con el motivo."""
    import base64 as _b64
    import binascii as _binascii
    import mimetypes as _mimetypes
    from app import media_video as mv

    texto = b64.strip() if isinstance(b64, str) else ""
    if texto.startswith("data:") and "," in texto:
        cabecera, texto = texto.split(",", 1)
        mime = mime or cabecera[5:].split(";")[0]
    texto = "".join(texto.split())
    # Corta antes de decodificar algo enorme (4 caracteres base64 = 3 bytes).
    if len(texto) * 3 // 4 > BASE64_MAX + 3:
        raise mv.ErrorMedia(f"archivo_muy_grande:{len(texto) * 3 // 4 // mv.MB}MB "
                            f"(máximo {BASE64_MAX // mv.MB}MB por contenido_base64)")
    try:
        datos = _b64.b64decode(texto, validate=True)
    except (_binascii.Error, ValueError):
        raise mv.ErrorMedia("contenido_base64_invalido")
    if not datos:
        raise mv.ErrorMedia("contenido_base64_vacio")
    if len(datos) > BASE64_MAX:
        raise mv.ErrorMedia(f"archivo_muy_grande:{len(datos) // mv.MB}MB "
                            f"(máximo {BASE64_MAX // mv.MB}MB por contenido_base64)")
    with open(destino, "wb") as f:
        f.write(datos)
    mime = (mime or "").split(";")[0].strip().lower() or \
        (_mimetypes.guess_type(nombre)[0] if nombre else None) or \
        "application/octet-stream"
    return len(datos), mime


def _t_agregar_media(args):
    import os as _os
    import shutil as _shutil
    import threading as _threading
    from app import media_video as mv

    cod_conj = (args.get("codigo_conjunto") or "").strip()
    url = (args.get("url") or "").strip()
    b64 = args.get("contenido_base64") or ""
    rama = (args.get("rama") or "").strip()
    ruta_repo = (args.get("ruta_repo") or "").strip()
    tipo = (args.get("tipo") or "foto_conjunto").strip()
    cod_inm = (args.get("codigo_inmueble") or "").strip()
    nota = (args.get("nota") or "").strip()
    if not cod_conj:
        return {"error": "falta codigo_conjunto"}
    bandeja_id = args.get("bandeja_id")
    r2_clave = (args.get("r2_clave") or "").strip()
    if r2_clave and bandeja_id in (None, ""):
        return {"error": "r2_clave va con bandeja_id (el id de bandeja_pendientes)"}
    if bool(rama) != bool(ruta_repo):
        return {"error": "rama y ruta_repo van juntos"}
    if [bool(url), bool(b64), bool(rama), bandeja_id not in (None, "")].count(True) != 1:
        return {"error": "mandar url, contenido_base64, rama + ruta_repo o "
                         "bandeja_id (uno solo)"}
    if tipo not in _TIPOS_MEDIA_VALIDOS:
        return {"error": f"tipo_invalido:{tipo}",
                "validos": sorted(_TIPOS_MEDIA_VALIDOS)}

    # 1) Resolver conjunto e inmueble en DB.
    with _db._conexion_directa(timeout=10) as conn:
        row_c = conn.execute(
            "SELECT id FROM conjuntos_visitante WHERE codigo = %s",
            (cod_conj,)).fetchone()
        if not row_c:
            return {"error": f"conjunto_no_encontrado:{cod_conj}"}
        conjunto_id = row_c[0]
        inmueble_id = None
        if cod_inm:
            cod_inm_num = cod_inm.lstrip("Pp")
            try:
                iid = int(cod_inm_num)
                row_i = conn.execute(
                    "SELECT id FROM inmuebles_visitante WHERE id = %s", (iid,)
                ).fetchone()
                if row_i:
                    inmueble_id = row_i[0]
            except Exception:
                pass

    # 2a) Archivo de la bandeja del panel (R2): no se copia, solo se registra.
    if bandeja_id not in (None, ""):
        return _media_desde_r2(bandeja_id, r2_clave, conjunto_id, inmueble_id,
                               cod_conj, cod_inm, tipo, nota)

    # 2) Archivo a disco (no a memoria: un video grande tumbaba el bot).
    carpeta = mv.carpeta_temporal()
    original = _os.path.join(carpeta, "original")
    try:
        if b64:
            nombre = _os.path.basename((args.get("nombre_archivo") or "").strip())
            tam, mime = _guardar_base64(b64, original, args.get("mime"), nombre)
            url = f"archivo:{nombre or 'sin_nombre'}"  # queda en source_url
        elif rama:
            from app import media_inm
            import mimetypes as _mimetypes
            tam, motivo = media_inm.leer_de_rama(rama, ruta_repo, original, RAMA_MAX)
            if motivo:
                raise mv.ErrorMedia(motivo)
            nombre = _os.path.basename(ruta_repo)
            mime = (args.get("mime") or "").strip().lower() or \
                _mimetypes.guess_type(nombre)[0] or "application/octet-stream"
            url = f"petra-inm:{rama}:{ruta_repo}"  # queda en source_url
        else:
            nombre = ""
            tam, mime = mv.descargar(url, original)
    except mv.ErrorMedia as e:
        _shutil.rmtree(carpeta, ignore_errors=True)
        return {"error": str(e)}
    ext = _inferir_extension(mime, nombre or url)
    datos = {"conjunto_id": conjunto_id, "inmueble_id": inmueble_id,
             "cod_conj": cod_conj, "cod_inm": cod_inm or None, "tipo": tipo,
             "nota": nota, "url": url, "mime": mime, "ext": ext}

    # 3a) Archivo normal: se sube ya.
    if tam <= mv.PARTE_MAX:
        try:
            return _media_subir_y_registrar(datos, [original])
        finally:
            _shutil.rmtree(carpeta, ignore_errors=True)
    if not mv.es_video(mime, ext):
        _shutil.rmtree(carpeta, ignore_errors=True)
        return {"error": f"archivo_muy_grande:{tam // mv.MB}MB (solo los videos pueden "
                         f"pasar de {mv.PARTE_MAX // mv.MB}MB)"}

    # 3b) Video grande: partir sin recomprimir, en segundo plano.
    with _db._conexion_directa(timeout=10) as conn:
        trabajo_id = conn.execute(
            "INSERT INTO qr.media_trabajos (codigo_conjunto, source_url) "
            "VALUES (%s, %s) RETURNING id", (cod_conj, url[:1024])).fetchone()[0]
        conn.commit()
    _threading.Thread(target=_media_trabajo, args=(trabajo_id, datos, carpeta, original),
                      name=f"media-{trabajo_id}", daemon=True).start()
    log.info("[mcp] agregar_media trabajo=%s conjunto=%s %sMB", trabajo_id, cod_conj,
             tam // mv.MB)
    return {"ok": True, "en_proceso": True, "trabajo_id": trabajo_id,
            "tamano_bytes": tam,
            "mensaje": "Video grande: se está partiendo en trozos (sin perder "
                       "calidad). Consultá estado_media con este trabajo_id en "
                       "1-2 minutos para ver las URLs de cada parte."}


def _media_subir_y_registrar(datos, archivos):
    """Sube cada archivo a petra-inm y lo registra en qr.petra_conjunto_media.
    Varias partes → nota con '(parte i/n)'."""
    import uuid as _uuid
    from app import media_inm

    n = len(archivos)
    ext = archivos[0].rsplit(".", 1)[-1] if n > 1 else datos["ext"]
    mime = datos["mime"]
    guardados = []
    for i, path in enumerate(archivos, 1):
        with open(path, "rb") as f:
            contenido = f.read()
        ruta = f"conjuntos/{datos['cod_conj']}/{_uuid.uuid4().hex}.{ext}"
        url_pub, motivo = media_inm.subir_detalle(contenido, ruta)
        if not url_pub:
            out = {"error": f"upload_github_fallo:{motivo}"}
            if guardados:
                out["guardadas_antes_del_error"] = guardados
            return out
        nota = datos["nota"]
        if n > 1:
            nota = f"{nota} (parte {i}/{n})".strip()
        with _db._conexion_directa(timeout=10) as conn:
            media_id = conn.execute(
                "INSERT INTO qr.petra_conjunto_media "
                "  (conjunto_id, inmueble_id, tipo, url, mime, tamano_bytes, "
                "   nota, source_url, subido_por) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                (datos["conjunto_id"], datos["inmueble_id"], datos["tipo"], url_pub,
                 mime, len(contenido), nota or None, datos["url"][:1024],
                 "delmar_via_mcp")).fetchone()[0]
            conn.commit()
        guardados.append({"id": media_id, "url": url_pub, "tamano_bytes": len(contenido)})
    out = {"ok": True, "tipo": datos["tipo"], "codigo_conjunto": datos["cod_conj"],
           "codigo_inmueble": datos["cod_inm"], "mime": mime}
    if n == 1:
        # Misma forma de respuesta que antes para archivos normales.
        out.update({"id": guardados[0]["id"], "url_guardada": guardados[0]["url"],
                    "tamano_bytes": guardados[0]["tamano_bytes"]})
    else:
        out.update({"partes": n, "media": guardados,
                    "urls": [g["url"] for g in guardados]})
    return out


def _media_trabajo(trabajo_id, datos, carpeta, original):
    import shutil as _shutil
    from app import media_video as mv
    try:
        archivos = mv.preparar(original, datos["mime"], datos["ext"], carpeta)
        res = _media_subir_y_registrar(datos, archivos)
        estado, error = ("ok", None) if res.get("ok") else ("error", res.get("error"))
    except mv.ErrorMedia as e:
        res, estado, error = None, "error", str(e)
    except Exception as e:
        log.exception("[mcp] media trabajo=%s falló", trabajo_id)
        res, estado, error = None, "error", f"error_interno:{type(e).__name__}"
    finally:
        _shutil.rmtree(carpeta, ignore_errors=True)
    log.info("[mcp] media trabajo=%s %s %s", trabajo_id, estado, error or "")
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE qr.media_trabajos SET estado = %s, resultado = %s::jsonb, "
            "       error = %s, updated_at = NOW() WHERE id = %s",
            (estado, json.dumps(res) if res else None, error, trabajo_id))
        conn.commit()


def _t_estado_media(args):
    try:
        tid = int(args.get("trabajo_id"))
    except (TypeError, ValueError):
        return {"error": "falta trabajo_id"}
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT estado, codigo_conjunto, resultado, error, created_at, "
            "       updated_at < NOW() - INTERVAL '30 minutes' "
            "  FROM qr.media_trabajos WHERE id = %s", (tid,)).fetchone()
    if not row:
        return {"error": f"trabajo_no_encontrado:{tid}"}
    estado, cod, res, error, creado, viejo = row
    if estado == "procesando" and viejo:
        estado, error = "error", "interrumpido (el servidor se reinició); volvé a intentar"
    out = {"trabajo_id": tid, "estado": estado, "codigo_conjunto": cod,
           "creado": creado.isoformat() if creado else ""}
    if res:
        out["resultado"] = res
    if error:
        out["error"] = error
    return out


def _t_listar_media_conjunto(args):
    cod = (args.get("codigo_conjunto") or "").strip()
    tipo_filter = (args.get("tipo") or "").strip()
    if not cod:
        return {"error": "falta codigo_conjunto"}
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT id FROM conjuntos_visitante WHERE codigo = %s", (cod,)
        ).fetchone()
        if not row:
            return {"error": f"conjunto_no_encontrado:{cod}"}
        where = ["conjunto_id = %s"]
        params = [row[0]]
        if tipo_filter:
            where.append("tipo = %s")
            params.append(tipo_filter)
        rows = conn.execute(
            "SELECT id, tipo, url, mime, tamano_bytes, nota, inmueble_id, created_at "
            "  FROM qr.petra_conjunto_media "
            " WHERE " + " AND ".join(where) +
            " ORDER BY created_at DESC LIMIT 500",
            tuple(params)).fetchall()
    out = [{
        "id": r[0], "tipo": r[1], "url": r[2], "mime": r[3],
        "tamano_bytes": r[4], "nota": r[5] or "",
        "inmueble_id": r[6],
        "created_at": r[7].isoformat() if r[7] else None,
    } for r in rows]
    return {"codigo_conjunto": cod, "count": len(out), "media": out}


_MEDIA_TIPOS_VALIDOS = _TIPOS_MEDIA_VALIDOS


def _t_actualizar_media_tipo(args):
    try:
        mid = int(args.get("media_id") or 0)
    except (TypeError, ValueError):
        return {"error": "media_id invalido"}
    if not mid:
        return {"error": "falta media_id"}
    tipo = (args.get("tipo") or "").strip()
    nota = args.get("nota")
    cod_inm = args.get("codigo_inmueble")
    if not tipo and nota is None and cod_inm is None:
        return {"error": "nada_que_cambiar: pasá tipo, nota o codigo_inmueble"}
    if tipo and tipo not in _MEDIA_TIPOS_VALIDOS:
        return {"error": f"tipo_invalido:{tipo}",
                "validos": sorted(_MEDIA_TIPOS_VALIDOS)}
    sets, params = [], []
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT conjunto_id FROM qr.petra_conjunto_media WHERE id = %s", (mid,)
        ).fetchone()
        if not row:
            return {"error": f"media_no_encontrada:{mid}"}
        if tipo:
            sets.append("tipo = %s")
            params.append(tipo)
        if nota is not None:
            sets.append("nota = %s")
            params.append(nota)
        if cod_inm is not None:
            iid = None
            if str(cod_inm).strip():
                iid, err = _inmueble_de_conjunto(conn, cod_inm, row[0])
                if err:
                    return err
            sets.append("inmueble_id = %s")
            params.append(iid)
        conn.execute(f"UPDATE qr.petra_conjunto_media SET {', '.join(sets)} WHERE id = %s",
                     (*params, mid))
        r = conn.execute("SELECT tipo, nota, inmueble_id FROM qr.petra_conjunto_media "
                         "WHERE id = %s", (mid,)).fetchone()
        conn.commit()
    return {"ok": True, "media_id": mid, "tipo": r[0], "nota": r[1],
            "codigo_inmueble": _codigo_inmueble(r[2]) if r[2] else None}


def _inmueble_de_conjunto(conn, cod_inm, conjunto_id):
    """(id, None) si el inmueble existe y es del conjunto; (None, error) si no."""
    iid = _id_inmueble(conn, cod_inm)
    if not iid:
        return None, {"error": f"inmueble_no_encontrado:{cod_inm}"}
    cid = conn.execute("SELECT conjunto_id FROM inmuebles_visitante WHERE id = %s",
                       (iid,)).fetchone()[0]
    if cid != conjunto_id:
        cod = conn.execute("SELECT codigo FROM conjuntos_visitante WHERE id = %s",
                           (cid,)).fetchone()
        return None, {"error": "inmueble_de_otro_conjunto",
                      "codigo_inmueble": _codigo_inmueble(iid),
                      "su_conjunto": cod[0] if cod else None}
    return iid, None


def _borrar_archivo_media(url):
    """Borra del repo de material INM (petra-inm) el archivo de `url`.
    Nunca borra del repo de Soy Petra. Devuelve 'borrado', 'no_existia',
    'no_es_del_repo' o 'error:<detalle>'."""
    from app import media_inm
    return media_inm.borrar(url)


def _t_borrar_media(args):
    if args.get("confirm") is not True:
        return {"error": "falta confirm=true (el borrado es definitivo)"}
    try:
        mid = int(args.get("media_id") or 0)
    except (TypeError, ValueError):
        return {"error": "media_id invalido"}
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute("SELECT url FROM qr.petra_conjunto_media WHERE id = %s",
                           (mid,)).fetchone()
        if not row:
            return {"error": f"media_no_encontrada:{mid}"}
        url = row[0]
        otros = conn.execute("SELECT count(*) FROM qr.petra_conjunto_media "
                             "WHERE url = %s AND id <> %s", (url, mid)).fetchone()[0]
    # Primero el archivo: si GitHub falla, el registro queda y se puede reintentar.
    archivo = "compartido_no_se_borra" if otros else _borrar_archivo_media(url)
    if archivo.startswith("error:"):
        return {"error": f"no_pude_borrar_el_archivo:{archivo[6:]}", "media_id": mid}
    with _db._conexion_directa(timeout=10) as conn:
        conn.execute("DELETE FROM qr.petra_conjunto_media WHERE id = %s", (mid,))
        conn.commit()
    log.info("[mcp] borrar_media id=%s archivo=%s", mid, archivo)
    return {"ok": True, "media_id": mid, "archivo": archivo}


def _t_mover_media(args):
    try:
        mid = int(args.get("media_id") or 0)
    except (TypeError, ValueError):
        return {"error": "media_id invalido"}
    cod = (args.get("codigo_conjunto_nuevo") or "").strip()
    cod_inm = args.get("codigo_inmueble")
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute("SELECT inmueble_id FROM qr.petra_conjunto_media WHERE id = %s",
                           (mid,)).fetchone()
        if not row:
            return {"error": f"media_no_encontrada:{mid}"}
        c = conn.execute("SELECT id FROM conjuntos_visitante WHERE codigo = %s",
                         (cod,)).fetchone()
        if not c:
            return {"error": f"conjunto_no_encontrado:{cod}"}
        if cod_inm is not None and str(cod_inm).strip():
            iid, err = _inmueble_de_conjunto(conn, cod_inm, c[0])
            if err:
                return err
        elif cod_inm is not None:
            iid = None
        else:
            iid = row[0]
            if iid and conn.execute("SELECT conjunto_id FROM inmuebles_visitante "
                                    "WHERE id = %s", (iid,)).fetchone()[0] != c[0]:
                iid = None
        conn.execute("UPDATE qr.petra_conjunto_media SET conjunto_id = %s, inmueble_id = %s "
                     "WHERE id = %s", (c[0], iid, mid))
        conn.commit()
    log.info("[mcp] mover_media id=%s conjunto=%s inmueble=%s", mid, cod, iid)
    return {"ok": True, "media_id": mid, "codigo_conjunto": cod,
            "codigo_inmueble": _codigo_inmueble(iid) if iid else None}


def _t_cambiar_telefono_agente(args):
    actual = _tel_co(args.get("telefono_actual"))
    nuevo = _tel_co(args.get("telefono_nuevo"))
    if not actual or not nuevo:
        return {"error": "falta telefono_actual o telefono_nuevo"}
    if actual == nuevo:
        return {"error": "son iguales"}
    with _db._conexion_directa(timeout=10) as conn:
        # Verificar que el actual exista y sea agente.
        row = conn.execute(
            "SELECT c.id FROM petra_contacto_roles r "
            "  JOIN petra_contactos c ON c.id = r.contacto_id "
            " WHERE r.rol='agente_petra' AND c.telefono = %s", (actual,)
        ).fetchone()
        if not row:
            return {"error": f"agente_actual_no_encontrada:{actual}"}
        # Si el número nuevo ya es de otra ficha (la misma persona que, p. ej.,
        # escribió al bot), se fusionan: queda una sola con todos sus roles.
        ya = conn.execute(
            "SELECT id FROM petra_contactos WHERE telefono = %s", (nuevo,)
        ).fetchone()
        fusionada = None
        if ya:
            otra_agente = conn.execute(
                "SELECT 1 FROM petra_contacto_roles WHERE contacto_id = %s "
                "   AND rol = 'agente_petra'", (ya[0],)
            ).fetchone()
            if otra_agente:
                return {"error": f"telefono_nuevo_es_de_otra_agente:{nuevo}"}
            try:
                _fusionar_contacto(conn, row[0], ya[0])
            except ValueError as e:
                conn.rollback()
                return {"error": "no_se_puede_fusionar", "detalle": str(e),
                        "hint": "Las dos fichas tienen datos que chocan; "
                                "pedile al administrador que las revise."}
            fusionada = ya[0]
        conn.execute(
            "UPDATE petra_contactos SET telefono = %s, updated_at = NOW() "
            "WHERE id = %s", (nuevo, row[0]))
        # Los incentivos guardan una copia del teléfono de la agente.
        if conn.execute("SELECT to_regclass('qr.agente_incentivos')").fetchone()[0]:
            conn.execute(
                "UPDATE qr.agente_incentivos SET telefono = %s "
                " WHERE contacto_id = %s OR telefono = %s", (nuevo, row[0], actual))
        conn.commit()
    if fusionada:
        return {"ok": True, "telefono_actual": actual, "telefono_nuevo": nuevo,
                "fusionada_con_ficha": fusionada}
    return {"ok": True, "telefono_actual": actual, "telefono_nuevo": nuevo}


def _t_eliminar_agente(args):
    tel = (args.get("telefono") or "").strip()
    confirm = bool(args.get("confirm"))
    if not tel:
        return {"error": "falta telefono"}
    if not confirm:
        return {"error": "requiere_confirm_true",
                "mensaje": "Esta acción es irreversible. Pasá confirm=true "
                            "para ejecutar."}
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT c.id, c.nombre FROM petra_contacto_roles r "
            "  JOIN petra_contactos c ON c.id = r.contacto_id "
            " WHERE r.rol='agente_petra' AND c.telefono = %s", (tel,)
        ).fetchone()
        if not row:
            return {"error": f"no_encontrada:{tel}"}
        contacto_id, nombre = row[0], row[1]
        # Borrar el contacto cascada todo (roles, agente_conjuntos).
        conn.execute("DELETE FROM petra_contactos WHERE id = %s", (contacto_id,))
        conn.commit()
    return {"ok": True, "telefono": tel, "nombre": nombre,
            "borrado": True}


_CAMPOS_CONJUNTO_SQL_TIPO = {
    "nombre": "text", "ciudad": "text", "barrio": "text",
    "direccion": "text", "ubicacion_maps": "text",
    "fecha_activacion": "date",
    "envio_fotos_inventario": "bool",
    "envio_videos_conjunto": "bool",
    "envio_inventario_inmueble": "bool",
    "envio_qr_instalado": "bool",
    "envio_zonas_comunes": "bool",
    "envio_frente_conjunto": "bool",
    "notas": "text",
}


def _t_actualizar_conjunto(args):
    cod = (args.get("codigo") or "").strip()
    campos = args.get("campos") or {}
    if not cod or not isinstance(campos, dict) or not campos:
        return {"error": "falta codigo o campos"}
    set_parts = []
    params = []
    for k, v in campos.items():
        if k not in _CAMPOS_CONJUNTO:
            return {"error": f"campo_invalido:{k}",
                    "validos": sorted(_CAMPOS_CONJUNTO)}
        if k in _CHIPS_CONJUNTO:
            if not isinstance(v, bool):
                return {"error": f"{k}_debe_ser_true_o_false"}
            set_parts.append(_CHIPS_CONJUNTO[k])
            params.extend([v] * _CHIPS_CONJUNTO[k].count("%s"))
            continue
        set_parts.append(f"{k} = %s")
        params.append(v)
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT id, barrio, ciudad, direccion FROM conjuntos_visitante "
            " WHERE codigo = %s FOR UPDATE", (cod,)
        ).fetchone()
        if not row:
            return {"error": f"conjunto_no_encontrado:{cod}"}
        if campos.get("listo_inm") is True:
            # Vale lo que queda después de esta misma llamada.
            actuales = dict(zip(_REQUISITOS_LISTO_INM, row[1:]))
            faltan = [c for c in _REQUISITOS_LISTO_INM
                      if not str(campos.get(c, actuales[c]) or "").strip()]
            if faltan:
                return {"error": "listo_inm_faltan_datos", "faltan": faltan,
                        "mensaje": "No se puede marcar Listo para INM: falta "
                                   + ", ".join(faltan) + " del conjunto."}
        params.append(row[0])
        conn.execute(
            f"UPDATE conjuntos_visitante SET {', '.join(set_parts)} "
            f"WHERE id = %s", tuple(params))
        conn.commit()
    if _CHIPS_CONJUNTO.keys() & campos.keys():
        _conjunto_cache_bust()
    return {"ok": True, "codigo": cod, "actualizado": campos}


def _conjunto_cache_bust():
    try:
        from app.petra_visitante.router import _conjunto_cache_bust as bust
        bust()
    except Exception:
        pass


# Tablas que cuelgan de un conjunto. Varias borran en cascada (inmuebles,
# interesados, media, agentes): por eso solo se elimina un conjunto vacío.
_DEPENDENCIAS_CONJUNTO = (
    ("inmuebles", "inmuebles_visitante"),
    ("interesados", "qr.visitante_contactos"),
    ("interesados_qr", "qr.petra_interesados_qr"),
    ("media", "qr.petra_conjunto_media"),
    ("agentes", "qr.petra_agente_conjuntos"),
    ("incentivos", "qr.agente_incentivos"),
    ("bienvenidas", "petra_bienvenidas_enviadas"),
)


def _t_eliminar_conjunto(args):
    cod = (args.get("codigo") or "").strip()
    if not cod:
        return {"error": "falta codigo"}
    if args.get("confirm") is not True:
        return {"error": "falta confirm=true (el borrado es definitivo)"}
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT id, nombre FROM conjuntos_visitante WHERE codigo = %s FOR UPDATE",
            (cod,)).fetchone()
        if not row:
            return {"error": f"conjunto_no_encontrado:{cod}"}
        cid, nombre = row
        conteo = {}
        for nombre_dep, tabla in _DEPENDENCIAS_CONJUNTO:
            if conn.execute("SELECT to_regclass(%s)", (tabla,)).fetchone()[0] is None:
                continue
            n = conn.execute(f"SELECT count(*) FROM {tabla} WHERE conjunto_id = %s",
                             (cid,)).fetchone()[0]
            if n:
                conteo[nombre_dep] = n
        if conteo:
            return {"error": "no_esta_vacio", "codigo": cod, "nombre": nombre, **conteo}
        conn.execute("DELETE FROM conjuntos_visitante WHERE id = %s", (cid,))
        conn.commit()
    _conjunto_cache_bust()
    log.info("[mcp] eliminar_conjunto codigo=%s id=%s", cod, cid)
    return {"ok": True, "codigo": cod, "nombre": nombre, "borrado": True}


def _t_ficha_conjunto(args):
    cod = (args.get("codigo") or "").strip()
    if not cod:
        return {"error": "falta codigo"}
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT id, codigo, nombre, ciudad, barrio, direccion, "
            "       ubicacion_maps, fecha_activacion, envio_fotos_inventario, "
            "       envio_videos_conjunto, envio_inventario_inmueble, notas, "
            "       envio_qr_instalado, envio_zonas_comunes, envio_frente_conjunto, "
            "       inventario_recibido_at, material_recibido_at, qr_instalado, "
            "       qr_instalado_en "
            "  FROM conjuntos_visitante WHERE codigo = %s", (cod,)
        ).fetchone()
        if not row:
            return {"error": f"conjunto_no_encontrado:{cod}"}
        # Agentes asignadas a este conjunto.
        agts = conn.execute(
            "SELECT c.telefono, c.nombre, ac.asignado_at "
            "  FROM qr.petra_agente_conjuntos ac "
            "  JOIN petra_contactos c ON c.id = ac.contacto_id "
            " WHERE ac.conjunto_id = %s ORDER BY ac.asignado_at ASC",
            (row[0],)
        ).fetchall()
        inms = conn.execute(
            "SELECT id, tipo, nro, operacion, precio, propietario_telefono, "
            "       propietario_username, COALESCE(gestionado_por_petra, FALSE) "
            "  FROM inmuebles_visitante WHERE conjunto_id = %s AND activo "
            " ORDER BY creado_en DESC LIMIT 200", (row[0],)).fetchall()
    return {
        "codigo": row[1], "nombre": row[2],
        "ciudad": row[3] or "", "barrio": row[4] or "",
        "direccion": row[5] or "", "ubicacion_maps": row[6] or "",
        "fecha_activacion": row[7].isoformat() if row[7] else "",
        "envio_fotos_inventario": bool(row[8]),
        "envio_videos_conjunto": bool(row[9]),
        "envio_inventario_inmueble": bool(row[10]),
        "notas": row[11] or "",
        "envio_qr_instalado": bool(row[12]),
        "envio_zonas_comunes": bool(row[13]),
        "envio_frente_conjunto": bool(row[14]),
        "inventario_recibido": bool(row[15]),
        "inventario_recibido_at": row[15].isoformat() if row[15] else "",
        "material_recibido": bool(row[16]),
        "material_recibido_at": row[16].isoformat() if row[16] else "",
        "qr_instalado": bool(row[17]),
        "qr_instalado_en": row[18].isoformat() if row[18] else "",
        "agentes": [
            {"telefono": a[0], "nombre": a[1],
             "fecha_envio_qr": a[2].isoformat() if a[2] else ""}
            for a in agts
        ],
        "inmuebles": [
            {"codigo_inmueble": _codigo_inmueble(i[0]), "tipo": i[1], "nro": i[2],
             "operacion": i[3], "precio": i[4], "propietario_telefono": i[5],
             "propietario_username": i[6], "mandato_petra": bool(i[7])}
            for i in inms
        ],
    }


def _int_o_none(v, campo):
    if v is None or v == "":
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError(f"{campo}_no_es_numero")
    if n < 0:
        raise ValueError(f"{campo}_negativo")
    return n


def _t_crear_inmueble(args):
    cod = (args.get("codigo") or "").strip()
    operacion = (args.get("operacion") or "").strip().lower()
    tipo = (args.get("tipo") or "apartamento").strip().lower()
    nro = (args.get("nro") or "").strip() or "(sin especificar)"
    tel = (args.get("propietario_telefono") or "").strip() or None
    username = _username(args.get("propietario_username"))
    try:
        descripcion = _descripcion(args.get("descripcion"))
    except ValueError as e:
        return {"error": str(e)}
    anunciante = (args.get("anunciante") or "propietario").strip().lower()
    if not cod:
        return {"error": "falta codigo"}
    if anunciante not in _ANUNCIANTES:
        return {"error": f"anunciante_invalido:{anunciante}", "validos": list(_ANUNCIANTES)}
    if operacion not in ("arriendo", "venta"):
        return {"error": "operacion_invalida", "validos": ["arriendo", "venta"]}
    if tipo not in _TIPOS_INMUEBLE:
        return {"error": f"tipo_invalido:{tipo}", "validos": sorted(_TIPOS_INMUEBLE)}
    try:
        hab = _int_o_none(args.get("habitaciones"), "habitaciones")
        banos = _int_o_none(args.get("banos"), "banos")
        m2 = _int_o_none(args.get("m2"), "m2")
        precio = _int_o_none(args.get("precio"), "precio") or 0
        admin_valor = _int_o_none(args.get("admin_valor"), "admin_valor")
    except ValueError as e:
        return {"error": str(e)}
    admin_incluida = args.get("admin_incluida")
    if admin_incluida is not None:
        admin_incluida = bool(admin_incluida)
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT id FROM conjuntos_visitante WHERE codigo = %s", (cod,)
        ).fetchone()
        if not row:
            return {"error": f"conjunto_no_encontrado:{cod}"}
        cid = row[0]
        if not args.get("forzar"):
            dup = conn.execute(
                "SELECT id FROM inmuebles_visitante "
                " WHERE conjunto_id = %s AND nro = %s AND operacion = %s "
                "   AND tipo = %s AND activo LIMIT 1",
                (cid, nro, operacion, tipo)).fetchone()
            if dup:
                return {"error": "ya_existe", "inmueble_id": dup[0]}
        nuevo = conn.execute(
            "INSERT INTO inmuebles_visitante "
            "(conjunto_id, tipo, nro, operacion, habitaciones, banos, m2, "
            " precio, admin_valor, admin_incluida, propietario_telefono, "
            " propietario_username, descripcion, fuente, activo, es_inmobiliaria) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'petra', TRUE, %s) "
            "RETURNING id, propietario_telefono",
            (cid, tipo, nro, operacion, hab, banos, m2, precio,
             admin_valor, admin_incluida, tel, username, descripcion,
             anunciante == "inmobiliaria")).fetchone()
        conn.commit()
    log.info("[mcp] crear_inmueble id=%s conjunto=%s op=%s tipo=%s",
             nuevo[0], cod, operacion, tipo)
    return {"ok": True, "inmueble_id": nuevo[0],
            "codigo_inmueble": _codigo_inmueble(nuevo[0]), "codigo": cod,
            "operacion": operacion, "tipo": tipo, "nro": nro, "precio": precio,
            "propietario_telefono": nuevo[1], "propietario_username": username,
            "descripcion": descripcion, "anunciante": anunciante}


def _t_listar_inmuebles(args):
    cod = (args.get("codigo") or "").strip()
    if not cod:
        return {"error": "falta codigo"}
    with _db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT id FROM conjuntos_visitante WHERE codigo = %s", (cod,)
        ).fetchone()
        if not row:
            return {"error": f"conjunto_no_encontrado:{cod}"}
        rows = conn.execute(
            "SELECT id, tipo, nro, operacion, habitaciones, banos, m2, precio, "
            "       admin_valor, admin_incluida, propietario_telefono, activo, creado_en, "
            "       es_inmobiliaria, listo_inm_at IS NOT NULL, propietario_username, "
            "       descripcion, COALESCE(gestionado_por_petra, FALSE) "
            "  FROM inmuebles_visitante WHERE conjunto_id = %s "
            + ("" if args.get("incluir_inactivos") else "AND activo ")
            + "ORDER BY creado_en DESC LIMIT 200", (row[0],)).fetchall()
    cols = ("id", "tipo", "nro", "operacion", "habitaciones", "banos", "m2",
            "precio", "admin_valor", "admin_incluida", "propietario_telefono",
            "activo", "creado_en", "es_inmobiliaria", "listo_inm",
            "propietario_username", "descripcion", "mandato_petra")
    out = []
    for r in rows:
        d = dict(zip(cols, r))
        d["anunciante"] = _anunciante(d.pop("es_inmobiliaria"))
        d["creado_en"] = d["creado_en"].isoformat() if d["creado_en"] else ""
        d["codigo_inmueble"] = _codigo_inmueble(d["id"])
        d["listo_inm"] = bool(d["listo_inm"])
        out.append(d)
    return {"codigo": cod, "total": len(out), "inmuebles": out}


# Quién anuncia el inmueble. Se guarda en inmuebles_visitante.es_inmobiliaria
# (el mismo flag que usa el panel).
_ANUNCIANTES = ("propietario", "inmobiliaria")


def _anunciante(es_inmobiliaria):
    return "inmobiliaria" if es_inmobiliaria else "propietario"


_CAMPOS_INMUEBLE = {
    "anunciante": "anunciante", "tipo": "txt", "nro": "txt", "operacion": "txt", "habitaciones": "int",
    "banos": "int", "m2": "int", "precio": "int", "admin_valor": "int",
    "admin_incluida": "bool", "propietario_telefono": "txt", "activo": "bool",
    "propietario_username": "username", "descripcion": "descripcion",
}

DESCRIPCION_MAX = 1000


def _descripcion(v):
    """Texto libre del inmueble; vacío → None; más de 1.000 caracteres → error."""
    if v is None:
        return None
    if not isinstance(v, str):
        raise ValueError("descripcion_debe_ser_texto")
    v = v.strip()
    if len(v) > DESCRIPCION_MAX:
        raise ValueError(f"descripcion_muy_larga:max_{DESCRIPCION_MAX}")
    return v or None


def _username(v):
    """Usuario de WhatsApp sin la @ inicial; vacío → None."""
    v = str(v or "").strip().lstrip("@").strip()
    return v or None


def _codigo_inmueble(iid):
    return f"P{iid:04d}"


def _id_inmueble(conn, cod):
    """'P0165' / 'p165' / '165' → id existente, o None."""
    try:
        iid = int((cod or "").strip().lstrip("Pp"))
    except ValueError:
        return None
    row = conn.execute("SELECT id FROM inmuebles_visitante WHERE id = %s",
                       (iid,)).fetchone()
    return row[0] if row else None


def _t_ficha_inmueble(args):
    with _db._conexion_directa(timeout=10) as conn:
        iid = _id_inmueble(conn, args.get("codigo_inmueble"))
        if not iid:
            return {"error": f"inmueble_no_encontrado:{args.get('codigo_inmueble')}"}
        cur = conn.execute(
            "SELECT i.id, c.codigo, c.nombre, i.tipo, i.nro, i.operacion, "
            "       i.habitaciones, i.banos, i.m2, i.precio, i.admin_valor, "
            "       i.admin_incluida, i.propietario_telefono, i.activo, "
            "       i.fuente, i.creado_en, i.es_inmobiliaria, i.propietario_username, "
            "       i.descripcion, "
            "       COALESCE(i.gestionado_por_petra, FALSE) AS mandato_petra "
            "  FROM inmuebles_visitante i "
            "  JOIN conjuntos_visitante c ON c.id = i.conjunto_id "
            " WHERE i.id = %s", (iid,))
        cols = [d.name for d in cur.description]
        d = dict(zip(cols, cur.fetchone()))
        media = conn.execute(
            "SELECT id, tipo, url, created_at FROM qr.petra_conjunto_media "
            " WHERE inmueble_id = %s ORDER BY created_at DESC", (iid,)).fetchall()
    d["codigo_inmueble"] = _codigo_inmueble(iid)
    d["conjunto_codigo"] = d.pop("codigo")
    d["conjunto_nombre"] = d.pop("nombre")
    d["creado_en"] = d["creado_en"].isoformat() if d["creado_en"] else ""
    d["anunciante"] = _anunciante(d.pop("es_inmobiliaria"))
    d["media"] = [{"id": m[0], "tipo": m[1], "url": m[2],
                   "created_at": m[3].isoformat() if m[3] else ""} for m in media]
    d.update(_contrato_inmueble(iid))
    return d


def _contrato_inmueble(iid):
    """Contrato que Del Mar subió en el panel (R2): link firmado + fecha."""
    r = _panel(f"/inmuebles/{iid}/contrato", metodo="GET")
    out = {"contrato_url": None, "contrato_subido_en": None, "contrato_mime": None}
    if r.get("error"):
        out["contrato_error"] = r["error"]
        return out
    c = r.get("contrato")
    if isinstance(c, dict) and c.get("url"):
        out.update(contrato_url=c["url"], contrato_subido_en=c.get("subido"),
                   contrato_mime=c.get("mime"))
    return out


def _t_actualizar_inmueble(args):
    campos = args.get("campos") or {}
    if not isinstance(campos, dict) or not campos:
        return {"error": "falta campos"}
    set_parts, params = [], []
    for k, v in campos.items():
        clase = _CAMPOS_INMUEBLE.get(k)
        if not clase:
            return {"error": f"campo_invalido:{k}", "validos": sorted(_CAMPOS_INMUEBLE)}
        if k == "tipo" and v not in _TIPOS_INMUEBLE:
            return {"error": f"tipo_invalido:{v}", "validos": sorted(_TIPOS_INMUEBLE)}
        if k == "operacion" and v not in ("arriendo", "venta"):
            return {"error": "operacion_invalida", "validos": ["arriendo", "venta"]}
        if clase == "anunciante":
            v = str(v or "").strip().lower()
            if v not in _ANUNCIANTES:
                return {"error": f"anunciante_invalido:{v}", "validos": list(_ANUNCIANTES)}
            set_parts.append("es_inmobiliaria = %s")
            params.append(v == "inmobiliaria")
            continue
        if clase == "username":
            set_parts.append("propietario_username = %s")
            params.append(_username(v))
            continue
        if clase == "descripcion":
            try:
                params.append(_descripcion(v))
            except ValueError as e:
                return {"error": str(e)}
            set_parts.append("descripcion = %s")
            continue
        if clase == "int":
            try:
                v = _int_o_none(v, k)
            except ValueError as e:
                return {"error": str(e)}
        elif clase == "bool":
            v = None if v is None else bool(v)
        else:
            v = (str(v).strip() or None) if v is not None else None
        if k in ("tipo", "nro", "operacion", "precio", "activo") and v is None:
            return {"error": f"{k}_no_puede_ser_vacio"}
        set_parts.append(f"{k} = %s")
        params.append(v)
    with _db._conexion_directa(timeout=10) as conn:
        iid = _id_inmueble(conn, args.get("codigo_inmueble"))
        if not iid:
            return {"error": f"inmueble_no_encontrado:{args.get('codigo_inmueble')}"}
        conn.execute(f"UPDATE inmuebles_visitante SET {', '.join(set_parts)} "
                     "WHERE id = %s", (*params, iid))
        conn.commit()
    log.info("[mcp] actualizar_inmueble id=%s campos=%s", iid, sorted(campos))
    return {"ok": True, "codigo_inmueble": _codigo_inmueble(iid), "actualizado": campos}


def _t_desactivar_inmueble(args):
    return _t_actualizar_inmueble({"codigo_inmueble": args.get("codigo_inmueble"),
                                   "campos": {"activo": False}})


def _t_borrar_inmueble(args):
    if args.get("confirm") is not True:
        return {"error": "falta confirm=true (el borrado es definitivo; para "
                         "despublicar usar desactivar_inmueble)"}
    with _db._conexion_directa(timeout=10) as conn:
        iid = _id_inmueble(conn, args.get("codigo_inmueble"))
        if not iid:
            return {"error": f"inmueble_no_encontrado:{args.get('codigo_inmueble')}"}
        n = conn.execute(
            "SELECT (SELECT count(*) FROM qr.petra_conjunto_media WHERE inmueble_id = %s), "
            "       (SELECT count(*) FROM qr.visitante_contactos WHERE inmueble_id = %s), "
            "       (SELECT count(*) FROM qr.agente_incentivos WHERE inmueble_id = %s)",
            (iid, iid, iid)).fetchone()
        afectados = {"media_desligada": n[0], "interesados_borrados": n[1],
                     "incentivos_desligados": n[2]}
        if n[1] and not args.get("forzar"):
            return {"error": "tiene_interesados: se borrarían con el inmueble; "
                             "usar forzar=true o desactivar_inmueble",
                    "codigo_inmueble": _codigo_inmueble(iid), **afectados}
        conn.execute("UPDATE qr.petra_conjunto_media SET inmueble_id = NULL "
                     "WHERE inmueble_id = %s", (iid,))
        conn.execute("DELETE FROM inmuebles_visitante WHERE id = %s", (iid,))
        conn.commit()
    log.info("[mcp] borrar_inmueble id=%s %s", iid, afectados)
    return {"ok": True, "codigo_inmueble": _codigo_inmueble(iid), **afectados}


def _t_mover_inmueble(args):
    cod = (args.get("codigo_conjunto_nuevo") or "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        iid = _id_inmueble(conn, args.get("codigo_inmueble"))
        if not iid:
            return {"error": f"inmueble_no_encontrado:{args.get('codigo_inmueble')}"}
        c = conn.execute("SELECT id FROM conjuntos_visitante WHERE codigo = %s",
                         (cod,)).fetchone()
        if not c:
            return {"error": f"conjunto_no_encontrado:{cod}"}
        conn.execute("UPDATE inmuebles_visitante SET conjunto_id = %s WHERE id = %s",
                     (c[0], iid))
        media = conn.execute("UPDATE qr.petra_conjunto_media SET conjunto_id = %s "
                             "WHERE inmueble_id = %s", (c[0], iid)).rowcount
        inc = conn.execute("UPDATE qr.agente_incentivos SET conjunto_id = %s "
                           "WHERE inmueble_id = %s", (c[0], iid)).rowcount
        conn.commit()
    log.info("[mcp] mover_inmueble id=%s conjunto=%s", iid, cod)
    return {"ok": True, "codigo_inmueble": _codigo_inmueble(iid), "codigo_conjunto": cod,
            "media_movida": media, "incentivos_movidos": inc}


# ---------------------------------------------------------------------------
# Conjuntos nuevos
# ---------------------------------------------------------------------------

# Del 1001 al 1051 se asignan a mano; los automáticos arrancan acá.
_PRIMER_CODIGO_AUTO = 1052


def _t_crear_conjunto(args):
    nombre = (args.get("nombre") or "").strip()
    if not nombre:
        return {"error": "falta nombre"}
    cod = (args.get("codigo") or "").strip()
    extra = {k: ((args.get(k) or "").strip() or None)
             for k in ("ciudad", "barrio", "direccion", "ubicacion_maps", "notas")}
    with _db._conexion_directa(timeout=10) as conn:
        nuevo = None
        for _ in range(5):  # reintenta si otro proceso tomó el mismo código
            if cod:
                candidato = cod
            else:
                candidato = str(conn.execute(
                    "SELECT n FROM generate_series(%s, 99999) AS n "
                    " WHERE n::text NOT IN (SELECT codigo FROM conjuntos_visitante) "
                    " ORDER BY n LIMIT 1", (_PRIMER_CODIGO_AUTO,)).fetchone()[0])
            nuevo = conn.execute(
                "INSERT INTO conjuntos_visitante "
                "(codigo, nombre, ciudad, barrio, direccion, ubicacion_maps, notas) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (codigo) DO NOTHING RETURNING id",
                (candidato, nombre, extra["ciudad"], extra["barrio"],
                 extra["direccion"], extra["ubicacion_maps"], extra["notas"])).fetchone()
            if nuevo or cod:
                break
        if not nuevo:
            return {"error": f"codigo_ya_existe:{cod}" if cod else "sin_codigo_libre"}
        conn.commit()
    try:
        from app.petra_visitante.router import _conjunto_cache_bust
        _conjunto_cache_bust()
    except Exception:
        pass
    log.info("[mcp] crear_conjunto codigo=%s nombre=%s", candidato, nombre)
    return {"ok": True, "codigo": candidato, "conjunto_id": nuevo[0],
            "nombre": nombre, "qr_instalado": False, **extra}


# ---------------------------------------------------------------------------
# Incentivos y pagos a agentes (qr.agente_incentivos, migración 008)
# ---------------------------------------------------------------------------

_INCENTIVOS = {  # tipo -> valor por defecto (pesos)
    "libro_anuncios": 20000,
    "video_zonas_comunes": 50000,
    "instalacion_qr": 50000,
    "visita_inmueble": 50000,
    "referir_agente": 20000,
}


def _solo_digitos(tel):
    return "".join(ch for ch in str(tel or "") if ch.isdigit())


def _hoy_bogota():
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(hours=5)).date()


def _fecha(v, campo):
    from datetime import date
    if v in (None, ""):
        return None
    try:
        return date.fromisoformat(str(v).strip()[:10])
    except ValueError:
        raise ValueError(f"{campo}_invalida:{v}")


def _buscar_agente(conn, telefono):
    """(contacto_id, telefono_guardado) de la agente, aceptando el número con
    o sin 57 y con espacios/signos."""
    d = _solo_digitos(telefono)
    if not d:
        return None
    return conn.execute(
        "SELECT c.id, c.telefono FROM petra_contacto_roles r "
        "  JOIN petra_contactos c ON c.id = r.contacto_id "
        " WHERE r.rol = 'agente_petra' "
        "   AND regexp_replace(c.telefono, '[^0-9]', '', 'g') IN (%s, %s, %s) "
        " LIMIT 1", (d, "57" + d, d[2:] if d.startswith("57") else d)).fetchone()


def _t_registrar_incentivo(args):
    tipo = (args.get("tipo") or "").strip()
    if tipo not in _INCENTIVOS:
        return {"error": f"tipo_invalido:{tipo}", "validos": sorted(_INCENTIVOS)}
    try:
        fecha = _fecha(args.get("fecha"), "fecha") or _hoy_bogota()
        valor = _int_o_none(args.get("valor"), "valor")
    except ValueError as e:
        return {"error": str(e)}
    if valor is None:
        valor = _INCENTIVOS[tipo]
    cod_conj = (args.get("codigo_conjunto") or "").strip()
    cod_inm = (args.get("codigo_inmueble") or "").strip()
    referida = _solo_digitos(args.get("telefono_referida")) or None
    nota = (args.get("nota") or "").strip() or None
    periodo = fecha.replace(day=1) if tipo == "libro_anuncios" else None
    with _db._conexion_directa(timeout=10) as conn:
        agente = _buscar_agente(conn, args.get("telefono"))
        if not agente:
            return {"error": f"agente_no_encontrada:{args.get('telefono')}"}
        conjunto_id = inmueble_id = None
        if cod_inm:
            iid = _id_inmueble(conn, cod_inm)
            if not iid:
                return {"error": f"inmueble_no_encontrado:{cod_inm}"}
            inmueble_id = iid
            conjunto_id = conn.execute(
                "SELECT conjunto_id FROM inmuebles_visitante WHERE id = %s",
                (iid,)).fetchone()[0]
        if cod_conj:
            row = conn.execute("SELECT id FROM conjuntos_visitante WHERE codigo = %s",
                               (cod_conj,)).fetchone()
            if not row:
                return {"error": f"conjunto_no_encontrado:{cod_conj}"}
            conjunto_id = row[0]
        if tipo in ("libro_anuncios", "video_zonas_comunes", "instalacion_qr") and not conjunto_id:
            return {"error": "falta codigo_conjunto"}
        if tipo == "visita_inmueble" and not inmueble_id:
            return {"error": "falta codigo_inmueble"}
        if tipo == "referir_agente" and not referida:
            return {"error": "falta telefono_referida"}

        # Duplicados: libro (conjunto+mes) y referida son únicos siempre; el
        # resto se avisa y se puede forzar.
        if tipo == "libro_anuncios":
            dup = conn.execute(
                "SELECT id FROM qr.agente_incentivos WHERE tipo = %s AND anulado_en IS NULL "
                "   AND conjunto_id = %s AND periodo = %s", (tipo, conjunto_id, periodo)).fetchone()
        elif tipo == "referir_agente":
            dup = conn.execute(
                "SELECT id FROM qr.agente_incentivos WHERE tipo = %s AND anulado_en IS NULL "
                "   AND referida_telefono = %s", (tipo, referida)).fetchone()
        elif args.get("forzar"):
            dup = None
        elif tipo == "visita_inmueble":
            dup = conn.execute(
                "SELECT id FROM qr.agente_incentivos WHERE tipo = %s AND anulado_en IS NULL "
                "   AND inmueble_id = %s AND contacto_id = %s AND fecha = %s",
                (tipo, inmueble_id, agente[0], fecha)).fetchone()
        else:
            dup = conn.execute(
                "SELECT id FROM qr.agente_incentivos WHERE tipo = %s AND anulado_en IS NULL "
                "   AND conjunto_id = %s", (tipo, conjunto_id)).fetchone()
        if dup:
            return {"error": "ya_existe", "incentivo_id": dup[0]}

        nuevo = conn.execute(
            "INSERT INTO qr.agente_incentivos "
            "(contacto_id, telefono, tipo, conjunto_id, inmueble_id, "
            " referida_telefono, fecha, periodo, valor, nota) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (agente[0], agente[1], tipo, conjunto_id, inmueble_id, referida,
             fecha, periodo, valor, nota)).fetchone()
        conn.commit()
    log.info("[mcp] registrar_incentivo id=%s tipo=%s valor=%s", nuevo[0], tipo, valor)
    return {"ok": True, "incentivo_id": nuevo[0], "telefono": agente[1],
            "tipo": tipo, "valor": valor, "fecha": fecha.isoformat(),
            "periodo": periodo.isoformat() if periodo else None,
            "codigo_conjunto": cod_conj or None,
            "codigo_inmueble": _codigo_inmueble(inmueble_id) if inmueble_id else None,
            "telefono_referida": referida, "pagado": False}


def _t_marcar_incentivo_pagado(args):
    ids = list(args.get("incentivo_ids") or [])
    if args.get("incentivo_id") is not None:
        ids.append(args.get("incentivo_id"))
    try:
        ids = sorted({int(i) for i in ids})
    except (TypeError, ValueError):
        return {"error": "incentivo_id invalido"}
    if not ids:
        return {"error": "falta incentivo_id"}
    fp = args.get("fecha_pago")
    try:
        fecha_pago = None if fp == "" else (_fecha(fp, "fecha_pago") or _hoy_bogota())
    except ValueError as e:
        return {"error": str(e)}
    with _db._conexion_directa(timeout=10) as conn:
        rows = conn.execute(
            "UPDATE qr.agente_incentivos SET pagado_en = %s WHERE id = ANY(%s) "
            "   AND anulado_en IS NULL RETURNING id, valor", (fecha_pago, ids)).fetchall()
        conn.commit()
    hechos = sorted(r[0] for r in rows)
    out = {"ok": bool(hechos), "actualizados": hechos,
           "valor_total": sum(r[1] for r in rows),
           "fecha_pago": fecha_pago.isoformat() if fecha_pago else None}
    faltan = [i for i in ids if i not in hechos]
    if faltan:
        out["no_encontrados_o_anulados"] = faltan
    return out


def _t_listar_incentivos(args):
    where, params = [], []
    try:
        desde = _fecha(args.get("desde"), "desde")
        hasta = _fecha(args.get("hasta"), "hasta")
    except ValueError as e:
        return {"error": str(e)}
    with _db._conexion_directa(timeout=10) as conn:
        if args.get("telefono"):
            agente = _buscar_agente(conn, args.get("telefono"))
            d = _solo_digitos(args.get("telefono"))
            where.append("(i.contacto_id = %s OR regexp_replace(i.telefono, '[^0-9]', '', 'g') IN (%s, %s))")
            params += [agente[0] if agente else None, d, "57" + d]
        if args.get("pagado") is not None:
            where.append("i.pagado_en IS NOT NULL" if args.get("pagado") else "i.pagado_en IS NULL")
        if desde:
            where.append("i.fecha >= %s")
            params.append(desde)
        if hasta:
            where.append("i.fecha <= %s")
            params.append(hasta)
        if args.get("codigo_conjunto"):
            where.append("cv.codigo = %s")
            params.append(str(args.get("codigo_conjunto")).strip())
        if args.get("tipo"):
            where.append("i.tipo = %s")
            params.append(str(args.get("tipo")).strip())
        if not args.get("incluir_anulados"):
            where.append("i.anulado_en IS NULL")
        rows = conn.execute(
            "SELECT i.id, i.telefono, c.nombre, i.tipo, cv.codigo, i.inmueble_id, "
            "       i.referida_telefono, i.fecha, i.periodo, i.valor, i.nota, i.pagado_en, "
            "       i.anulado_en, i.anulado_motivo "
            "  FROM qr.agente_incentivos i "
            "  LEFT JOIN petra_contactos c ON c.id = i.contacto_id "
            "  LEFT JOIN conjuntos_visitante cv ON cv.id = i.conjunto_id "
            + (" WHERE " + " AND ".join(where) if where else "") +
            " ORDER BY i.fecha DESC, i.id DESC LIMIT 1000", tuple(params)).fetchall()
    items, por_agente = [], {}
    for r in rows:
        items.append({
            "id": r[0], "telefono": r[1], "nombre": r[2], "tipo": r[3],
            "codigo_conjunto": r[4],
            "codigo_inmueble": _codigo_inmueble(r[5]) if r[5] else None,
            "telefono_referida": r[6], "fecha": r[7].isoformat(),
            "periodo": r[8].isoformat() if r[8] else None, "valor": r[9],
            "nota": r[10], "pagado": r[11] is not None,
            "pagado_en": r[11].isoformat() if r[11] else None,
        })
        if r[12]:
            items[-1].update(anulado=True, anulado_en=r[12].isoformat(),
                             anulado_motivo=r[13])
            continue  # los anulados no suman
        a = por_agente.setdefault(r[1], {"telefono": r[1], "nombre": r[2],
                                          "total": 0, "pagado": 0, "pendiente": 0,
                                          "cantidad": 0})
        a["cantidad"] += 1
        a["total"] += r[9]
        a["pagado" if r[11] is not None else "pendiente"] += r[9]
    totales = sorted(por_agente.values(), key=lambda a: -a["pendiente"])
    return {"count": len(items), "incentivos": items, "por_agente": totales,
            "total_pendiente": sum(a["pendiente"] for a in totales),
            "total_pagado": sum(a["pagado"] for a in totales)}


def _t_actualizar_incentivo(args):
    try:
        iid = int(args.get("incentivo_id") or 0)
        valor = _int_o_none(args.get("valor"), "valor")
    except (TypeError, ValueError) as e:
        return {"error": str(e) or "incentivo_id invalido"}
    nota = args.get("nota")
    if valor is None and nota is None:
        return {"error": "nada_que_cambiar: pasá valor o nota"}
    sets, params = [], []
    if valor is not None:
        sets.append("valor = %s")
        params.append(valor)
    if nota is not None:
        sets.append("nota = %s")
        params.append(str(nota).strip() or None)
    with _db._conexion_directa(timeout=10) as conn:
        r = conn.execute(f"UPDATE qr.agente_incentivos SET {', '.join(sets)} WHERE id = %s "
                         "RETURNING id, valor, nota, anulado_en", (*params, iid)).fetchone()
        conn.commit()
    if not r:
        return {"error": f"incentivo_no_encontrado:{iid}"}
    log.info("[mcp] actualizar_incentivo id=%s", iid)
    return {"ok": True, "incentivo_id": r[0], "valor": r[1], "nota": r[2],
            "anulado": r[3] is not None}


def _t_anular_incentivo(args):
    try:
        iid = int(args.get("incentivo_id") or 0)
    except (TypeError, ValueError):
        return {"error": "incentivo_id invalido"}
    motivo = (args.get("motivo") or "").strip()
    with _db._conexion_directa(timeout=10) as conn:
        if args.get("deshacer"):
            try:
                r = conn.execute(
                    "UPDATE qr.agente_incentivos SET anulado_en = NULL, anulado_motivo = NULL "
                    "WHERE id = %s RETURNING id", (iid,)).fetchone()
            except psycopg.errors.UniqueViolation:
                return {"error": "ya_hay_otro_vigente_igual"}
        else:
            if not motivo:
                return {"error": "falta motivo"}
            r = conn.execute(
                "UPDATE qr.agente_incentivos SET anulado_en = NOW(), anulado_motivo = %s "
                "WHERE id = %s RETURNING id", (motivo, iid)).fetchone()
        conn.commit()
    if not r:
        return {"error": f"incentivo_no_encontrado:{iid}"}
    log.info("[mcp] anular_incentivo id=%s deshacer=%s", iid, bool(args.get("deshacer")))
    return {"ok": True, "incentivo_id": iid, "anulado": not args.get("deshacer"),
            "motivo": None if args.get("deshacer") else motivo}

# ---------------------------------------------------------------------------
# Bandeja de videos del panel (/interno/v1/videos/* de petra-panel)
# ---------------------------------------------------------------------------

def _panel(ruta, datos=None, metodo="POST"):
    """Llama la API interna del panel. Errores → {"error": ...} (no excepción)."""
    from app import interno
    try:
        return interno.llamar("panel", ruta, datos, metodo=metodo, origen="qr-mcp")
    except interno.ErrorInterno as e:
        out = {"error": str(e)}
        if e.status:
            out["status"] = e.status
        if isinstance(e.cuerpo, dict):
            out["detalle"] = e.cuerpo
        return out


_ID_BANDEJA = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _id_bandeja(valor):
    """id de la bandeja del panel (texto, ej. '20261220214346-68894c').
    Solo letras, números, '-' y '_': va dentro de la ruta. None si no sirve."""
    v = str(valor).strip() if valor is not None else ""
    return v if _ID_BANDEJA.match(v) else None


def _con_indices(item):
    """feedback del panel → [{indice, texto, tipo, visible, creado_en}]."""
    if isinstance(item, dict) and isinstance(item.get("feedback"), list):
        item["feedback"] = [
            {"indice": i, "texto": f.get("texto"), "tipo": f.get("tipo"),
             "visible": bool(f.get("visible")),
             "creado_en": f.get("creado_en") or f.get("creado")}
            for i, f in enumerate(item["feedback"]) if isinstance(f, dict)]
    return item


def _t_bandeja_pendientes(args):
    r = _panel("/videos/pendientes", metodo="GET")
    for v in r.get("pendientes") or []:
        _con_indices(v)
    return r


def _t_guia_agentes(args):
    r = _panel("/videos/instrucciones", metodo="GET")
    if r.get("error"):
        return r
    return {"materiales": [
        {"tipo": i.get("tipo"), "tipo_lbl": i.get("tipo_lbl"), "texto": i.get("texto"),
         "items": i.get("items") or [], "de_fabrica": bool(i.get("de_fabrica")),
         "cambiado": i.get("cambiado") or None}
        for i in r.get("instrucciones") or [] if isinstance(i, dict)]}


def _t_bandeja_feedback_leer(args):
    vid = _id_bandeja(args.get("id"))
    if not vid:
        return {"error": "falta id"}
    r = _panel(f"/videos/{vid}", metodo="GET")
    return r if r.get("error") else _con_indices(r)


def _t_bandeja_archivo(args):
    vid = _id_bandeja(args.get("id"))
    if not vid:
        return {"error": "falta id"}
    return _panel(f"/videos/{vid}/archivo", metodo="GET")


def _t_bandeja_feedback(args):
    vid = _id_bandeja(args.get("id"))
    texto = (args.get("texto") or "").strip()
    if not vid or not texto:
        return {"error": "faltan id y texto"}
    datos = {"texto": texto, "visible": args.get("visible") is True}
    if (args.get("tipo") or "").strip():
        datos["tipo"] = args["tipo"].strip()
    return _panel(f"/videos/{vid}/feedback", datos)


def _t_bandeja_feedback_cambiar(args):
    vid = _id_bandeja(args.get("id"))
    try:
        indice = int(args.get("indice"))
    except (TypeError, ValueError):
        indice = None
    if not vid or indice is None or indice < 0:
        return {"error": "faltan id e indice"}
    datos = {}
    if isinstance(args.get("visible"), bool):
        datos["visible"] = args["visible"]
    if (args.get("texto") or "").strip():
        datos["texto"] = args["texto"].strip()
    if not datos:
        return {"error": "mandar visible y/o texto"}
    return _panel(f"/videos/{vid}/feedback/{indice}", datos)


def _t_bandeja_estado(args):
    vid = _id_bandeja(args.get("id"))
    estado = (args.get("estado") or "").strip()
    if not vid or estado not in ("revisado", "recibido"):
        return {"error": "faltan id y estado (revisado | recibido)"}
    return _panel(f"/videos/{vid}/estado", {"estado": estado})


# ---------------------------------------------------------------------------
# Productora: métricas de videos y pauta (/interno/v1/productora/* de petra-panel)
# El panel guarda y valida; nunca se aprueba desde aquí. Toda consulta va por
# una marca (SP | INM).
# ---------------------------------------------------------------------------

_MARCAS = ("SP", "INM")


def _marca(args, obligatoria=True):
    m = str(args.get("marca") or "").strip().upper()
    if m in _MARCAS:
        return m
    return None if not obligatoria and not m else False


def _query(**kw):
    from urllib.parse import urlencode
    q = {k: v for k, v in kw.items() if v not in (None, "")}
    return ("?" + urlencode(q)) if q else ""


def _t_metricas_guardar(args):
    filas = args.get("filas")
    if not isinstance(filas, list) or not filas:
        return {"error": "filas debe ser una lista con al menos una fila"}
    if len(filas) > 200:
        return {"error": "máximo 200 filas por llamada"}
    return _panel("/productora/metricas", {"filas": filas})


def _t_metricas_leer(args):
    m = _marca(args)
    if not m:
        return {"error": "marca debe ser SP o INM"}
    return _panel("/productora/metricas" + _query(marca=m, desde=args.get("desde"),
                                                  hasta=args.get("hasta"), red=args.get("red")),
                  metodo="GET")


def _t_pauta_candidatos(args):
    m = _marca(args)
    if not m:
        return {"error": "marca debe ser SP o INM"}
    return _panel("/productora/candidatos" + _query(marca=m), metodo="GET")


def _t_pauta_proponer(args):
    m = _marca(args)
    if not m:
        return {"error": "marca debe ser SP o INM"}
    datos = {k: args.get(k) for k in ("red", "id_publicacion", "presupuesto_dia", "dias", "notas")}
    return _panel("/productora/pauta", {"marca": m, **datos})


def _t_pauta_pendientes(args):
    m = _marca(args, obligatoria=False)
    if m is False:
        return {"error": "marca debe ser SP o INM"}
    return _panel("/productora/pauta/pendientes" + _query(marca=m), metodo="GET")


def _t_pauta_actualizar(args):
    try:
        sid = int(args.get("id"))
    except (TypeError, ValueError):
        sid = 0
    estado = str(args.get("estado") or "").strip().lower()
    if sid <= 0:
        return {"error": "falta id"}
    if estado == "aprobada":
        return {"error": "solo Fabricio aprueba, desde el panel («Activar»)"}
    if estado not in ("activa", "pausada", "terminada"):
        return {"error": "estado debe ser activa, pausada o terminada"}
    m = _marca(args, obligatoria=False)
    if m is False:
        return {"error": "marca debe ser SP o INM"}
    datos = {"estado": estado}
    for k in ("id_campana", "notas"):
        if args.get(k) not in (None, ""):
            datos[k] = str(args[k])
    if m:
        datos["marca"] = m
    return _panel(f"/productora/pauta/{sid}", datos)


def _id_pieza(args):
    try:
        pid = int(args.get("pieza_id"))
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def _t_piezas_listar(args):
    m = _marca(args, obligatoria=False)
    if m is False:
        return {"error": "marca debe ser SP o INM"}
    return _panel("/productora/piezas" + _query(marca=m, etapa=args.get("etapa"),
                                                agente=args.get("agente"),
                                                estado=args.get("estado")), metodo="GET")


def _t_pieza_crear(args):
    m = _marca(args)
    if not m:
        return {"error": "marca debe ser SP o INM"}
    datos = {k: args.get(k) for k in ("tipo", "publico", "titulo", "codigo_inmueble", "nota",
                                      "origen", "agente")}
    return _panel("/productora/piezas", {"marca": m, **{k: v for k, v in datos.items()
                                                        if v not in (None, "")}})


def _t_pieza_avanzar(args):
    pid = _id_pieza(args)
    if not pid:
        return {"error": "falta pieza_id"}
    if str(args.get("etapa_nueva") or "").strip().lower() == "revision":
        return {"error": "a revisión la manda el sistema al salir de editar; no se pide"}
    datos = {k: args.get(k) for k in ("etapa_nueva", "agente", "nota", "enlace", "red",
                                      "id_publicacion")}
    return _panel(f"/productora/piezas/{pid}/avanzar",
                  {k: v for k, v in datos.items() if v not in (None, "")})


def _t_pieza_bloquear(args):
    pid = _id_pieza(args)
    if not pid:
        return {"error": "falta pieza_id"}
    if not str(args.get("motivo") or "").strip():
        return {"error": "falta motivo"}
    return _panel(f"/productora/piezas/{pid}/bloqueo",
                  {"bloqueado": True, "motivo": str(args["motivo"]),
                   "agente": args.get("agente") or "agente"})


def _t_pieza_desbloquear(args):
    pid = _id_pieza(args)
    if not pid:
        return {"error": "falta pieza_id"}
    return _panel(f"/productora/piezas/{pid}/bloqueo",
                  {"bloqueado": False, "agente": args.get("agente") or "agente"})


def _t_pieza_historia(args):
    pid = _id_pieza(args)
    if not pid:
        return {"error": "falta pieza_id"}
    return _panel(f"/productora/piezas/{pid}", metodo="GET")


def _t_revisiones_leer(args):
    m = _marca(args, obligatoria=False)
    if m is False:
        return {"error": "marca debe ser SP o INM"}
    pid = _id_pieza(args) if args.get("pieza_id") not in (None, "") else None
    return _panel("/productora/revisiones" + _query(pieza_id=pid, agente=args.get("agente"),
                                                    marca=m), metodo="GET")


def _t_reglas_estilo_leer(args):
    m = _marca(args)
    if not m:
        return {"error": "marca debe ser SP o INM"}
    return _panel("/productora/reglas" + _query(marca=m), metodo="GET")


def _t_agentes_confianza_leer(args):
    m = _marca(args, obligatoria=False)
    if m is False:
        return {"error": "marca debe ser SP o INM"}
    return _panel("/productora/confianza" + _query(marca=m), metodo="GET")


def url_r2(bandeja_id):
    """URL pública con la que el bot sirve un archivo de R2 (ver server.py)."""
    from app import media_inm
    return f"{media_inm.base_publica()}/inm-r2/{bandeja_id}"


def _media_desde_r2(bandeja_id, r2_clave, conjunto_id, inmueble_id, cod_conj,
                    cod_inm, tipo, nota):
    """Registra en qr.petra_conjunto_media un archivo que vive en R2 (bandeja
    del panel). No lo copia a petra-inm: la url es /inm-r2/<id>."""
    vid = _id_bandeja(bandeja_id)
    if not vid:
        return {"error": "bandeja_id invalido"}
    info = _panel(f"/videos/{vid}", metodo="GET")
    if info.get("error"):
        return info
    clave = (info.get("r2_clave") or "").strip()
    if not clave:
        return {"error": "la bandeja no tiene r2_clave (¿no terminó de subir?)",
                "bandeja_id": vid}
    if r2_clave and r2_clave != clave:
        return {"error": "r2_clave_no_coincide", "bandeja_id": vid}
    url = url_r2(vid)
    mime = (info.get("mime") or "").split(";")[0].strip().lower() or None
    try:
        tam = int(info["tamano"]) if info.get("tamano") is not None else None
    except (TypeError, ValueError):
        tam = None
    with _db._conexion_directa(timeout=10) as conn:
        media_id = conn.execute(
            "INSERT INTO qr.petra_conjunto_media "
            "  (conjunto_id, inmueble_id, tipo, url, mime, tamano_bytes, "
            "   nota, source_url, subido_por) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            (conjunto_id, inmueble_id, tipo, url, mime, tam, nota or None,
             f"r2:{clave}"[:1024], "delmar_via_mcp")).fetchone()[0]
        conn.commit()
    log.info("[mcp] agregar_media r2 bandeja=%s conjunto=%s media=%s", vid, cod_conj, media_id)
    return {"ok": True, "id": media_id, "url_guardada": url, "tipo": tipo,
            "codigo_conjunto": cod_conj, "codigo_inmueble": cod_inm or None,
            "mime": mime, "tamano_bytes": tam, "origen": "r2", "bandeja_id": vid}


_TOOL_FNS = {
    "listar_listos_inm": _t_listar_listos_inm,
    "listar_agentes": _t_listar_agentes,
    "ficha_agente": _t_ficha_agente,
    "cambiar_estado_agente": _t_cambiar_estado_agente,
    "crear_agente": _t_crear_agente,
    "listar_conjuntos": _t_listar_conjuntos,
    "asignar_codigo": _t_asignar_codigo,
    "ajustar_fecha_envio_codigo": _t_ajustar_fecha_envio_codigo,
    "quitar_codigo": _t_quitar_codigo,
    "actualizar_agente": _t_actualizar_agente,
    "actualizar_conjunto": _t_actualizar_conjunto,
    "ficha_conjunto": _t_ficha_conjunto,
    "agregar_media": _t_agregar_media,
    "listar_media_conjunto": _t_listar_media_conjunto,
    "estado_media": _t_estado_media,
    "actualizar_media_tipo": _t_actualizar_media_tipo,
    "cambiar_telefono_agente": _t_cambiar_telefono_agente,
    "eliminar_agente": _t_eliminar_agente,
    "crear_inmueble": _t_crear_inmueble,
    "listar_inmuebles": _t_listar_inmuebles,
    "ficha_inmueble": _t_ficha_inmueble,
    "actualizar_inmueble": _t_actualizar_inmueble,
    "desactivar_inmueble": _t_desactivar_inmueble,
    "crear_conjunto": _t_crear_conjunto,
    "registrar_incentivo": _t_registrar_incentivo,
    "marcar_incentivo_pagado": _t_marcar_incentivo_pagado,
    "listar_incentivos": _t_listar_incentivos,
    "actualizar_incentivo": _t_actualizar_incentivo,
    "anular_incentivo": _t_anular_incentivo,
    "borrar_media": _t_borrar_media,
    "mover_media": _t_mover_media,
    "borrar_inmueble": _t_borrar_inmueble,
    "eliminar_conjunto": _t_eliminar_conjunto,
    "mover_inmueble": _t_mover_inmueble,
    "bandeja_pendientes": _t_bandeja_pendientes,
    "bandeja_archivo": _t_bandeja_archivo,
    "bandeja_feedback": _t_bandeja_feedback,
    "bandeja_feedback_leer": _t_bandeja_feedback_leer,
    "guia_agentes": _t_guia_agentes,
    "bandeja_feedback_cambiar": _t_bandeja_feedback_cambiar,
    "bandeja_estado": _t_bandeja_estado,
    "metricas_guardar": _t_metricas_guardar,
    "metricas_leer": _t_metricas_leer,
    "pauta_candidatos": _t_pauta_candidatos,
    "pauta_proponer": _t_pauta_proponer,
    "pauta_pendientes": _t_pauta_pendientes,
    "pauta_actualizar": _t_pauta_actualizar,
    "piezas_listar": _t_piezas_listar,
    "pieza_crear": _t_pieza_crear,
    "pieza_avanzar": _t_pieza_avanzar,
    "pieza_bloquear": _t_pieza_bloquear,
    "pieza_desbloquear": _t_pieza_desbloquear,
    "pieza_historia": _t_pieza_historia,
    "revisiones_leer": _t_revisiones_leer,
    "reglas_estilo_leer": _t_reglas_estilo_leer,
    "agentes_confianza_leer": _t_agentes_confianza_leer,
}


# ---------------------------------------------------------------------------
# JSON-RPC handler (MCP Streamable HTTP transport)
# ---------------------------------------------------------------------------

def _rpc_result(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id, code, message, data=None):
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _dispatch(body):
    """Procesa un solo JSON-RPC request. Devuelve dict de respuesta."""
    req_id = body.get("id")
    method = body.get("method") or ""
    params = body.get("params") or {}

    if method == "initialize":
        log.info("[mcp] initialize cliente=%s version=%s",
                 (params.get("clientInfo") or {}).get("name"),
                 params.get("protocolVersion"))
        return _rpc_result(req_id, {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "petra-mcp", "version": "0.1.0"},
        })

    if method == "notifications/initialized":
        return None  # notification — no response

    if method == "tools/list":
        return _rpc_result(req_id, {"tools": _TOOLS})

    if method == "tools/call":
        name = params.get("name") or ""
        args = params.get("arguments") or {}
        fn = _TOOL_FNS.get(name)
        if not fn:
            return _rpc_error(req_id, -32601, f"Tool no encontrada: {name}")
        try:
            result = fn(args)
        except Exception as e:
            log.exception("[mcp] tool %s fallo", name)
            return _rpc_error(req_id, -32000, f"Error ejecutando tool: {type(e).__name__}: {e}")
        return _rpc_result(req_id, {
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, default=str)}],
            "isError": False,
        })

    if method == "ping":
        return _rpc_result(req_id, {})

    return _rpc_error(req_id, -32601, f"Método no soportado: {method}")


@petra_mcp_bp.route("/mcp", methods=["POST", "GET", "DELETE"])
def mcp_endpoint():
    if not _check_api_key():
        return jsonify({"error": "unauthorized"}), 401

    if request.method == "GET":
        # Streamable HTTP: si el server no ofrece stream SSE por GET, la spec
        # pide 405. Un 200 vacío hace que algunos clientes den la conexión
        # por caída.
        return Response("", status=405, headers={"Allow": "POST, DELETE"})

    if request.method == "DELETE":
        # Termina sesión; no mantenemos state.
        return "", 204

    # POST: puede ser un request o batch.
    body = request.get_json(silent=True)
    if body is None:
        return jsonify({"jsonrpc": "2.0", "id": None,
                        "error": {"code": -32700, "message": "Parse error"}}), 400

    if isinstance(body, list):
        responses = [r for r in (_dispatch(b) for b in body) if r is not None]
        return jsonify(responses) if responses else ("", 202)

    resp = _dispatch(body)
    if resp is None:
        return "", 202
    return jsonify(resp)
