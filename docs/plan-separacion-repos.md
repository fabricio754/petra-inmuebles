# Plan: separar petra-inmuebles en 3 repos

Fecha: 2026-12-02 · Estado: propuesta, pendiente OK de Fabricio.

## Objetivo

Que cada servicio de Render tenga su propio repo, su propio CI y su propio
agente, sin pisarse:

| Servicio Render | Repo destino | Qué contiene |
|---|---|---|
| `petra-inmuebles-prod` | `petra-inmuebles` (se queda) | Bot QR (Meta) + ~20 crons |
| `petra-propietarios-prod` | `petra-propietarios` (nuevo) | Bot Petra (Kapso) + 3 crons + asistente |
| `petra-panel-prod` | `petra-panel` (nuevo) | Panel admin `/panel/petra/*` |
| — | `petra-comun` (nuevo) | Código compartido: DB, flags, clientes WhatsApp/Kapso, schema |

## Diagnóstico (por qué no se puede copiar y pegar hoy)

Hoy los 3 entry points cargan 42 archivos en común (~34 mil líneas).
Las uniones que lo causan:

1. **`scheduler.py` es uno solo** (1.734 líneas). Mezcla crons del bot QR y
   de Kapso → propietarios arrastra `petra_core` y todo `petra_agents/`.
2. **El panel llama funciones de los bots directamente** (~60 imports):
   envía mensajes (`petra_wa`, `petra_kapso`), corre el simulador, nudges,
   capacitación, briefing, evals, kits, botones. Al separar, el panel no
   puede importar código de otro repo: tiene que pedírselo al bot por HTTP.
3. **`asistente.py` importa `petra_panel._flag`** → propietarios carga el
   panel entero (11.500 líneas) solo por un flag.
4. **`db.py` importa `petra_visitante.router`** (refresco de caché de
   conjuntos) → la DB depende del bot QR.
5. **Los 3 servicios corren `schema.sql` al arrancar** contra la misma DB.

## Reglas de la migración

- Un PR por paso, CI verde antes y después, nada a `main` sin OK.
- Cada paso se puede revertir solo (rollback de Render o revert del PR).
- Mientras se mueve un módulo, nadie más edita ese módulo (congelamiento
  corto, solo durante ese PR).
- Bot principal (+573001278631 / +573001301331) no se toca.

---

## Fase 0 — Desenredar dentro del mismo repo (sin riesgo de infra)

Todo pasa en `petra-inmuebles`. Al final de esta fase, cada servicio
importa solo su carpeta + `app/comun/`. Separar repos después es mecánico.

| # | PR | Qué hace | Riesgo |
|---|---|---|---|
| 0.1 | Un solo dueño del schema | Env `APLICAR_SCHEMA` (default 1). Panel y propietarios con `0`. Solo el bot QR corre `schema.sql`. | Bajo |
| 0.2 | Flag del asistente | `asistente.py` usa `app.panel.flags.flag` en vez de `petra_panel._flag`. | Muy bajo |
| 0.3 | DB sin bot | `db.py` deja de importar `petra_visitante`; el refresco de caché se registra como hook desde el bot. | Bajo |
| 0.4 | Partir scheduler | `scheduler.py` → `scheduler_qr.py` + `scheduler_propietarios.py` + helpers comunes. | Medio |
| 0.5 | Carpeta común | Crear `app/comun/` con `db.py`, `flags.py`, `metricas.py`, clientes Meta/Kapso de bajo nivel. Re-exportar desde la ubicación vieja. | Medio |
| 0.6 | Carpeta propietarios | Mover `petra_kapso.py`, `petra_wa.py`, `asistente.py`, `scheduler_propietarios.py`, `propietarios_server.py` → `app/propietarios/`. | Medio |
| 0.7 | API interna en bots | Endpoints `/interno/*` en bot QR y propietarios (token compartido `PETRA_INTERNO_TOKEN`) para cada acción que hoy el panel importa: enviar mensaje, simulador, nudges, capacitación, briefing, kits, evals, botones, Kapso. | Medio |
| 0.8 | Panel usa la API | Reemplazar los ~60 imports del panel por llamadas a `/interno/*` (cliente `app/panel/cliente_bots.py`). Lecturas de datos siguen yendo directo a la DB. Varios PRs, por grupos de pantallas. | **Alto** (el más largo) |
| 0.9 | Candado en CI | `import-linter` en pytest: propietarios y panel solo pueden importar `app.comun` + su carpeta. Si alguien re-enreda, CI falla. | Bajo |

