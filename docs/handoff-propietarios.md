# Handoff — Bot propietarios (`petra-propietarios-prod`)

Documento de traspaso para un agente que toma **exclusivamente** el servicio
de propietarios: el número de Petra que habla con dueños de inmuebles vía
**Kapso**. Leé primero `CLAUDE.md` para las reglas de Fabricio y la
arquitectura general; este doc completa con lo específico de propietarios.

## Qué es este servicio

El lado "Kapso" de Petra: recibe los mensajes que los propietarios le
escriben al número de Petra, les manda plantillas (bienvenida, oferta de
servicio, oferta de crédito) y le arma borradores de respuesta a Fabricio.

- **Entry point:** `app/propietarios_server.py:app` (Flask chico, ~140 líneas).
- **Start command (Render):** `gunicorn -w 1 --threads 16 --timeout 120 -b 0.0.0.0:$PORT app.propietarios_server:app`.
- **Rama de deploy:** `main`.
- **Rutas:**
  - `GET /` — health (`{"service": "petra-propietarios"}`).
  - `GET|POST /webhook/kapso` — eventos de Kapso (mensajes, estados, echoes). Siempre responde 200 para que Kapso no reintente.
  - `GET /petra-media/<fname>` — proxy de videos/imágenes desde GitHub raw (`fabricio754/petra-videos`, rama `videos`). Lo usan las plantillas de Kapso.
  - `GET /privacidad`, `GET /petra/privacidad`.

## Estado de la separación (importante)

La separación bot QR / propietarios va en 3 PRs:

