# Plan: separar Petra en servicios independientes (versión "bien hecha")

Fecha: 2026-12-02 · Estado: aprobado por Fabricio (OK general para PRs, 2026-12-02).

## Principio

Lo que hace independientes a los servicios no es el repo, son **los datos y
los contratos**:

1. Cada tabla tiene **un solo servicio dueño**. Solo el dueño escribe.
2. Los demás leen por **vistas publicadas** (solo lectura) o piden cambios
   por **API interna**.
3. El schema de cada servicio se cambia con **migraciones versionadas**,
   aplicadas antes del deploy, no al arrancar.
4. El panel no tiene lógica de negocio: lee vistas y llama APIs de los bots.
5. Recién con eso cumplido se separan los repos (paso mecánico, 1 día).

Servicios:

| Servicio | Dominio | Hoy en Render |
|---|---|---|
| **QR** | Visitantes, agentes, conjuntos, contactos, crons Meta | `petra-inmuebles-prod` |
| **Propietarios** | Número Petra vía Kapso, bienvenidas, pipeline de inmuebles, asistente de borradores | `petra-propietarios-prod` |
| **Panel** | Admin, configuración, campañas | `petra-panel-prod` |

---

## Mapa de datos actual (producción, 62 tablas)

Análisis del código (`INSERT/UPDATE/DELETE` = escribe, `FROM/JOIN` = lee),
asignando cada cron de `scheduler.py` al servicio que lo corre.

### Tablas con un solo escritor (fáciles: 44)

**Dueño QR (33):** `webhook_queue`, `petra_llm_logs`, `petra_mensajes_vistos`,
`petra_textos`, `petra_paso_eventos`, `petra_auditoria_eventos`,
`petra_interesados_qr`, `petra_tool_calls`, `petra_outbound_queue`,
`petra_oportunidades`, `petra_edificios`, `visitante_contactos`,
`petra_botones_estacion`, `petra_integracion_errores`,
`petra_autorizaciones_admin`, `petra_mensajes_pendientes_llm`,
`petra_conjunto_media`, `petra_agente_link_hits`, `petra_comisiones`,
`petra_contratos`, `petra_agente_conjuntos`, `petra_conversacion_estado`,
`petra_mandatos`, `petra_consentimientos`, `petra_pagos_arriendo`,
`petra_remarketing_eventos`, `petra_busquedas`, `petra_mensajes_extra`,
`petra_postulaciones_arriendo`, `petra_ofertas`, `petra_slots_visita`,
`petra_administraciones_arriendo`, `petra_dashboard_tokens`.

**Dueño Propietarios (3):** `asistente_borradores`, `asistente_guia`,
`asistente_ignorados`.

**Dueño Panel (8, configuración que leen los bots):** `petra_flags`,
`campana_templates`, `waba_conectadas`, `petra_kapso_numeros`,
`petra_contenidos`, `petra_media_estacion`, `template_slots`,
`petra_disparadores`.

### Tablas con varios escritores (el problema real: 15)

| Tabla | Escriben hoy | Dueño propuesto | Cómo escriben los otros |
|---|---|---|---|
| `mensajes` | QR, Propietarios, Panel | Partir: `qr.mensajes` y `propietarios.mensajes` | Panel lee vista unificada `v_mensajes` |
| `meta` (clave-valor) | QR, Propietarios, Panel | Partir por servicio | Cada uno su tabla |
| `inmuebles_visitante` | QR (alta), Propietarios (pipeline), Panel | **Partir** (decidido): datos del inmueble → QR; seguimiento al propietario → `propietarios.seguimiento` | Propietarios lee datos por vista; Panel edita por API |
| `petra_bienvenidas_enviadas` | Propietarios, Panel | Propietarios | API |
| `petra_contactos` | QR, Panel | QR | API |
| `petra_contacto_roles` | QR, Panel | QR | API |
| `conjuntos_visitante` | QR, Panel | QR | API |
| `petra_sesion_chat` | QR, Panel (simulador) | QR | API |
| `petra_intent_activo` | QR, Panel | QR | API |
| `petra_inmuebles` | QR, Panel | QR | API |
| `petra_visitas` | QR, Panel | QR | API |
| `petra_casos_soporte` | QR, Panel | QR | API |
| `petra_capacitacion_progreso` | QR, Panel | QR | API |
| `petra_nudges` | QR, Panel | QR | API |
| `petra_anuncios_detectados` | QR, Panel | QR | API |

