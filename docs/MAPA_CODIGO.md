# Mapa del código — petra-inmuebles (bot QR)

Leído completo el 15 dic 2026 (HEAD `ff4eeee`). Sin secretos: solo nombres de variables.
Complementa `CLAUDE.md` (reglas) y `docs/HANDOFF.md` (estado y flujo de PR).

## 1. Servidor en Render

`petra-inmuebles-prod` (`srv-daraa5ad0e5s73dvng6g`), plan 0.5 CPU / 512 MB, 1 instancia, Virginia.
- Start: `gunicorn -w 1 --threads 16 --timeout 120 -b 0.0.0.0:$PORT app.server:app` (un proceso, 16 hilos:
  los locks y cachés en memoria valen solo dentro de él).
- Build: `pip install -r requirements.txt && playwright install chromium` (Chromium ya no se usa).
- Pre-deploy: `python -m app.migraciones --predeploy`. Disco 1 GB en `/var/data/media` (spools y media).
- Auto-deploy desde `main` cuando pasa CI. Build filters ignoran `docs/**`, `tests/**`, `scripts/**`,
  `.github/**`, `CLAUDE.md`, `README.md`, `render.yaml`, etc. (lista en `docs/render-filtros.json`).
- `render.yaml` está obsoleto (habla de `massi-db`); la config real está en el dashboard.
- Logs: APScheduler escribe una línea por job cada minuto; filtrar por texto (`*rror*`, `[schema.sql]`).

DB `petra-db-prod` (`dpg-db037s7avr4c73dvp26g-a`): ~47 MB, migraciones 001–028.

## 2. Entrada de un mensaje de WhatsApp

`POST /webhook` (`app/server.py:306`, Meta directo; Kapso NO entra aquí, va a petra-propietarios):
1. No valida `X-Hub-Signature-256`. Manda "escribiendo…" y guarda el JSON en `WEBHOOK_SPOOL/inline/`.
2. Un hilo por webhook corre `webhook_worker._invocar_logica`; responde 200 siempre.
3. Si el `phone_number_id` es del piloto (`WA_PILOT_PHONE_IDS`) → `_procesar_webhook_petra` (`webhook_worker.py:~585`):
   statuses → nombre/username → log IN → opt-out → media (`_procesar_media_in`, foto del QR) →
   **visitante** (`petra_visitante.es_visitante`) → **agentes** (`petra_agents.handle_message`, si `USE_MULTI_AGENT`) →
   **router legacy** (`petra_router.handle_inbound`) → si algo revienta, `_bot_fallback_y_alertar`.
4. Si no es del piloto: solo log (Massi eliminado).
5. Al arrancar, `drain_and_process_spool` reprocesa lo que quedó en disco (sin dedup por wamid).

Restos sin uso: `webhook_worker.encolar`, `qr.webhook_queue` + dispatcher que consulta la DB cada 1 s,
cron `webhook_queue_health`.

## 3. Módulos

