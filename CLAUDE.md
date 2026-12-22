# CLAUDE.md — notas para futuros Claudes

## Reglas de Fabricio
- Explicaciones breves en español simple.
- Nada entra a `main` sin OK explícito.
- Nunca pedirle tokens, contraseñas o llaves por chat.
- El bot principal (Petra +573001278631 / nuevo +573001301331) **no se toca** y no debe aparecer en tests ni whitelists.

## Código común → repo `fabricio754/petra-comun`

`db.py`, `interno.py`, `observabilidad.py`, `kapso_config.py`, `panel/flags.py`, `petra_wa.py`, `schema.sql`, `migraciones/*.sql` y `contrato/interno_v1.json` viven en la librería **petra-comun** (fijada por commit en `requirements.txt`). Aquí `app/db.py` & cía. son alias de una línea: `from app import db` sigue funcionando. **No edites lo común en este repo**: PR en petra-comun → OK de Fabricio → subir el commit en `requirements.txt` (primero este repo, que aplica las migraciones comunes; después propietarios y panel). Desde la 037 (petra-comun 1.0.8), **propietarios aplica sus propias migraciones** (`app/propietarios/migraciones/` en petra-propietarios): una tabla o un flag nuevo de propietarios va en ese repo, no en petra-comun. Volver atrás = bajar el commit. Render instala con el build normal (`pip install -r requirements.txt`): las variables `GIT_CONFIG_COUNT/KEY_0/VALUE_0` del servicio le pasan a git la llave `GH_TOKEN_COMUN` (env group) como credencial, sin escribirla en ningún archivo; en sesiones de Claude, adjuntá petra-comun con `add_repo` para instalarla.

## ⚠ schema.sql NO corre sobre una DB vacía

`app/db.py:_asegurar_pool` ejecuta todo `app/schema.sql` en un solo `conn.execute(f.read())` al arrancar el pool. En prod funciona porque las tablas ya existen desde migraciones manuales previas, pero **sobre una DB vacía revienta**:

- Hay `ALTER TABLE` / `FOREIGN KEY` antes del `CREATE TABLE` de la misma tabla (ej. `conjuntos_visitante` se referencia en ~línea 186 pero se crea en ~línea 1797).
- Operaciones sobre tablas que nunca se crean (ej. `contactos` en ~línea 2329).
- Insertos dummy con FK que fallan si el conjunto referenciado fue eliminado por el admin.

**Consecuencia:** no se puede spinup un ambiente dev/staging desde cero sin aplicar migraciones manuales. Tampoco se puede testear schema.sql en CI.

**Solo un servicio aplica `schema.sql`:** env `APLICAR_SCHEMA` (default `1`). El bot QR (`petra-inmuebles-prod`) lo aplica; panel y propietarios corren con `APLICAR_SCHEMA=0`. La aplicación toma un advisory lock (`pg_advisory_xact_lock`) para que dos instancias no la corran a la vez. Plan completo de separación: `docs/plan-separacion-repos.md`.

**Pre-deploy:** `python -m app.migraciones --predeploy` hace lo mismo que el arranque (lock + schema.sql + migraciones + permisos) pero sale con error si una migración falla, así Render no publica el deploy. Config de Render por servicio (Auto-Deploy, Pre-Deploy, Build Filters): `docs/plan-separacion-repos.md` sección "Configuración de Render" y `docs/render-filtros.json` (si agregás un import nuevo al panel o propietarios, `tests/test_render_filtros.py` te avisa qué sumar).

**Cambios NUEVOS de schema → `petra_comun/migraciones/NNN_descripcion.sql` en petra-comun** (versionadas, se aplican una vez, registradas en `schema_migraciones`). No edites migraciones ya aplicadas. `schema.sql` queda como legado.

**Si vas a modificar `schema.sql`:**
- Usa `CREATE TABLE IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`.
- Los INSERTs dummy deben validar con `WHERE EXISTS (SELECT 1 FROM tabla_padre WHERE id = ...)` para tolerar eliminaciones.
- No asumas que puedes probarlo contra DB vacía.
- Tablas de servicio (movidas a `panel`/`propietarios`/...; en `public` son vistas): nada de `ALTER TABLE`/`CREATE INDEX` directo. Usá `SELECT petra_ddl('tabla', 'ALTER TABLE %s ...')` en schema.sql o `db.tabla_real(conn, 'tabla')` en Python. Lista en `tests/test_fronteras.py`.
- Si `schema.sql` falla, el bot arranca igual (savepoint) y deja `[schema.sql] FALLÓ` en logs.

**Si querés arreglarlo** (ordenar + agregar tablas faltantes para que funcione en DB vacía): es ~2-4h de cirugía. Hacelo en sesión dedicada, con staging, no mezclado con features.