### Tablas sin uso en este repo (3)

- `soy_petra_social_tokens`: **la usa `petra-social-api-prod`** (repo
  `petra-videos`, `social-api/src/store.js`) para guardar tokens de
  Meta/Google. Es un 4.º servicio en la DB, pero ya aislado: única tabla,
  nadie más la toca. En Fase 1 va a su propio schema `social` con su
  propio usuario de DB.
- `one_shot_migrations`: **sí se usa**, dentro de `schema.sql` (guards de
  migraciones viejas). Se queda.
- `petra_staging_whitelist`: sin uso → borrada en la migración 009 (2026-12-03).

### Lecturas cruzadas que se vuelven vistas publicadas

- Propietarios lee de QR: `petra_contactos`, `conjuntos_visitante`,
  `inmuebles_visitante`, `mensajes`.
- QR lee de Panel: flags, contenidos, media, template_slots, disparadores.
- Panel lee de todos (es el admin).

---

## Fases

Reglas generales: un PR por paso, CI verde antes y después, nada a `main`
sin OK, cada paso reversible solo. Bot principal (+573001278631 /
+573001301331) no se toca.

### Fase 0 — Cimientos (riesgo bajo, ~8 PRs)

| # | Qué | Por qué |
|---|---|---|
| 0.1 | Solo QR aplica `schema.sql` (env `APLICAR_SCHEMA`) | Hoy los 3 lo corren a la vez al arrancar |
| 0.2 | Migraciones versionadas: `app/migraciones/NNN_*.sql` + tabla `schema_migraciones`. Las aplica solo el bot QR al arrancar, con el mismo advisory lock que `schema.sql` (no requiere Pre-Deploy en Render). CI las corre después de `schema.sql` | Cambios de schema controlados y versionados |
| 0.3 | `asistente.py` usa `app.panel.flags` (no `petra_panel._flag`) | Propietarios deja de cargar el panel entero |
| 0.4 | `db.py` sin import de `petra_visitante` (hook) | La capa DB no depende de un bot |
| 0.5 | Partir `scheduler.py` en `scheduler_qr.py` + `scheduler_propietarios.py` | Cada servicio con sus crons |
| 0.6 | Carpetas `app/qr/`, `app/propietarios/`, `app/panel/`, `app/comun/` (re-exports en ubicación vieja) | Fronteras visibles |
| 0.7 | `import-linter` en CI: cada servicio solo importa su carpeta + `app/comun` | Que nadie vuelva a enredar |
| 0.8 | ~~Límite de conexiones por servicio~~ No hace falta por ahora: pgbouncer multiplexa (22/103 conexiones el 2026-12-02). Revisar si crece | — |

### Fase 1 — Cada servicio dueño de sus datos (riesgo medio, ~6 PRs)

**Procedimiento por grupo de tablas** (probado en Postgres: INSERT, UPDATE,
DELETE, RETURNING y ON CONFLICT siguen funcionando a través de la vista):

1. El DDL de esas tablas en `schema.sql` pasa a `petra_ddl()` (aplica el
   `ALTER TABLE`/`CREATE INDEX` sobre la tabla real, esté donde esté).
   Necesario porque Postgres no deja alterar ni indexar una vista. Para
   el asistente se usó otra vía: sacar el DDL a una migración (002). Con
   el panel no sirve, porque `schema.sql` siembra datos en esas tablas y
   en una DB vacía corre antes que las migraciones.