| Módulo | Qué hace |
|---|---|
| `server.py` | Entry point. Importarlo arranca scheduler y dispatcher (ojo en tests/scripts). Rutas `/`, `/webhook`, `/petra-media`, `/inm-media`, `/privacidad`, `/petra/health_full`, `/petra/admin/reset_contacto` |
| `webhook_worker.py` | Spool, ruteo de entrada, media IN, statuses, llamadas, opt-out |
| `scheduler.py` | ~20 crons (sección 5) |
| `petra_wa.py` (común) | Cliente vivo de WhatsApp (piloto): `send_text/buttons/list/flow/cta_url/image/video`. Whitelist, captura del simulador, log OUT |
| `whatsapp.py` | Cliente legacy (`META_*`). Vivo solo: `send_text`, `descargar_media`. El resto (crédito Massi) muerto |
| `petra_visitante/` | Flujo del QR para visitantes (sección 4) + API interna de conjuntos/inmuebles |
| `petra_agents/` | Bot de agentes de campo (sección 4) |
| `petra_mcp.py` | Servidor MCP «Petra Agentes» en `/mcp` (sección 6) |
| `bot_petra/interno*.py` | API `/interno/v1/*` para el panel (Bearer `PETRA_INTERNO_TOKEN`) |
| `petra_router.py` | Router legacy (menú, publicar en `petra_inmuebles`, ver inventario). Red de seguridad |
| `petra_core.py` | Dominio legacy: oportunidades, casos, visitas, contratos, comisiones, pagos, auditoría |
| `petra_match.py` | Match inmueble↔búsqueda, cola de salida `qr.petra_outbound_queue`, remarketing |
| `petra.py` | REST `/petra/edificios|contactos|inmuebles` (token `X-Tools-Token`) |
| `tools.py` | `/tools/*` del agente ElevenLabs/Massi. Casi todo legado |
| `media_inm.py` / `media_video.py` | Media INM en repo privado `petra-inm`; corte de videos >20 MB con ffmpeg sin recomprimir |
| `db.py` (común) | Pool, `_preparar` (schema + migraciones + permisos), `log_mensaje` con spool, `tabla_real/tabla_mensajes/tabla_meta`. Desde la línea ~510 casi todo es legado Massi muerto |
| `interno.py`, `observabilidad.py`, `kapso_config.py`, `panel/flags.py` (comunes) | Cliente/servidor interno, request-id + Sentry, config Kapso, flags DB con caché 30 s |
| `evals/` | Harness viejo por tool-call (no corre en CI) |
| `evals_e2e/` | El check `evals` que bloquea merge (sección 7) |
| `bot_anunciantes/`, `bot_interesados/`, `bot_verificador/` | Stubs vacíos |
| `scripts/`, `extension/`, `actor/`, `flows/`, `.env.example`, `README.md` | Legado roto o muerto |

## 4. Bots

**Visitante QR** (`petra_visitante/router.py`). Estado en `petra_contactos.meta` (`visitante_estado`,
`visitante_conjunto_id`, carritos…). `es_visitante` (L210): «soy agente» → no; `Cod:` o `like` (=1001) → sí;
estado visitante guardado → sí; agente con estado → no; saludo → sí. Inactividad >300 s cierra sesión.
Lista de inmuebles según env: `PETRA_INMUEBLES_CARDS` (tarjetas), `PETRA_FLOW_INMUEBLES_ID` (Flow),
o carrito nativo. Leads a `qr.petra_interesados_qr` y `qr.visitante_contactos`.

**Agentes** (`petra_agents/`). Estado en `petra_contacto_roles.metadata` (rol `agente_petra`, clave `estado_agente`).
`router.handle_message` → dedup → lock por teléfono → sesión (`petra_sesion_chat`, 60 min) →
`flow_onboarding_agente.handle` (3.600 líneas). Con `PETRA_V3=1`:
`recolectando` (inscripcion_v3) → `inscrito` → `esperando_capacitacion_dia1`/`en_capacitacion` (capacitacion_v3, 14 videos)
→ `autorizacion_pendiente`/`_rechazada` (autorizacion_v3) → `kit_pendiente`/`kit_enviado` (kit_v3) →
`activa` (al llegar la foto del QR; tool-calling `tools_activa` si `PETRA_TOOLCALLING_ACTIVA`).
Textos editables en `petra_textos` (`textos.t()`), nudges en `petra_nudges`, FAQ con LLM (`agente_faq`).
Modelos: `PETRA_TOOLCALLING_MODEL`, `PETRA_ORCH_MODEL`, `PETRA_FAQ_MODEL` (default haiku).
`petra_core` tiene otros estados de agente (lead/inscrito/certificado/operativo): son legacy.

## 5. Crons (`scheduler.py`, zona Bogotá; no corren con `MODO_STAGING=1`)

Cada 1 min cerrar sesiones; 2 min cola tool-calling y mejora búsqueda; 5 min reintentos integración,
citas, alertas de métricas; 10 min spool de mensajes; 15 min escalar casos; 30 min recordatorios de visitas
y autoenvío de kit; cada hora (:15) nudges; 4 h recordatorios automáticos; 6 h control de calidad;
diarios: 8:00 briefing Valentina, 10:00 nudge autorizaciones, 10:30 seguimiento buscador, 11:00 capacitación;
viernes 9:00 disponibilidad a propietarios; día 1 pagos de arriendo.
Horarios de `viernes_disponible` y `buscador_followup` se pueden cambiar desde `petra_disparadores`.

## 6. MCP «Petra Agentes» (`/mcp`, `PETRA_MCP_KEY` por Bearer o `?key=`)