## Normalización de teléfonos

Desde noviembre 2026, un trigger Postgres (`trg_normalizar_telefono_co`) normaliza automáticamente `inmuebles_visitante.propietario_telefono` a formato `57XXXXXXXXXX` en todo INSERT/UPDATE. **No hace falta normalizar en Python** antes de persistir: la DB lo hace.

Al LEER o comparar teléfonos, podés asumir que la columna ya está en formato con prefijo `57`. Los teléfonos que vienen de Kapso/Meta por webhook ya vienen con `57`, así que match exacto funciona.

## Rama y branch rules

- Desarrollo: ramas `claude/*` activas del momento. Todo va directo a PR contra `main`.
- Push directo a `main` **está bloqueado**. Requiere PR + check `evals` verde.
- Solo el check `evals` bloquea merge. Workflows viejos no relacionados pueden estar rojos.
- La rama `develop` fue eliminada el 2026-12-01 (staging se apagó, ver más abajo). Si la ves resurgir, es un error.

## ⚠ Fase 4: panel y propietarios tienen su propio repo

Desde el 2026-12-03 `petra-panel-prod` despliega desde `fabricio754/petra-panel` y `petra-propietarios-prod` desde `fabricio754/petra-propietarios`. El código de panel y propietarios se borró de este repo en el paso 4.4 (2026-12-10). Cambios de panel/propietarios → PR en su repo.

El código común y `contrato/interno_v1.json` viven en `petra-comun` (ver arriba); los 3 repos la usan fijada por commit. Ya no hay copias ni `comparar_comun.sh`. Ruta interna nueva: PR en petra-comun (contrato) → subir el commit primero en el repo que **sirve** la ruta, deploy live, después en el que la **usa**.

## Media de Petra Inmobiliaria (repo privado petra-inm)

Fotos, videos y documentos de conjuntos (`qr.petra_conjunto_media`) viven en `fabricio754/petra-inm` (privado, rama `videos`, carpeta `conjuntos/<codigo>/`), **separado de Soy Petra** (`petra-videos`). Código: `app/media_inm.py`.
- La app los sirve en `https://petra-inmuebles.onrender.com/inm-media/<ruta>` (proxy con token); esa es la URL guardada en la DB (migración 019).
- Env: `INM_MEDIA_TOKEN` (fine-grained, solo petra-inm, Contents RW), `INM_MEDIA_REPO`, `INM_MEDIA_BRANCH`.
- Respaldo de lectura: si petra-inm falla, sirve la copia de `petra-videos@videos` (log `[inm-media] servido desde el repo viejo`). Las subidas van **solo** a petra-inm; `borrar_media` nunca toca petra-videos.
- `conjuntos/` sigue en petra-videos como respaldo hasta que Fabricio decida borrarlo. Nunca subas material INM a petra-videos.

## Arquitectura: servicios en Render

Este repo tiene un solo entry point de Flask: `app/server.py:app` — bot QR (webhooks WhatsApp/Meta, ~20 crons, MCP en `/mcp`, API interna `/interno/v1`). El bot propietarios y el panel viven en `petra-propietarios` y `petra-panel`.

Servicios activos en Render (todos rama `main`, misma DB `petra-db-prod`):
- `petra-inmuebles-prod` — bot QR. petra-inmuebles.onrender.com. Auto-deploy: after CI checks pass. Pre-deploy: `python -m app.migraciones --predeploy`. **Único que aplica `schema.sql` y las migraciones comunes** (las de propietarios las aplica petra-propietarios desde la 037).
- `petra-propietarios-prod` — bot propietarios. Repo `petra-propietarios`. Auto-deploy: after CI checks pass. `PETRA_PIPELINE_INMUEBLES_PAUSADO=1`.
- `petra-panel-prod` — panel. panel.soypetra.com. Repo `petra-panel`. Auto-deploy: after CI checks pass.
- `petra-social-api-prod` — API redes (repo `petra-videos`, Node).
- `petra-web-prod` — landing soypetra.com.
- Postgres `petra-db-prod` — única DB. Backup = Point-in-Time Recovery (3 días).

**Variables de entorno en Render:** las cambia Fabricio (o su Claude Chat con navegador). Claves y tokens nunca pasan por este chat. Secretos compartidos en el env group `petra-shared-secrets` (linkeado a bot, propietarios y panel).

## Un usuario de DB por servicio (migración 011)