2. Migración que hace `CREATE SCHEMA <servicio>`, `ALTER TABLE ... SET
   SCHEMA <servicio>` y deja `CREATE VIEW public.<tabla>` → el código viejo
   sigue andando sin cambios.
3. El código del servicio dueño pasa a usar nombres calificados
   (`<servicio>.<tabla>`).
4. Si nadie más lee la tabla, se borra la vista. Si otros servicios la
   leen (config del panel), la vista queda como su interfaz de lectura
   hasta la Fase 2.

Red de seguridad: `schema.sql` y las migraciones corren en savepoints; si
fallan, el servicio arranca igual y deja el error en logs.
`tests/test_fronteras.py` prohíbe DDL directo sobre tablas de servicio.

Grupo 1 (hecho, migraciones 002–004): asistente → schema `propietarios`.
Grupo 2 (hecho, migración 005 + #685): config del panel (`petra_flags`,
`campana_templates`, `waba_conectadas`, `petra_kapso_numeros`,
`petra_contenidos`, `petra_media_estacion`, `template_slots`,
`petra_disparadores`) → schema `panel`; los bots siguen leyendo por las
vistas.
Grupo 3: las 33 tablas del bot QR → schema `qr` (migración 006). Paso 1 hecho: su DDL en
`schema.sql` usa `petra_ddl()`.

Ojo con las vistas: `SELECT *` congela las columnas al crear la vista. Si
`petra_ddl()` agrega una columna, recrea la vista de `public`. Una
migración que agregue columnas a una tabla movida debe hacer lo mismo
(`CREATE OR REPLACE VIEW public.<t> AS SELECT * FROM <svc>.<t>`).

Notas de Fase 0: las carpetas del bot QR y del panel NO se mueven ahora
(pisaría trabajo en paralelo de Fabricio y no aporta hasta la Fase 4, donde
`git filter-repo` las mueve igual). Propietarios sí quedó en
`app/propietarios/`.

1. **Schemas de Postgres por servicio:** `qr`, `propietarios`, `panel`.
   Mover tablas con `ALTER TABLE ... SET SCHEMA` y dejar en `public` una
   **vista con el mismo nombre** → el código viejo sigue funcionando el día
   del cambio (cero downtime).
2. **Un usuario de DB por servicio** (migración 011 ✅ en código): roles
   `petra_prop`, `petra_panel`, `petra_social`. El bot QR sigue con el usuario
   dueño (aplica schema y migraciones). `petra_permisos()` (se recalcula en
   cada arranque del bot) da: escritura en su schema y en las tablas de
   `public`; solo lectura en los schemas de otros y en las vistas de `public`
   que apuntan a ellos; `social` solo para `petra_social`. El bot pone la clave
   de cada rol si existe `PETRA_DB_PASS_PROP/_PANEL/_SOCIAL`; cada servicio se
   pasa a su usuario con `PETRA_DB_ROL=<rol>` (rollback = borrar esa env).
   Orden: propietarios → panel → social.
3. Partir `mensajes` y `meta` por servicio + vista unificada para el panel.
   - `mensajes` (014): `qr.mensajes` + `propietarios.mensajes` (filas
     `kapso_*`), misma secuencia de ids; `public.mensajes` es la vista que las
     une (la lee el panel). `db.log_mensaje` escribe en la del servicio según
     el tipo. Excepción hasta Fase 2: el panel escribe en `qr.mensajes`
     (responder chats, simulador). Puente temporal: triggers INSTEAD OF en la
     vista para código viejo; se borran en una migración posterior.
   - `meta` (015): `qr.meta`, `panel.meta` (templates_blacklist, tplslots_*,
     pipeline_tpl_*), `propietarios.meta` (asistente_*). El código usa
     `db.tabla_meta(conn, servicio)`; `public.meta` queda como vista de solo
     lectura hasta borrarla junto con el puente de `mensajes`.
