# Handoff: asistente de borradores y pendientes relacionados

Fecha: 2026-12-02 · Dueño: Fabricio (Petra) · Pasa a: un nuevo agente que se hace cargo del asistente.

Lee primero:
1. `CLAUDE.md` — reglas de Fabricio, arquitectura en Render, ramas (todo va por PR a `main`; `develop` ya no existe).
2. `docs/ASISTENTE.md` — qué hace el asistente, lo acordado y cómo correr el ensayo.
3. `app/asistente.py` y `tests/test_asistente.py`.

## 1. Qué es y cómo funciona

Un propietario le escribe al **número de Petra** (Kapso, coexistence con la app WhatsApp Business de Fabricio). El asistente:

1. Espera 90 s (por si manda más mensajes) y redacta con **Claude Opus 5.5** un borrador, una pregunta para Fabricio (si le falta un dato) o decide ignorar (bots de otros negocios, stickers).
2. Se lo manda al **WhatsApp personal de Fabricio** (`ASISTENTE_OPERADOR_TEL`; hay un valor por defecto en el código) con los botones **Otra versión · Más corto · No responder**.
3. Fabricio **copia y envía él mismo** desde WhatsApp Business. **El asistente nunca le escribe a un propietario.**
4. Aprende:
   - **Ejemplos:** todo lo que Fabricio envía a mano (`origin=business_app` en Kapso) se usa en el siguiente borrador.
   - **Guía** (`asistente_guia`, versionada): cuando lo enviado difiere del borrador, o cuando respondió sin borrador, Claude (con `effort=high`, mirando los últimos 10 casos) decide si hay una regla general o un dato nuevo. Si lo hay, **edita la guía viñeta por viñeta** (agregar, reemplazar o quitar) y le avisa a Fabricio qué cambió. Las respuestas triviales ("Vale", "Ok") no gastan consulta.

**Comandos** (Fabricio escribe al número de Petra desde su WhatsApp personal):
- `deshaz` — revierte lo último que aprendió la guía.
- `costo` — gasto del mes en Claude.
- `ignora <número>` / `deja de ignorar <número>` — sacar del todo una conversación atípica.
- Cualquier otro texto o audio sobre un borrador es una corrección y genera una versión nueva.

**Ventana de 24 h de Meta:** si se cerró, los borradores quedan en `pendiente_ventana` y se manda la plantilla `asistente_borradores_pendientes` (aprobada; Meta la clasificó como MARKETING). Cualquier mensaje o botón de Fabricio la reabre y salen los pendientes.

## 2. Dónde vive

- **Servicio:** `petra-inmuebles-prod` (bot). Ahí está el webhook `/webhook/kapso` (`app/server.py`, que llama a `app/petra_kapso.py:procesar_webhook`) y el job `asistente_borradores` del scheduler (cada 30 s, `app/scheduler.py:_asistente_tick`).
- **`petra-panel-prod` no corre el scheduler:** no hay doble ejecución.
- **Base:** `petra-db-prod`. Tablas: `asistente_borradores` (cada caso: entrada, borrador, `accion` borrador/pregunta/ignorar/manual, estado, lo que Fabricio envió, similitud, tokens, costo, rango de OUTs), `asistente_guia` (versiones; vigente = la última con `deshecha = FALSE`), `asistente_ignorados`. En `meta`: `asistente_desde`, `asistente_manual_desde`, `asistente_reabrir_at`.
- **Interruptor:** flag `asistente_borradores` en `/panel/petra/flags`.
- **Envío:** `petra_kapso.send_text` / `send_buttons` / `send_template`.
- **Audios:** Kapso ya trae la transcripción en el webhook (`kapso.transcript.text`). No hace falta ElevenLabs.

**Para revisar cómo va** (MCP de Render, solo lectura):
```sql
SELECT id, accion, estado, similitud, round(costo_usd + costo_aprendizaje_usd, 3) AS costo, creado_en
  FROM asistente_borradores ORDER BY id DESC LIMIT 20;
SELECT version, origen, cambio, deshecha, creado_en FROM asistente_guia ORDER BY version;
```
Logs: buscar `[asistente]` en el servicio del bot.

## 3. Historia y decisiones (para no repetir discusiones)

- Se exploraron modo sombra, panel y aprobación por botón. **Fabricio eligió lo simple:** el borrador llega a su WhatsApp personal y él lo copia.
- **Se descartó un agente que se hiciera pasar por interesado** para sacarle datos a los propietarios (engaño, Ley 1581, políticas de WhatsApp). Los datos se piden abiertamente como Petra.
- **Modelo:** ensayo del 30/11 con 17 casos.
  - Opus ≈ US$0,058 por caso; Sonnet 5.5 ≈ US$0,026 y casi igual de bueno; Haiku 5.5 descartado (dejó casos sin responder e inventó detalles).
  - Fabricio prefirió **quedarse con Opus mientras aprende** y decidir con un conjunto de pruebas.
