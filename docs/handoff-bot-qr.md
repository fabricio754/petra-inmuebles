# Handoff — Bot QR (`petra-inmuebles-prod`)

Documento de traspaso para un agente que toma **exclusivamente** el servicio
`petra-inmuebles-prod` (bot QR + Meta direct API). Leé primero `CLAUDE.md`
para las reglas de Fabricio y la arquitectura general; este doc completa
con lo específico del bot QR.

## Qué es este servicio

El bot de WhatsApp que atiende el flujo QR de visitantes y agentes
inmobiliarios **a través de la API directa de Meta** (no Kapso). Es el
core del negocio: recibe mensajes, dispara flujos, corre el pipeline de
inmuebles, envía templates, y agenda visitas.

- **Entry point:** `app/server.py:app` (Flask).
- **Start command (Render):** `gunicorn -w 1 --threads 16 --timeout 120 -b 0.0.0.0:$PORT app.server:app`.
- **URL pública:** https://petra-inmuebles.onrender.com (+ dominio que use Meta para webhook).
- **Rama de deploy:** `main`, auto-deploy on `checksPass`.
- **Disco persistente:** `/var/data/media` (1 GB) — usado para cache de media.
- **Build extra:** `playwright install chromium` en `buildCommand`.

## Lo que **no** corre acá

Desde diciembre 2026 los siguientes dejaron de vivir en este servicio:

- **Panel admin** (`/panel/petra/*`) → vive en `petra-panel-prod` con `app.panel_server:app`. En `app.server` está gateado por `ENABLE_PANEL=0`.
- **Bot Petra / Kapso** (`/webhook/kapso` + 3 crons: `_reconciliar_bienvenidas`, `_petra_pipeline_inmuebles_avanzar`, `_asistente_tick`) → vive en `petra-propietarios-prod` con `app.propietarios_server:app`. Gateado por `PROPIETARIOS_ENABLED=0`.

Esto significa: **no edites `app.panel_server` ni `app.propietarios_server`
desde acá** salvo coordinación explícita con los otros agentes. Los módulos
compartidos (`app/db.py`, `app/scheduler.py`, `app/petra_kapso.py`,
`app/petra_panel.py`, etc.) sí los tocás, pero con cuidado: cambios en
código compartido afectan a los 3 servicios.

## Scheduler — los ~20 crons del bot QR

Definidos en `app/scheduler.py:iniciar()`. Corren solo si
`SCHEDULER_ENABLED=1` y `MODO_STAGING!=1`. La lista (ver el archivo para
detalles y cadencias):

| Función | Cadencia | Qué hace |
|---|---|---|
| `_webhook_queue_health` | 10 min | Mide salud del spool de webhooks |
| `_drenar_log_mensaje_spool` | 10 min | Vacía spool de logs de mensajes |
| `_petra_control_calidad` | 6 h | Auditoría de calidad de respuestas |
| `_petra_escalar_casos` | 15 min | Escala casos estancados a humano |
| `_petra_recordatorios_visitas` | 30 min | Recuerda visitas agendadas |
| `_petra_retry_integraciones` | 5 min | Retry de integraciones fallidas |
| `_petra_cerrar_sesiones_inactivas` | interval | Cierra chats colgados |
| `_petra_generar_pagos_arriendo` | cron | Genera cobros mensuales |
| `_petra_nudge_autorizaciones` | cron | Pide autorizaciones pendientes |
| `_petra_briefing_valentina` | cron | Briefing a Valentina |
| `_petra_enviar_capacitacion_diaria` | cron | Mensaje de capacitación |
| `_petra_evaluar_nudges` | cron | Decide a quién hacer nudge |
| `_petra_evaluar_citas_pendientes` | interval | Chequea citas sin confirmar |
| `_petra_nudge_viernes_disponibles` | cron | Nudge viernes |
| `_petra_nudge_buscador_seguimiento` | cron | Seguimiento a buscadores |
| `_petra_nudge_mejora_busqueda` | interval | Sugiere afinar búsqueda |
| `_petra_auto_marcar_kits_enviados` | interval | Marca kits como enviados |
| `_petra_tc_queue_procesar` | interval | Procesa cola de T&C |
| `_petra_recordatorios_automaticos` | interval | Recordatorios misc |
| `_petra_chequear_alertas_metricas` | interval | Alertas de métricas |

Los 3 crons Kapso (`_reconciliar_bienvenidas`, `_petra_pipeline_inmuebles_avanzar`, `_asistente_tick`) están en `scheduler.py` pero wrapeados con `PROPIETARIOS_ENABLED`, así que acá **no corren**.