1. **PR1 (mergeado, #670):** entry point `app/propietarios_server.py` + bandera `PROPIETARIOS_ENABLED` + `scheduler.iniciar_propietarios()`.
2. **PR2 (pendiente):** crear el servicio `petra-propietarios-prod` en Render (apagado / sin tráfico).
3. **PR3 (pendiente):** switchover — apuntar el webhook de Kapso al servicio nuevo y setear `PROPIETARIOS_ENABLED=0` en el servicio del bot QR.

**Hasta el PR3, todo esto sigue corriendo dentro de `petra-inmuebles-prod`** (`app.server:app`). No asumas que el servicio nuevo recibe tráfico; verificalo en Render antes de tocar nada.

### La bandera `PROPIETARIOS_ENABLED`

Vive en el servicio del bot QR (`app.server`), default `1`:

- `1` → el bot QR atiende `/webhook/kapso` y corre los 3 crons de Kapso (comportamiento actual).
- `0` → `/webhook/kapso` devuelve 404 y los 3 crons no arrancan ahí.

**Regla de oro del switchover:** los 3 crons deben correr en **un solo** servicio. Si quedan prendidos en ambos → doble envío de plantillas a propietarios reales. Orden seguro: prender servicio nuevo → mover webhook en Kapso → `PROPIETARIOS_ENABLED=0` en bot QR → verificar logs de ambos.

## Scheduler (3 crons)

`app/scheduler.py:iniciar_propietarios()` registra **solo** estos (no llama a `iniciar()`, que levanta los ~20 crons del bot QR):

| Job | Cada | Qué hace |
|---|---|---|
| `reconciliar_bienvenidas` | 1 min | Corrige estados de `petra_bienvenidas_enviadas` si se perdió un evento de Kapso. |
| `petra_pipeline_inmuebles` | 1 h | Avanza inmuebles: nuevo → bienvenida → oferta_servicio → oferta_credito (3 días entre pasos). Envía plantillas vía Kapso. |
| `asistente_borradores` | 30 s | Redacta borradores con Claude para el operador. Apagable con flag `asistente_borradores`. |

Pausas: `PETRA_PIPELINE_INMUEBLES_PAUSADO=1` frena el pipeline. `MODO_STAGING=1` no arranca el scheduler.

## Código

- `app/propietarios_server.py` — entry point.
- `app/petra_kapso.py` (~700 líneas) — cliente Kapso: `send_template`, `send_text`, `send_buttons`, `send_cta_url`, y `procesar_webhook` (entrada de todo lo que llega). Marca estados/clicks de bienvenidas y responde "ver publicación".
- `app/asistente.py` (~1,200 líneas) — asistente de borradores. **Nunca le escribe al propietario**: manda el borrador al WhatsApp del operador y aprende de lo que el operador envía.
- `app/scheduler.py` — funciones `_reconciliar_bienvenidas`, `_petra_pipeline_inmuebles_avanzar`, `_asistente_tick`, `iniciar_propietarios`.
- Tests: `tests/test_asistente.py`, `tests/test_smoke.py` (smoke de `propietarios_server`), `tests/test_webhook_statuses.py`, `tests/test_estados_entrega.py`.

## Datos

- DB `petra-db-prod`, compartida con bot QR y panel.
- Tablas principales: `inmuebles_visitante` (columnas `propietario_telefono`, `bienvenida_at`, `ofrecer_petra_at`, `ofrecer_credito_at`), `petra_bienvenidas_enviadas`, `mensajes`, `petra_flags`.
- `propietario_telefono` lo normaliza un trigger a `57XXXXXXXXXX` (ver CLAUDE.md). No normalizar en Python.

## Env vars

Del env group `petra-shared-secrets` + propias:

- Base: `DATABASE_URL`, `SENTRY_DSN`, `ANTHROPIC_API_KEY`.
- Kapso: `KAPSO_API_KEY`, `KAPSO_BASE_URL`, `KAPSO_PHONE_NUMBER_ID`, `KAPSO_GRAPH_VERSION`. Fallback Meta: `META_ACCESS_TOKEN`, `META_GRAPH_VERSION`.
- Pipeline: `PETRA_TPL_BIENVENIDA`, `PETRA_TPL_OFRECER_SERVICIO`, `PETRA_TPL_OFRECER_CREDITO`, `PETRA_TPL_LANG`, `PETRA_PIPELINE_DELAY_DIAS`, `PETRA_PIPELINE_BATCH`, `PETRA_PIPELINE_INMUEBLES_PAUSADO`.
- Asistente: `ASISTENTE_OPERADOR_TEL`, `ASISTENTE_MODELO`, `ASISTENTE_TPL_REABRIR`, `ASISTENTE_TPL_IDIOMA`.
- Media: `PETRA_MEDIA_GITHUB_REPO`, `PETRA_MEDIA_GITHUB_BRANCH`.
- **No** setear `PROPIETARIOS_ENABLED` acá (esa bandera es del bot QR).

## Qué editar y qué no

**Editás libre:**
- `app/propietarios_server.py`, `app/petra_kapso.py`, `app/asistente.py`.
- En `app/scheduler.py`: solo las 3 funciones de arriba e `iniciar_propietarios()`.
- Sus tests.

**No tocar sin coordinar:**
- `app/server.py`, `app/petra_wa.py`, `app/petra_agents/*` (bot QR).
- `iniciar()` y el resto de crons de `app/scheduler.py` (bot QR).
- `app/petra_panel.py`, `app/panel_server.py`, `app/panel/*` (panel).
- `app/db.py`, `app/schema.sql` (compartidos; leer la nota de CLAUDE.md sobre schema.sql).

**Ojo con duplicados:** `/petra-media/*` y `/webhook/kapso` existen en `app/server.py` y en `app/propietarios_server.py`. Si cambiás uno, cambiá el otro hasta que el switchover termine.

## Deploy y rollback

- Push a `main` dispara deploy en todos los servicios Python. CI: `pytest` + `evals` (solo `evals` bloquea).
- Rollback: Render → servicio → Deploys → "Rollback to this deploy" (~30 s). No revierte la DB: un envío de plantilla ya hecho no se deshace.

## Reglas de oro

- Nada entra a `main` sin OK explícito de Fabricio.
- El bot principal (+573001278631 / +573001301331) **no se toca** y no aparece en tests ni whitelists.
- Cualquier cambio que **envíe mensajes a propietarios reales** (pipeline, plantillas) va detrás de un flag (`app/panel/flags.py`) o de la pausa del pipeline, y se avisa a Fabricio antes de prender.
- Ramas `claude/<descriptivo>`, PR contra `main`, CI verde.
- Nunca pedir tokens por chat — env group de Render o `request_credential`.

## Backlog

- PR2: crear `petra-propietarios-prod` en Render.
- PR3: switchover (webhook Kapso + `PROPIETARIOS_ENABLED=0` en bot QR).
- Post-switchover: borrar `/webhook/kapso` y `/petra-media/*` de `app/server.py`.
- Mover lógica a `app/bot_petra/` (hoy stub), un PR por pedazo.