- Schemas por dueño: `qr`, `propietarios`, `panel`, `social`. En `public` quedan vistas con el nombre viejo.
- Roles: el bot QR usa el usuario dueño; `petra_prop`, `petra_panel`, `petra_social` para los demás.
- Cada servicio elige su rol con env `PETRA_DB_ROL=<rol>`. La clave sale de `PETRA_DB_PASS_PROP/_PANEL/_SOCIAL`. Rollback = borrar `PETRA_DB_ROL`.
- Al arrancar, el bot corre `public.petra_permisos()`: cada rol escribe en su schema y en las tablas de `public`; solo lee lo de otros servicios. Si agregás una tabla nueva a un schema de servicio, los permisos se recalculan en el próximo arranque del bot.
- Migraciones comunes aplicadas en prod: 001–037. Desde la 037 el usuario del bot hereda `petra_prop` (para que `petra_permisos()` ajuste y lea las tablas que crea propietarios), y `petra_prop` puede crear en su schema y registrar flags sin poder prenderlos (sin permiso sobre `activo`). Plan completo y fases que faltan: `docs/plan-separacion-repos.md`.
- `mensajes` y `meta` están partidas por servicio (014/015). Escribí con `db.tabla_mensajes(conn, tipo)` / `db.tabla_meta(conn, servicio)`. `public.mensajes` es vista de solo lectura (017); `public.meta` ya no existe (018).
- Etapas del pipeline de propietarios viven en `propietarios.seguimiento` (PK `inmueble_id`); las columnas viejas de `inmuebles_visitante` se borraron (016).

## Panel aislado (Fase 2)

El panel no importa código del bot QR ni de propietarios (contrato `panel-aislado` en `.importlinter`, lo valida pytest). Para leer config o hacer acciones del bot usa la API interna `/interno/v1/*` (`app/interno.py:llamar`, Bearer `PETRA_INTERNO_TOKEN`; en el panel `_qr_api` / `_qr_ok`). Cambios que tocan bot + panel van en dos PR: primero la API en el bot (esperar que esté live), después el panel. Los evals también corren en el bot (`/interno/v1/evals*`).

**Observabilidad (Fase 3.2):** `app/observabilidad.py`. Cada request tiene `X-Request-ID` y `interno.llamar` lo propaga: para seguir una acción del panel en el bot, buscá `rid=<id>` en los logs. Sentry se activa con la env `SENTRY_DSN` (la pone Fabricio).

Servicio apagado:
- `petra-staging` — suspendido el 2026-12-01. Tenía la rama `develop` y compartía DB con prod (riesgo real). Lo cerramos porque CI (pytest + evals + Claude Approvals) atrapa lo que antes probábamos ahí, y porque un error en staging volteaba prod.

Dominios: todo cuelga de `soypetra.com` (DNS en Squarespace Domains).

## Scheduler

Los crons del bot QR (`app/scheduler.py`) corren en `petra-inmuebles-prod`; los de propietarios (`app/propietarios/scheduler.py`) solo en `petra-propietarios-prod` (el bot QR no los importa: contrato `qr-aislado`). Ya no hay staging, así que no hay que preocuparse por doble-firing.

Si alguna vez resucitamos staging (ver sección de abajo), **asegurarse** de que:
- `MODO_STAGING=1` en staging para que no dispare crons (es lo que leen `app/scheduler.py` y `app/propietarios/scheduler.py`; `SCHEDULER_ENABLED` no existe en el código).
- DB separada (o whitelist aislada) para no voltear prod.

## Feature flags

El proyecto ya tiene un sistema de feature flags DB-driven. **No inventes uno nuevo con env vars.**

- Implementación: `app/panel/flags.py` (`flag()`, `cache_bust()`).
- Cachea 30 segundos para no hammer DB.
- Tabla: `petra_flags` (columnas: nombre, activo, categoria, descripcion, updated_at).
- UI: `/panel/petra/flags` en el panel admin — toggle con PIN.

**Uso típico desde cualquier módulo:**
```python
from app.panel.flags import flag
if flag("nuevo_flujo_anunciantes"):
    # código nuevo
else:
    # código viejo
```

(El import viejo `from app.petra_panel import _flag` sigue funcionando por re-export, pero preferí el nuevo.)

**Para agregar un flag nuevo:**
1. `INSERT INTO petra_flags (nombre, activo, categoria, descripcion) VALUES (...)` en una migración, O
2. Usarlo directo con `flag("X", default=False)` — si no existe en DB, devuelve el default.

Después de un toggle manual en DB, llamar `cache_bust()` o esperar 30s.

## Si querés resucitar staging

No tenemos staging. Si en algún momento hace falta uno (para probar algo que CI no puede cubrir):

1. Levantar servicio nuevo en Render apuntando a una rama `staging` (no `develop`, está muerta).
2. **DB separada** — no compartir con prod. Crear `petra-db-staging` o usar PR previews.
3. `MODO_STAGING=1` en staging (apaga los crons, activa el router staging y marca banners).
4. En prod, setear `PETRA_STAGING_URL=https://<nueva-staging>.onrender.com` y `PETRA_PILOTO_WHITELIST=<telefonos>` solo si querés redirigir tráfico de prueba.
5. **Nunca** poner el bot principal (+573001278631 / +573001301331) en la whitelist.