JSON-RPC sin estado. Errores de negocio salen como `{"error":…}` con `isError:false`.
Tools: agentes (`listar/ficha/crear/actualizar/cambiar_estado/cambiar_telefono/eliminar_agente`,
`asignar/quitar_codigo`, `ajustar_fecha_envio_codigo`), conjuntos (`listar/crear/actualizar/ficha/eliminar_conjunto`,
`listar_listos_inm`; `listo_inm=true` exige barrio, ciudad y dirección), inmuebles (`crear/listar/ficha/actualizar/
desactivar/borrar/mover_inmueble`), media (`agregar_media` ≤200 MB, >20 MB se parte en hilo → `estado_media`;
`listar/actualizar_tipo/borrar/mover_media`), incentivos (`registrar/listar/actualizar/anular_incentivo`,
`marcar_incentivo_pagado`).
Ojo: `eliminar_agente` borra el contacto entero (todos sus roles), y acepta `confirm:"false"` como sí.

## 7. CI

- Requerido: job `evals` de `.github/workflows/evals-e2e.yml` (Postgres 15, migraciones, `seed_ci.sql`,
  9 goldens de visitante, `--check-regression` contra `known_failures.json`). Tiene filtro de `paths`:
  un PR que no toque `app/`, `tests/`, `docs/`, `.github/workflows/`, `requirements.txt`, `.importlinter`
  o `CLAUDE.md` no lo dispara y el merge queda esperando.
- `pytest.yml` (no requerido): `pytest tests/` + import-linter. Sin tests para `petra_router/core/match/petra.py`.
- Los demás workflows son legado Massi; `run-scraper-direct` y `monitor-actor` tienen cron y pegan a rutas que no existen.
- Nunca correr los tests con la `DATABASE_URL` de prod (hacen DROP/DELETE).

## 8. Problemas encontrados (15 dic 2026, sin arreglar)

Verificados en prod:
1. **`app/petra_orchestrator.py` no existe pero se importa** (`petra_agents/router.py:105`, `_base.py:30-52`).
   ImportError en logs (13 dic). Las respuestas libres con LLM de agentes caen a «Un asesor te contacta pronto».
2. **`qr.petra_outbound_queue` nunca se drena**: 31 nudges de autorización «pendiente» desde el 23 oct.
   Solo la vacían `POST /petra/outbound/drain` o `/petra/cron/tick`, que nadie llama.
3. **Rutas `/petra/*` de `petra_core.py` sin autenticación** (L468-1532): listan y modifican oportunidades,
   agentes, casos, visitas, con teléfonos.
4. `petra_core.py:610`: si falta `WA_PILOT_NUMERO_E164`, usa el número del bot principal (573001278631).

Leídos en código, por confirmar:
- `db.marcar_requiere_humano` y `db.esta_bloqueado` usan la tabla inexistente `contactos`: el escalado a humano
  no queda registrado. Otras ~26 funciones de `db.py` sobre `contactos` están muertas.
- `toolcalling_queue.encolar` usa `INTERVAL '%s minutes'` con parámetro (probable error con psycopg3).
- Atajo de prueba «aviso» en `flow_onboarding_agente.py:2281` no está limitado a un teléfono.
- `autorizacion_rechazada` falta en `router.ESTADOS_FLOW_PYTHON`.
- `GET /petra/admin/reset_contacto` y `/petra/health_full` quedan abiertos si falta `PETRA_LLM_TOKEN`.
- `evals_e2e`: un golden que lanza excepción no cuenta como fallo (pasa en verde).
- `evals/runner._parchar_envios` reemplaza `petra_wa.send_*` para siempre: correr `/interno/v1/evals/correr` en prod deja el bot sin enviar hasta reiniciar.
- `smoke_whatsapp` lee `resp["messages"]` pero `send_text` devuelve `wa_msg_id`.
- `actualizar_conjunto` (MCP) no invalida la caché del visitante al cambiar nombre/ciudad (hasta 5 min).
- `mover_inmueble` no mueve los leads; `borrar_inmueble` deja ids en `petra_interesados_qr`.
- Sobran en `requirements.txt` (confirmar): playwright, 2captcha-python, gspread, pdfplumber.
- `PETRA_TOOLCALLING_KIT`, `PETRA_TOOLCALLING_CAPACITACION`, `SCHEDULER_ENABLED`, `WA_TOKEN`, `WA_PHONE_ID` ya no los lee nadie.