4. ✅ (010: tabla en `social`; social-api con usuario `petra_social`; 013: borra la vista de public.) Schema `social` para `soy_petra_social_tokens` + usuario propio para
   `petra-social-api-prod` (requiere cambiar su `DATABASE_URL`).
5. ✅ Borrar `petra_staging_whitelist` (migración 009).

### Fase 2 — APIs internas y eventos (riesgo medio-alto, ~8 PRs)

1. **API interna** en QR y Propietarios: `/interno/v1/*`, token
   `PETRA_INTERNO_TOKEN` (lo carga Fabricio en Render), contratos con
   modelos tipados y versión en la URL.
2. **Panel como cliente:** reemplazar los ~60 imports de código de bots y
   las escrituras de las 15 tablas compartidas por llamadas a la API.
   Por grupos de pantallas, un PR por grupo.
   - ✅ 2.1: base `app/interno.py` (token + cliente: red privada de Render
     `http://<servicio>:10000`, si no conecta la URL pública). Propietarios
     expone `/interno/v1/seguimiento/<id>/marcar|limpiar`; el panel ya no
     escribe las etapas del embudo directo. Despliegue: primero
     propietarios (deploy manual), después el panel.
   - ✅ 2.2: `POST /interno/v1/plantillas/enviar` en propietarios (envío
     Kapso, dedupe por teléfono+conjunto, marca la etapa, registra el wamid
     en `petra_bienvenidas_enviadas`; >5 envíos en segundo plano). El panel
     (`enviar-etapa`) solo resuelve plantilla, número y variables.
   - ✅ 2.3: difusiones del panel (`v2/difusiones/confirmar`) por la misma
     ruta (sin dedupe; el texto queda en `propietarios.mensajes`). Más de 5
     envíos salen en segundo plano cada 2 s.
   - ✅ 2.4: API interna del bot QR (`app/petra_visitante/interno.py`):
     conjuntos (crear/editar/borrar, pasos del QR) e inmuebles (crear,
     editar, alternar activo/inmobiliaria, gestión Petra, borrar). Primero
     se despliega la API; el panel la usa en el PR siguiente (el bot tarda
     más en desplegar que el panel).
   - ✅ 2.5: el panel crea/edita/borra conjuntos e inmuebles y marca los
     pasos del QR por la API del bot; "datos confirmados" va a
     propietarios. Se borra `/_admin/sembrar-propietarios-dummy` (pisaba
     teléfonos reales; era una herramienta de staging).
   - ✅ 2.6: API del bot para acciones del panel (`app/bot_petra/interno.py`):
     estados de oportunidad, caso, visita, error, autorización, anuncio,
     mandato, oferta y pago; agentes (avanzar, eliminar, pausar bot,
     reenviar último paso, pedir corregir, revertir capacitación) y correr
     el cron de capacitación. Solo API; el panel la usa en 2.7.
   - ✅ 2.7: el panel usa la API 2.6 (ya no escribe casos, visitas,
     anuncios ni metadata de agentes, ni importa petra_core / scheduler /
     router para esas acciones). Si el bot no responde: flash de error.
   - ✅ 2.8: API del bot para la configuración de agentes
     (`app/bot_petra/interno_config.py`): textos editables, mensajes
     extra, reglas de nudges (y correrlas), botones por estación,
     simulador y briefing. Los cachés viven en el bot, así que un cambio
     se ve al instante. Solo API; el panel la usa en 2.9.
   - ✅ 2.9: el panel usa la API 2.8 (textos, mensajes extra, nudges,
     botones, simulador, briefing, nudges manuales y reset de agente).
   - ✅ 2.10: API del bot (`app/bot_petra/interno_operacion.py`): kits
     (despachado, QR cargado, guía), citas, inmuebles Petra (estado, fotos,
     notas), disparadores (reprogramar/ejecutar), estado del scheduler y
     smoke de WhatsApp. Solo API; el panel la usa en 2.11. Arregla de paso
     que cambiar la hora de un disparador en panel.soypetra.com no
     reprogramaba el cron del bot, y que "Salud" miraba el scheduler del
     panel (que no corre) en vez del del bot.
   - ✅ 2.11: el panel usa la API 2.10 (kits, citas, inmuebles Petra,
     disparadores, estado del scheduler, smoke WA). La config de Kapso
     pasa a la capa base (`app/kapso_config.py`); el panel ya no importa
     `petra_kapso`. El envío de plantilla de prueba lo hace propietarios
     (`POST /interno/v1/plantillas/prueba`). Despliegue: propietarios a
     mano, el panel solo.
   - ✅ 2.12: `GET /interno/v1/config/vista` en el bot (textos, reglas de
     nudges y presets del simulador). Solo API; el panel la usa en 2.13 y
     con eso deja de importar código del bot.
   - ✅ 2.13: la home del panel y v2/automatizaciones leen `/config/vista`.
     El panel ya no importa código del bot ni de propietarios; lo vigila
     el contrato `panel-aislado` de `.importlinter`. Única excepción
     pendiente: los runners de evals (`app.evals*`) corren dentro del
     panel; deberían pedirse al bot.
   - ✅ 2.14: el panel lee las etapas del embudo de
     `propietarios.seguimiento` (JOIN `sg`), no de las columnas viejas de
     `inmuebles_visitante`. Ya nadie las lee: la 016 borra triggers y columnas.
   - ✅ 2.15: migración 016 borra los triggers de la 007 y las 7 columnas
     viejas de `inmuebles_visitante`. El cron de propietarios crea la fila de
     seguimiento si falta (antes la creaba el trigger al insertar).
     `schema.sql` solo crea esas columnas en una DB nueva, antes de la 016.
   - ✅ 2.16: `POST /interno/v1/contactos/<id>/responder` en el bot (respuesta
     manual del panel por WhatsApp). Solo API; el panel la usa en 2.17 y
     con eso deja de escribir en `qr.mensajes`.
   - ✅ 2.17: el panel responde a contactos por esa API. Ya no escribe en
     `qr.mensajes` (la 017 quita el permiso y el puente de la 014).
   - ✅ 2.18 (migración 017): sin puente `mensajes_puente`; `qr.mensajes` es
     solo del bot QR y `public.mensajes` es de solo lectura para propietarios
     y panel. Se inhabilitó (410) la campaña vieja `enviar-pregunta-reactivacion`
     del panel, que enviaba WhatsApp directo.
   - ✅ 2.19 (migración 018): se borra la vista `public.meta`; cada servicio
     usa su `meta`. `schema.sql` solo crea `meta` en una DB nueva.
   - ✅ 2.20: API de evals en el bot (`/evals/casos`, `/evals/correr`,
     `/evals-e2e/correr`). El panel la usa en 2.21 y se quita la excepción de
     `.importlinter`.
   - ✅ 2.21: el panel pide los evals al bot. `.importlinter` sin
     excepciones: el panel no importa nada del bot ni de propietarios.
   - ✅ 2.22: el bot QR ya no tiene `/webhook/kapso` ni puede correr los
     crons de propietarios (se quitó `PROPIETARIOS_ENABLED`). Kapso apunta
     solo a petra-propietarios-prod (verificado). Contrato `qr-aislado` en
     `.importlinter`.