Salida de Fase 0: `tests/test_smoke.py` levanta cada entry point y el
linter confirma 0 imports cruzados.

## Fase 1 — Extraer `petra-comun`

1. Crear repo privado `fabricio754/petra-comun` con `app/comun/` + `schema.sql`
   (con historial, vía `git filter-repo`).
2. Empaquetarlo (`pyproject.toml`), versionar con tags (`v0.1.0`…).
3. `petra-inmuebles` lo instala con
   `pip install git+https://github.com/fabricio754/petra-comun@v0.1.0`.
   Requiere un token de GitHub de solo lectura en Render — **lo carga
   Fabricio en el dashboard**, nunca por chat.
4. Regla: cambiar `petra-comun` = PR ahí + subir tag + PR en cada repo que
   quiera la versión nueva. Cada servicio se actualiza cuando quiere.

## Fase 2 — Repos nuevos y cambio en Render

Por cada servicio (primero **propietarios**, después **panel**):

1. Crear repo con historial de su carpeta (`git filter-repo`), su
   `requirements.txt`, sus tests, su CLAUDE.md y su workflow de CI.
2. Crear servicio nuevo en Render apuntando al repo nuevo
   (`petra-propietarios-v2`, `petra-panel-v2`), mismas env vars,
   `APLICAR_SCHEMA=0`. Auto-deploy "after CI checks pass".
3. Verificar en paralelo con tráfico de prueba.
4. Cambio:
   - Propietarios: en Kapso cambiar URL del webhook al servicio nuevo;
     apagar crons del viejo.
   - Panel: mover dominio `panel.soypetra.com` al servicio nuevo.
5. Dejar el servicio viejo suspendido 1 semana (rollback = volver a
   apuntar webhook/dominio). Luego borrarlo.

## Fase 3 — Limpiar `petra-inmuebles`

- Borrar `app/propietarios/`, `app/panel/`, `panel_server.py`.
- Quitar flags de transición (`ENABLE_PANEL`, `PROPIETARIOS_ENABLED`).
- Actualizar CLAUDE.md de cada repo.

---

## Base de datos (sigue siendo una sola)

- `petra-db-prod` queda compartida. El schema vive en `petra-comun`.
- Solo el bot QR aplica schema al arrancar. A futuro: migraciones con
  numeración (`migrations/001_*.sql`) aplicadas por un job, no al arrancar.
- Cuidado con el límite de conexiones (plan 256 MB): fijar tamaño de pool
  por servicio.

## Orden y tamaño estimado

| Fase | PRs aprox. | Notas |
|---|---|---|
| 0.1–0.3 | 3 chicos | Se pueden hacer ya. |
| 0.4–0.6 | 3 medianos | Congelar scheduler/Kapso mientras tanto. |
| 0.7–0.8 | 5–8 | El grueso. Congelar el grupo de pantallas que se esté migrando. |
| 0.9 | 1 | |
| 1 | 2 | Necesita token GitHub en Render (lo pone Fabricio). |
| 2 | 2 por servicio | Cambio de webhook/dominio en horario de poco tráfico. |
| 3 | 1–2 | |

## Qué hago yo (agente infra) vs. Fabricio

- **Yo:** PRs de código, verificar logs/deploys, env vars por API, chequear
  que webhooks y crons corran en un solo lugar después de cada cambio.
- **Fabricio:** aprobar cada merge; crear repos/servicios nuevos que
  requieran dashboard; cargar tokens/secretos en Render; mover el dominio
  en Render/Squarespace.
