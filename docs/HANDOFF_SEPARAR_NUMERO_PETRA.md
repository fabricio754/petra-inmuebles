# Handoff: separar el número de Petra (Kapso) en su propio servicio de Render

Fecha: 2026-12-02 · Dueño: Fabricio (Petra) · Estado: **plan aprobado en concepto, nada empezado**.

Lee también `CLAUDE.md` (reglas, arquitectura, ramas) y `docs/ASISTENTE.md` (asistente de borradores).

## 1. Objetivo

Hoy `petra-inmuebles-prod` corre todo junto: el bot del QR (Meta directo), el número de Petra (Kapso), el asistente de borradores y, de forma transitoria, el panel. Fabricio quiere **un servicio por número de WhatsApp**:

| Servicio | Qué tendrá |
|---|---|
| `petra-inmuebles-prod` (futuro `petra-bot-prod`) | Bot del QR (webhook de Meta, visitantes, agentes) y sus tareas programadas |
| **`petra-propietarios-prod`** (nuevo) | Todo el número de Petra: webhook de Kapso, plantillas automáticas a propietarios, "Ver mi publicación" y el asistente de borradores |
| `petra-panel-prod` | Panel admin (separación hecha por otra sesión, ver `CLAUDE.md`) |

Todos usan el mismo repositorio (`fabricio754/petra-inmuebles`, rama `main`) y la misma base `petra-db-prod`.

**Por qué:** deploys independientes (tocar el asistente no reinicia el bot del QR, ni al revés), fallas aisladas y un patrón para los agentes que vienen (por ejemplo, el verificador de evidencias).

## 2. Lo que hay hoy

**Render** (un solo workspace, "My Workspace"; buscar los servicios por nombre con el MCP de Render):
- `petra-inmuebles-prod`. Start: `gunicorn ... app.server:app`. Autodeploy desde `main` **cuando pasa el check `evals`** (por eso tarda unos minutos después del merge). Disco en `/var/data/media`.
- `petra-panel-prod`. Start: `app.panel_server:app`. No corre el scheduler.
- `petra-staging` — suspendido. La rama `develop` ya no existe.
- Postgres `petra-db-prod` (antes `massi-db`).

**Número de Petra en Kapso:**
- Buscarlo con `list_whatsapp_numbers` del MCP de Kapso (display name "Petra"). Es coexistence: el mismo número se usa en la app WhatsApp Business de Fabricio.
- Webhook de Kapso (buscarlo con `list_whatsapp_webhooks`): URL `https://petra-inmuebles.onrender.com/webhook/kapso`. Eventos: received, sent, delivered, read, failed.

**Código del número de Petra:**
- `app/server.py` → ruta `/webhook/kapso`, que llama a `app/petra_kapso.py:procesar_webhook`. Ahí se guardan los IN/OUT en `mensajes`, se actualizan los estados, se responde "Ver mi publicación" y los mensajes del operador se mandan a `app/asistente.py`.
- `app/petra_kapso.py` → envío por Kapso (`send_template`, `send_text`, `send_buttons`, `send_cta_url`).
- `app/asistente.py` → asistente de borradores (`tick()` y `procesar_mensaje_operador()`).
- `app/scheduler.py` → todas las tareas programadas en un solo `iniciar()`. Se apaga entero con `MODO_STAGING=1`. **Ojo:** `CLAUDE.md` menciona `SCHEDULER_ENABLED`, pero el código no lo lee. Corregir uno de los dos como parte de este trabajo.

**Tareas programadas** (ids de APScheduler en `scheduler.iniciar()`):
- **Del número de Petra (se mudan):**
  - `petra_pipeline_inmuebles`: plantillas bienvenida / oferta de servicio / oferta de crédito (cada hora).
  - `reconciliar_bienvenidas`: cada minuto, consulta estados en Kapso.
  - `asistente_borradores`: cada 30 s.
- **A confirmar en el Paso 0:** cualquier otra que mande plantillas a propietarios por Kapso, por ejemplo `petra_nudge_viernes_disponibles`. Revisar si usa Meta o Kapso.
- **Compartidas (ambos servicios):** `log_mensaje_spool_drain`. Cada servicio escribe su propio spool de OUT en disco y debe drenarlo. El servicio nuevo necesita su propio disco o un `OUT_SPOOL_DIR` válido.
- **El resto se queda en el bot:** agentes, nudges de visitantes, capacitación, métricas, etc.