3. **Eventos entre bots** (*outbox*): **pospuesto, no hace falta hoy**.
   El único flujo QR → Propietarios ("QR registró un inmueble" →
   bienvenida/pipeline) ya funciona sin acoplar código: el cron de
   propietarios lee `public.inmuebles_visitante` (tabla compartida) y crea
   su fila en `propietarios.seguimiento`. Retomar si aparece un flujo que
   necesite reacción inmediata o que el receptor no pueda deducir leyendo
   tablas compartidas (entonces: tabla `eventos` en el schema del emisor +
   consumidor en el receptor; Postgres alcanza).

**Estado Fase 2 (2026-12-03): cerrada.** Contratos en `.importlinter`:
`propietarios-aislado`, `panel-aislado` (sin excepciones) y `qr-aislado`.
Cada servicio escribe solo en su schema y en `public`; lo demás va por
`/interno/v1`. Pendiente del lado de Fabricio: `ENABLE_PANEL=0` en el bot.

### Fase 3 — Operación independiente (riesgo bajo, ~3 PRs)

- ✅ 3.1: test de contrato `tests/test_contrato_interno.py`: lee (AST) cada
  llamada del panel a `/interno/v1` y verifica que la ruta+método exista en
  la app real del bot QR o de propietarios.
- ✅ 3.2: `app/observabilidad.py` en los 3 servicios: `X-Request-ID` por
  request (se hereda entre servicios vía `interno.llamar`, y el receptor lo
  loguea en `[interno] ... rid=`). Sentry se activa solo con `SENTRY_DSN`
  (tag `service`, `request_id`, sin PII).