- **Revisión contra la documentación de Claude (30/11).** Se aplicó:
  - quitar la caché de prompt (se escribía y nunca se leía);
  - guía editada por partes;
  - `effort=high` al aprender.
- **El costo real hoy** ronda los 10 centavos de dólar por caso con aprendizaje incluido.

## 4. Pendientes, en orden

1. **Conjunto de pruebas (eval)** — alrededor del **29/12/2026**, cuando haya más conversaciones.
   - Seguir `/claude-api build-eval`.
   - Tomar 20–30 casos reales de `asistente_borradores` y `mensajes` (solo lectura; nada de datos personales en el repo) y que Fabricio los apruebe.
   - Rúbrica con sus criterios: no inventa, pregunta cuando falta un dato, tono y largo como los suyos, no ofrece de más. Juez automático, también aprobado por él.
   - Comparar Opus 5.5 frente a Sonnet 5.5 para decidir `ASISTENTE_MODELO`.
   - Dejarlo listo para correrlo antes de cada cambio de guía o modelo y como requisito antes de soltar al asistente.
   - **Ojo:** el cálculo de costo usa precios de Opus (`_PRECIO` en `app/asistente.py`). Si se cambia de modelo, hacerlo por modelo.
   - La sesión original tiene un recordatorio programado para ese día. **Crea el tuyo** y avísale a Fabricio para que borre el viejo si quiere.
2. **Verificador de evidencias de agentes.**
   - Otro agente dejó un borrador como workflow de Kapso (handoff aparte, con el prompt `prompt_verificador.md` y una función `analizar_video` con Gemini).
   - **La recomendación aceptada en principio** es construirlo en el servidor, con el mismo patrón que el asistente: DB directa, tests, PRs, número dedicado.
   - **Falta el OK de Fabricio** para armar el plan, y planear antes de codear.
   - **Ojo:** Sonnet 5.5 rechaza `temperature` distinto del default, y el workflow de Kapso lo tenía en 0.
3. **"Confirmar datos" automático.** Fabricio va a configurar plantillas nuevas: confirmar datos con botones "Te los envío" / "Ya no está disponible", y bienvenida con botón "Ya no está disponible".
   - Hoy el pipeline automático (`_petra_pipeline_inmuebles_avanzar`) solo hace bienvenida → servicio → crédito. "Confirmar datos" solo se manda a mano desde el panel.
   - Falta decidir si se envía solo un día después de la bienvenida, cuándo se marca `datos_confirmado_at` y si "Ya no está disponible" pausa el inmueble solo (propuesta: pausar, agradecer y avisarle a Fabricio).
   - **Dato:** la plantilla vieja `pedir_datos_petra` tuvo 2 respuestas de 15 y ninguna con datos.
   - **Idea aceptada en concepto:** que el asistente detecte precio y m² en las respuestas y le proponga a Fabricio guardarlos ("¿Lo cargo?").
4. **Antes de cualquier envío automático a terceros:**
   - verificar la firma del webhook de Kapso (`/webhook/kapso` no la verifica hoy);
   - pasar el conjunto de pruebas.

   Luego, solo cuando Fabricio lo pida: "ok → envía por mí" y, más adelante, responder solo por tipo de mensaje (él decide cuándo).
5. **Opcional:** sacar el número personal de Fabricio del código (default de `operador_tel()`) y dejarlo solo como variable en Render.
6. **Para avisarle a Fabricio, lo hace él:** borrar la clave dedicada de ensayos (API key del workspace "ensayos" en la Consola de Claude y la variable `PETRA_ENSAYO_ANTHROPIC_KEY` del entorno de Claude Code) cuando ya no se usen ensayos.

## 5. Trabajo en curso de otros (no tocar sin coordinar)

- **Separar el número de Petra en su propio servicio** (`petra-propietarios-prod`): ver `docs/HANDOFF_SEPARAR_NUMERO_PETRA.md`. Mueve el webhook de Kapso, el pipeline y el job del asistente. Si cambias `app/asistente.py`, `app/petra_kapso.py`, `app/scheduler.py` o la ruta `/webhook/kapso`, coordina con ese trabajo.
- **Separar el panel** (`petra-panel-prod`, `ENABLE_PANEL`): lo lleva otra sesión.
- **Arreglar `schema.sql` para una base vacía:** tarea aparte.
- `CLAUDE.md` menciona `SCHEDULER_ENABLED`, pero el código solo apaga el scheduler con `MODO_STAGING`. Está anotado en el handoff de separación.

## 6. Cómo trabajar con Fabricio

- Español simple y breve. Recomendación primero, no un menú de opciones.
- Consultar antes de construir. Planear y acordar antes de escribir código.
- PR a `main` desde una rama `claude/*`; el check `evals` en verde; **fusionar solo con su "fusiónalo"**. Render despliega solo después de que pasa `evals` (tarda unos minutos).
- Nunca pedir claves por chat. La base de producción solo en lectura.
- No poner números reales de personas en tests, commits ni documentos (el sistema de seguridad bloquea el push).
- No tocar el bot del QR ni su número.