Antes de hacerlo, preguntate si no alcanza con tests + CI + rollback. La respuesta casi siempre es que alcanza.

## Mapa de módulos y estado de modularización

El código está medio modularizado. Objetivo: una carpeta por bot + una
por panel. Extracción incremental, un PR por pedazo.

**Servicio propietarios (`app/propietarios/`)** — ya extraído (fase 0, 0.6):
`server.py` (entry point), `scheduler.py` (3 crons Kapso), `petra_kapso.py`, `asistente.py`.
Los nombres viejos (`app.petra_kapso`, `app.asistente`, `app.scheduler_propietarios`,
`app.propietarios_server`) son alias del mismo módulo. No puede importar nada del bot QR
ni del panel: lo valida `.importlinter` en pytest.

**Módulos planos (en `app/`):**
- `server.py` — Flask app, registra blueprints.
- `db.py` — pool Postgres + schema.sql loader.
- `scheduler.py` — crons (solo prod).
- `whatsapp.py` — cliente WhatsApp Meta API.
- `petra_wa.py` — integración Kapso.
- `petra_kapso.py` — webhooks Kapso.
- `webhook_worker.py` — spool de mensajes entrantes.
- `tools.py` — rutas `/tools`.
- `asistente.py` — asistente de borradores.
- `metricas.py` — métricas.

**Bot Petra (lógica del bot principal, hoy disperso):**
- `petra.py` — rutas públicas `/petra`.
- `petra_core.py` — flujo registro propietario.
- `petra_router.py` — ruteo de mensajes.
- `petra_match.py` — match propietario/visitante.
- `petra_mcp.py` — MCP server.
- `petra_agents/` — agentes de conversación.
- `petra_visitante/` — módulo de visitantes QR.
- → destino: `app/bot_petra/` (hoy stub con docstring).

**Panel admin (hoy un solo archivo gigante):**
- `petra_panel.py` — **11,544 líneas**. Todo el panel `/panel/petra/*`.
- → destino: `app/panel/{flags,deploys,broadcasts,agentes,conjuntos}/`.

**Bots nuevos (stubs preparados, sin lógica):**
- `app/bot_anunciantes/` — captación de anunciantes.
- `app/bot_verificador/` — validación de identidad vía Auco.
- `app/bot_interesados/` — leads desde QR/link.

**Reglas al mover código:**
1. Un PR por pedazo. No big-bang refactors.
2. Re-exportar lo movido desde la ubicación vieja para no romper imports.
3. Mantener url_prefix de las rutas.
4. CI (pytest + evals) verde antes y después.
5. Probar la ruta migrada en el panel real antes de borrar la ubicación vieja.

## Rollback de deploys en Render

Si un deploy rompe prod:
1. Dashboard de Render → servicio `petra-inmuebles-prod` → tab **Deploys**.
2. Encontrar el último deploy que decía **Live** antes del malo.
3. Click en los 3 puntitos → **Rollback to this deploy**.
4. ~30 segundos y vuelve la versión anterior.

**Sirve cuando** un merge a main pasa CI pero rompe algo que CI no detectó (ej. interacción con Kapso, UI rota en el panel, caso edge no cubierto por tests).

**No sirve para** rollback de DB — si el deploy malo escribió basura en la base, el rollback de código no la limpia. Para eso usar Point-in-Time Recovery (3 días de ventana).

## Cambios que tocan más de un repo

Hay 3 repos: `petra-inmuebles` (bot QR + código común), `petra-propietarios` y `petra-panel`. Una sesión de Claude Code solo tiene el repo con el que se abrió.

- Cambio de un solo servicio (la mayoría): se hace en la sesión de ese repo.
- Cambio que toca dos repos (ej. botón del panel que necesita una ruta nueva del bot), o código común (`db.py`, migraciones, `petra_wa.py`…):
  - Si esta sesión **no** tiene el otro repo: pedile acceso con la herramienta `add_repo` (owner `fabricio754`, access `push`), clonalo y registralo. Si no podés, avisale a Fabricio qué parte falta y en qué repo, y hacé solo la tuya.
  - Orden: primero el repo que **sirve** la ruta o es dueño del código (bot/propietarios, o `petra-inmuebles` para lo común) → PR → deploy live. Después el repo que la **usa** (panel). Lo común: PR en petra-comun y subir el commit en `requirements.txt` (este repo primero).
  - Nunca mergees el lado del panel antes de que la ruta esté live en el otro servicio.