## 3. Plan

### Paso 0 — Inventario (solo lectura)
Confirmar qué tareas programadas, rutas y variables de entorno usa el número de Petra. Mostrárselo a Fabricio antes de seguir.

### Paso 1 — Código, sin cambiar producción (un PR a `main`)
- Nuevo entry point, por ejemplo `app/propietarios_server.py` (mismo patrón que `app/panel_server.py`): registra `/webhook/kapso`, `/` (health) y arranca solo el grupo de tareas "propietarios".
- `scheduler.iniciar(grupo=...)`: separar los jobs en grupo `bot` y grupo `propietarios`. Cada grupo se apaga con su propia variable de entorno.
- **Por defecto todo sigue donde está hoy.** Publicar el PR no debe cambiar nada en producción.
- Tests: que cada grupo arranque solo sus jobs, y que el webhook funcione desde el entry point nuevo.
- Usar el sistema de flags existente (`app/panel/flags.py`) cuando aplique, no inventar otro.

### Paso 2 — Crear `petra-propietarios-prod` en Render (apagado)
- Mismo repo, rama `main`, start `gunicorn ... app.propietarios_server:app`, con el grupo "propietarios" **apagado** al inicio.
- **Lo hace Fabricio:** las variables secretas (`DATABASE_URL`, `KAPSO_*`, `ANTHROPIC_API_KEY`, `ANTHROPIC_WORKSPACE_ID`, `META_ACCESS_TOKEN` para el fallback de plantillas, etc.). Sugerirle un **Environment Group** compartido. Nunca pedirle claves por chat.
- Plan: el mismo del bot (0.5c-512mb) o el más chico si alcanza. El bot usa unos 25 USD al mes.

### Paso 3 — Cambio (unos 5 min, con OK explícito de Fabricio en el momento)
1. Cambiar la URL del webhook de Kapso a `https://<servicio-nuevo>.onrender.com/webhook/kapso`.
2. Apagar el grupo "propietarios" en `petra-inmuebles-prod`.
3. Encenderlo en `petra-propietarios-prod`.

El hueco de un minuto no afecta: las plantillas corren cada hora y los borradores esperan 90 s.

### Paso 4 — Verificar y tener vuelta atrás
- Revisar logs de ambos servicios, que lleguen borradores al operador y que las plantillas salgan **una sola vez** (`petra_bienvenidas_enviadas`, `mensajes` con `tipo='kapso_template'`).
- **Rollback:** volver la URL del webhook de Kapso al bot y revertir los dos interruptores.

## 4. Riesgos
- **Plantillas o borradores duplicados** si el grupo "propietarios" queda encendido en los dos servicios. Respetar el orden del Paso 3 y verificar.
- **Mensajes perdidos** si Kapso apunta a un servicio que no está arriba. El webhook debe funcionar en el servicio nuevo antes de cambiar la URL.
- **El panel también manda plantillas a mano** por `petra_kapso.py`. Eso sigue funcionando desde cualquier servicio, porque es una llamada a la API de Kapso, no el webhook.

## 5. Reglas de Fabricio (resumen de `CLAUDE.md` y de lo acordado)
- Explicaciones breves en español simple. Consultarle antes de cada paso; planear antes de codear.
- Nada entra a `main` sin su OK explícito. PR desde una rama `claude/*`; el check `evals` debe estar verde.
- Nunca pedir tokens, contraseñas ni llaves por chat.
- **No tocar el bot del QR** ni su número. No poner números reales de personas en tests, commits ni documentos.
- La base de producción solo se consulta en lectura, salvo pedido explícito.

## 6. Otros pendientes relacionados (no son parte de este trabajo)
- **Asistente de borradores:** recordatorio para el 29/12/2026 en la sesión original: armar un conjunto de pruebas (eval) y comparar Opus 5.5 frente a Sonnet 5.5.
- **Verificador de evidencias de agentes:** decisión pendiente. La recomendación es construirlo en el servidor (no en un workflow de Kapso), siguiendo el mismo patrón de servicio por número.
- **Datos de inmuebles:** Fabricio va a configurar la plantilla "confirmar datos" (con botones) en el pipeline. Está pendiente decidir si se envía sola un día después de la bienvenida (hoy ese paso solo existe en el panel, para mandarlo a mano).
- **Webhook de Kapso sin verificación de firma:** hacerlo antes de que cualquier agente envíe mensajes a terceros por su cuenta.