- ✅ 3.3: `python -m app.migraciones --predeploy` (Pre-Deploy Command del
  bot: si una migración falla, Render no publica el deploy) y Build Filters
  por servicio en `docs/render-filtros.json` (validados por
  `tests/test_render_filtros.py`). Pasos del dashboard: sección
  "Configuración de Render" abajo.

- CI por servicio (tests propios + tests de contrato de la API interna).
- Sentry con `service` por servicio y `request_id` propagado entre
  servicios.
- En Render: Auto-Deploy "after CI checks pass" en los 3 + Build Filters
  por carpeta + Pre-Deploy Command de migraciones.

#### Configuración de Render (la hace Fabricio en el dashboard)

El MCP de Render no puede cambiar estas opciones. Settings > Build & Deploy
de cada servicio:

| Servicio | Auto-Deploy | Pre-Deploy Command | Build Filters |
|---|---|---|---|
| `petra-inmuebles-prod` | After CI checks pass | `python -m app.migraciones --predeploy` | Ignored paths de `petra-inmuebles-prod` |
| `petra-panel-prod` | After CI checks pass | (vacío) | Included paths de `petra-panel-prod` |
| `petra-propietarios-prod` | After CI checks pass (hoy apagado) | (vacío) | Included paths de `petra-propietarios-prod` |

Las listas exactas están en `docs/render-filtros.json`. Además, en el bot:
`ENABLE_PANEL=0` (el panel ya vive en `petra-panel-prod`) y, si se quiere
Sentry, `SENTRY_DSN` en el env group `petra-shared-secrets`.

Rollback: borrar el Pre-Deploy Command o los Build Filters (vuelve a lo de
antes). El arranque del bot sigue aplicando schema.sql + migraciones igual
(idempotente), así que el pre-deploy es una red extra, no un reemplazo.

### Fase 4 — Separar repos

Cada servicio con su repo privado: `petra-inmuebles` (bot QR, dueño del
schema), `petra-propietarios`, `petra-panel`.

- ✅ 4.1: `contrato/interno_v1.json`: rutas `/interno/v1` que usa el panel,
  copia idéntica en los 3 repos. El repo que sirve una ruta prueba que
  exista; el panel prueba que no llame nada fuera del contrato.
- ✅ 4.2: repos nuevos con historial (`git filter-repo` por rutas), CI propio
  (pytest + import-linter), `CLAUDE.md` y `COMUN.md`. El código común
  (`db.py`, `schema.sql`, `migraciones/`, `interno.py`, `observabilidad.py`,
  `kapso_config.py`, `panel/flags.py`, `petra_wa.py`) se **copia**; el dueño
  es `petra-inmuebles` y `scripts/comparar_comun.sh` muestra diferencias.
  (Reemplazado el 2026-12-21 por la librería `petra-comun`: sin copias.)
  Mismos módulos y start commands: nada cambia en Render salvo el repo.
