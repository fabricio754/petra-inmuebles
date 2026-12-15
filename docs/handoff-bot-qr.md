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

- **Panel admin** → repo `fabricio754/petra-panel`, servicio `petra-panel-prod`.
- **Bot propietarios / Kapso** (`/webhook/kapso` + sus 3 crons) → repo `fabricio754/petra-propietarios`, servicio `petra-propietarios-prod`.

Su código **ya no está en este repo** (se borró en el paso 4.4, 2026-12-10).
Cambios de panel o propietarios → PR en su repo. En `.importlinter` queda
un solo candado (`db-base`, lo valida pytest): el código común (`db`,
`panel.flags`, `petra_wa`, `interno`, `observabilidad`, `kapso_config`) no
puede importar código del bot.

## Scheduler — los ~20 crons del bot QR

Definidos en `app/scheduler.py:iniciar()`. Arrancan si hay `DATABASE_URL`
y **no** está `MODO_STAGING=1` (`SCHEDULER_ENABLED` no existe en el código).
La lista (ver el archivo para detalles y cadencias):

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

Los 3 crons de Kapso (`_reconciliar_bienvenidas`, `_petra_pipeline_inmuebles_avanzar`,
`_asistente_tick`) **no están en este repo**: viven en `petra-propietarios`.

## Integraciones externas

- **Meta WhatsApp Cloud API** (directa, sin Kapso) — `app/whatsapp.py` y `app/petra_wa.py:_post()` hacen POST a `graph.facebook.com/{META_GRAPH_VERSION}/{phone_id}/messages`. Env: `META_ACCESS_TOKEN`, `META_PHONE_NUMBER_ID`, `META_VERIFY_TOKEN`, `WA_PILOT_PHONE_ID(S)`, `WA_PILOT_TOKEN` (ver `render.yaml`).
- **Postgres** — `petra-db-prod`, pool en `app/db.py`. **La misma DB es compartida con los otros 2 servicios.**
- **Playwright** — usado para generar screenshots de inmuebles.
- **Sentry** — opt-in vía `SENTRY_DSN`.
- **Media Soy Petra** — `/petra-media/*` proxy a `fabricio754/petra-videos`.
- **Media Petra Inmobiliaria** — `/inm-media/*` proxy con token al repo privado `fabricio754/petra-inm` (código `app/media_inm.py`, env `INM_MEDIA_TOKEN`, `INM_MEDIA_REPO`, `INM_MEDIA_BRANCH`). Subidas solo a petra-inm; nunca subir material INM a petra-videos. Detalle en `CLAUDE.md`.
- **API interna** `/interno/v1/*` — la usa el panel (Bearer `PETRA_INTERNO_TOKEN`, contrato `contrato/interno_v1.json`).
- **MCP** en `/mcp` (`app/petra_mcp.py`).

## Env vars críticas

Vienen del env group `petra-shared-secrets` + las propias del servicio
(lista completa en el dashboard de Render y en `render.yaml`). Las cambia
Fabricio; claves y tokens nunca pasan por el chat.

- `DATABASE_URL`, `META_ACCESS_TOKEN`, `META_PHONE_NUMBER_ID`, `PANEL_TOKEN`, `PETRA_INTERNO_TOKEN`, `ANTHROPIC_API_KEY`, `INM_MEDIA_TOKEN`, `SENTRY_DSN`.
- `APLICAR_SCHEMA` (default `1`): este servicio es el **único** que aplica `schema.sql` y migraciones.
- `MODO_STAGING` debe estar vacío o `0` en prod.

## Código — qué es de este agente

- `app/server.py` — Flask app (entry point): webhook Meta, `/petra-media`, `/inm-media`, `/interno/v1`, `/mcp`.
- `app/petra.py`, `app/petra_core.py`, `app/petra_router.py`, `app/petra_match.py`, `app/petra_mcp.py` — lógica del bot QR.
- `app/petra_agents/`, `app/petra_visitante/` — agentes de conversación.
- `app/webhook_worker.py` — spool de mensajes entrantes.
- `app/whatsapp.py` — cliente Meta.
- `app/scheduler.py` — los 20 crons de arriba.
- `app/tools.py`, `app/metricas.py`, `app/media_inm.py`, `app/media_video.py`.
- `app/evals/`, `app/evals_e2e/` — evals (el check `evals` bloquea el merge).

**Código común (este repo es el dueño, pero lo usan los 3 servicios):**
`app/db.py`, `app/schema.sql`, `app/migraciones/`, `app/interno.py`,
`app/observabilidad.py`, `app/kapso_config.py`, `app/panel/flags.py`,
`app/petra_wa.py` y `contrato/interno_v1.json`.
Si cambiás algo de eso, copialo a `petra-panel` y `petra-propietarios`
(cada uno tiene `scripts/comparar_comun.sh`). Cambios de schema nuevos →
`app/migraciones/NNN_descripcion.sql`, nunca editando migraciones aplicadas.

## Deploy y rollback

- Merge a `main` (solo por PR, push directo bloqueado) dispara deploy cuando pasa CI. `evals` es el único check bloqueante.
- Pre-deploy: `python -m app.migraciones --predeploy` (si una migración falla, Render no publica).
- Rollback: Dashboard Render → `petra-inmuebles-prod` → Deploys → "Rollback to this deploy" en el último Live bueno. ~30s.
- Rollback **no limpia** cambios de DB. Para eso: Point-in-Time Recovery de Postgres (ventana 3 días).

## Reglas de oro

- Nada entra a `main` sin OK explícito de Fabricio.
- El bot principal (Petra +573001278631 / nuevo +573001301331) **no se toca** y no debe aparecer en tests ni whitelists.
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