## Integraciones externas

- **Meta WhatsApp Cloud API** (directa, sin Kapso) — `app/petra_wa.py:_post()` hace POST con Bearer token a `graph.facebook.com/v{version}/{phone_id}/messages`. Env vars: `WA_TOKEN`, `WA_PHONE_ID`, `WA_API_VERSION`.
- **Postgres** — `petra-db-prod`, pool en `app/db.py`. **La misma DB es compartida con los otros 2 servicios.**
- **Playwright** — usado para generar screenshots de inmuebles.
- **Sentry** — opt-in vía `SENTRY_DSN`.
- **GitHub raw** — `/petra-media/*` proxy a `fabricio754/petra-videos` para servir media a plantillas.

## Env vars críticas

Vienen del env group `petra-shared-secrets` + las propias del servicio:

- `DATABASE_URL`, `WA_TOKEN`, `WA_PHONE_ID`, `PANEL_TOKEN`, `ANTHROPIC_API_KEY`, `KAPSO_API_KEY`, `SENTRY_DSN`, etc. (ver env group en dashboard Render).
- Flags de split: `ENABLE_PANEL=0`, `PROPIETARIOS_ENABLED=0`, `SCHEDULER_ENABLED=1`, `MODO_STAGING=0`.

## Código — qué vive acá (y qué no)

Todo el repo `fabricio754/petra-inmuebles` es compartido por los 3
servicios Python. Para este agente, los módulos "suyos" son:

- `app/server.py` — Flask app (tu entry point).
- `app/petra_wa.py` — cliente Meta WhatsApp directo.
- `app/petra.py`, `app/petra_core.py`, `app/petra_router.py`, `app/petra_match.py`, `app/petra_mcp.py` — lógica del bot QR.
- `app/petra_agents/`, `app/petra_visitante/` — agentes de conversación.
- `app/webhook_worker.py` — spool de mensajes entrantes.
- `app/asistente.py` (parcial) — el bot QR no lo usa directo; lo corre el servicio propietarios.
- `app/scheduler.py` — todos los crons listados arriba.
- `app/tools.py`, `app/metricas.py` — rutas `/tools`, métricas.
- `app/db.py`, `app/schema.sql` — DB (compartido, leer con cuidado la nota del CLAUDE.md sobre schema.sql).

**No tocar sin coordinar con los otros agentes:**
- `app/panel_server.py` (es de `petra-panel-prod`).
- `app/propietarios_server.py` (es de `petra-propietarios-prod`).
- `app/petra_kapso.py` (lo usa el servicio propietarios).
- `app/petra_panel.py` (lo usa el panel; es el monstruo de 11,544 líneas).

## Deploy y rollback

- Push a `main` dispara deploy si CI (`evals` + `pytest`) pasa. `evals` es el único check bloqueante.
- Rollback: Dashboard Render → `petra-inmuebles-prod` → Deploys → "Rollback to this deploy" en el último Live bueno. ~30s.
- Rollback **no limpia** cambios de DB. Para eso: Point-in-Time Recovery de Postgres (ventana 3 días).

## Reglas de oro

- Nada entra a `main` sin OK explícito de Fabricio.
- El bot principal (Petra +573001278631 / nuevo +573001301331) **no se toca** y no debe aparecer en tests ni whitelists — y de todas formas vive en el otro servicio ahora.
- Ramas: `claude/<descriptivo>`. PR contra `main`. CI verde obligatorio.
- Explicaciones breves en español simple a Fabricio.
- Nunca pedir tokens/contraseñas/llaves por chat — usar env group Render o `request_credential`.

## Backlog pendiente que probablemente te toque

Del task list heredado, los que son del bot QR (no Kapso, no panel):

- `[Visitante QR] Respuesta duplicada del bot tras deploys`
- `[Visitante QR] Mensajes sin QR marker mueren en silencio`
- `[Visitante QR] Typing indicator duplicado tras deploys`
- `[Operación] Startup lento (>2 min) bloquea deploys`
- `[Operación] Mensajes perdidos en Kapso si crashea` (coordinar con agente propietarios)
- `[Operación] Deploy flow riesgoso (reinicio = reproceso spool)`
- Terminar setup Sentry (cargar DSN en Render, env group ya existe).

Features nuevos de plantillas (Header OTP, LTO, Coupons, WhatsApp Flows,
MPM) son del lado de Meta direct y por ahora los maneja este servicio
(aunque el panel es quien expone la UI para editarlos).