- ✅ 4.3 (2026-12-03): crear los repos vacíos y privados, dar acceso a la app de
  Claude y a Render, y en Render cambiar el repo de `petra-propietarios-prod`
  y `petra-panel-prod` (Settings → Repository) y borrar sus Build Filters.
  Sin servicios nuevos: mismas variables, dominio y webhook de Kapso.
  Rollback = volver a apuntar al repo `petra-inmuebles`.
- ✅ 4.4 (2026-12-10): borrado de `petra-inmuebles` el código de panel y
  propietarios. El contrato se sigue copiando entero, pero aquí solo se
  prueban las rutas del bot QR.

---

## Decisiones que necesito de Fabricio

1. ✅ **`inmuebles_visitante` se parte** (decidido 2026-12-02):
   - Se queda en QR con los datos del inmueble (conjunto, tipo, nro,
     operación, habitaciones, baños, m², precio, teléfono, activo).
   - Nueva tabla de Propietarios `seguimiento` (inmueble_id,
     bienvenida_at, ofrecer_petra_at, ofrecer_credito_at, mandato_at,
     mandato_nota, datos_pedidos_a_propietario_at, gestionado_por_petra).
   - Migración en Fase 1: crear tabla nueva, copiar datos, el cron del
     pipeline escribe en la nueva, después se borran las columnas viejas.
   - Paso 1 hecho (migración 007): `propietarios.seguimiento` creada y
     copiada (incluye también `datos_confirmado_at`; `gestionado_por_petra`
     se queda en QR porque lo escribe el bot al dar de alta). Dos triggers
     mantienen iguales la tabla nueva y las columnas viejas mientras el
     panel siga usándolas. Paso 2: propietarios usa `seguimiento`. Paso 3
     (Fase 2, con el panel por API): borrar triggers y columnas viejas.
2. ✅ **`petra-social-api` sí usa la DB** (confirmado 2026-12-02): solo
   `soy_petra_social_tokens`. Entra en Fase 1 como schema `social`.
3. **Congelamientos:** durante cada PR de Fase 0/1, el módulo que se mueve
   no recibe otros cambios (dura lo que dura ese PR).

## MCP (`app/petra_mcp.py`) — decidido 2026-12-02

Vive con el bot QR y lo mantiene el agente del bot QR. Todas las tablas que
toca son del QR (`petra_contactos`, `petra_contacto_roles`,
`conjuntos_visitante`, `qr.petra_agente_conjuntos`, `qr.petra_conjunto_media`).
Es la puerta controlada para que un agente de Claude chat modifique datos:
no se conecta Claude directo a Postgres (SQL libre, sin reglas de negocio,
sin rollback). Si en el futuro necesita datos de otro servicio, los pide a
la API interna de ese servicio (Fase 2), nunca leyendo su tabla.

## Hallazgo lateral

`petra_bienvenidas_enviadas` tiene 84 filas y ~380 mil updates: el cron
`_reconciliar_bienvenidas` reescribe todas las filas cada minuto aunque no
cambien. Arreglarlo (escribir solo si cambia) baja carga en una DB chica.

## Estimación

| Fase | PRs | Riesgo |
|---|---|---|
| 0 | ~8 | Bajo |
| 1 | ~6 | Medio |
| 2 | ~8 | Medio-alto |
| 3 | ~3 | Bajo |
| 4 | 2–3 + cambio en Render | Bajo (con rollback) |

## Qué hago yo vs. Fabricio

- **Yo:** PRs, migraciones, verificar logs/deploys/DB tras cada paso,
  confirmar que crons y webhooks corren en un solo lugar.
- **Fabricio:** OK de cada merge, decisiones de arriba, crear repos y
  servicios en Render, cargar tokens/secretos (nunca por chat), mover
  dominio.
