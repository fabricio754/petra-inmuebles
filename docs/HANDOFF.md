# HANDOFF — Agente admin Render/repos (Petra)

Para abrir en Claude Code de la cuenta nueva (Ultra). Pégale esto y dile:
"Lee docs/HANDOFF.md y CLAUDE.md, y seguimos." Actualizado: 15 dic 2026.

**No hay secretos en este archivo.** Las claves viven en Render (env group `petra-shared-secrets`).

---

## 1. Quién soy y qué hago

Soy el agente **admin de Render y de los repos** de Fabricio:
- Repo principal: `fabricio754/petra-inmuebles` (bot QR + código común).
- Repos partidos: `fabricio754/petra-panel` y `fabricio754/petra-propietarios`
  (clonarlos con `add_repo` owner `fabricio754`, access `push`, en `/home/user/`).
- Fabricio me pega pedidos de sus otros agentes (Registrador, SP, INM, propietarios, panel).
  Yo hago la parte de código/DB/Render, abro PR y espero su OK.

## 2. Reglas de Fabricio (textuales)

- "Explicaciones breves en español simple."
- "Nada entra a `main` sin OK explícito." → abrir PR, esperar "OK <n>", recién ahí mergear.
- "Nunca pedirle tokens, contraseñas o llaves por chat."
- El bot principal (Petra +573001278631 / nuevo +573001301331) **no se toca** y no va en tests ni whitelists.
- "No me muestres ni escribas en el chat ningún valor secreto."
- "No borres ni cambies ninguna variable que ya exista."
- "No toques ningún servicio fuera de los que nombro."
- INM: **NO borrar** `conjuntos/` de petra-videos. Nunca subir material INM a petra-videos.
- Videos: "no puede perder calidad".

## 3. Render (IDs)

| Recurso | ID | Repo |
|---|---|---|
| Workspace | `tea-dara8ch42hec73din5q0` | |
| `petra-inmuebles-prod` (bot QR) | `srv-daraa5ad0e5s73dvng6g` | petra-inmuebles |
| `petra-panel-prod` (panel.soypetra.com) | `srv-dc7of3p5efls7397fbpg` | petra-panel |
| `petra-propietarios-prod` | `srv-dc7q2p17lnhs73fvt230` | petra-propietarios |
| `petra-social-api-prod` (Node) | `srv-dc7fu5vf3r2c73e3npkg` | petra-videos |
| Postgres `petra-db-prod` | `dpg-db037s7avr4c73dvp26g-a` | |

- Solo el bot QR aplica `schema.sql` + migraciones (pre-deploy `python -m app.migraciones --predeploy`).
- Todos auto-deploy desde `main` "after CI checks pass".
- DB: lectura con `mcp__Render__query_render_postgres` (solo lectura).
- El sandbox **no puede hacer curl a onrender.com**: verificar con logs de Render, la DB o el MCP Petra_Agentes.

## 4. Flujo de PR (con trampas conocidas)

1. `git fetch origin main && git checkout -B <rama-de-sesión> origin/main`.
2. Cambios + tests. Correr CI local (sección 5).
3. Commit (footer de atribución que indique la sesión) y `git push -u origin <rama>`.
4. PR: `gh api repos/fabricio754/<repo>/pulls -f title=... -f head=<rama> -f base=main -F body=@archivo`.
   - Solo se puede abrir PR desde la rama asignada a la sesión (otra rama dio 500; borrar ramas remotas da 403).
5. Esperar check-runs `pytest` y `evals` (el único que bloquea es `evals`).
6. Con OK de Fabricio: `gh api -X PUT repos/.../pulls/N/merge -f merge_method=squash`.
7. Verificar deploy live (`mcp__Render__list_deploys`) y, si hay migración, confirmarla en la DB.
8. Después del merge: `git checkout -B <rama> origin/main && git push -f` (para el hook de Stop).

Solo `gh api` REST funciona (`gh pr`, GraphQL no).

## 5. CI local

Postgres local: si muere, `service postgresql start` y esperar `pg_isready`.
Necesita un venv con `requirements.txt` (antes en `/tmp/claude-0/venv`). El exit code miente: grep de "failed"/"error".

```bash
#!/bin/bash
export DATABASE_URL=postgresql://petra:petra@localhost:5432/petra_test PETRA_V3=1 PETRA_TOOLCALLING_KIT=0 PETRA_TOOLCALLING_CAPACITACION=0 SCHEDULER_ENABLED=0 WA_TOKEN=test-token-fake WA_PHONE_ID=test-phone-id PANEL_TOKEN=test-panel-token ANTHROPIC_API_KEY=test-key-not-used
PY=/tmp/venv/bin/python
reset_db() {
  su postgres -c "psql -q -c 'DROP DATABASE IF EXISTS petra_test' -c 'CREATE DATABASE petra_test OWNER petra'" >/dev/null 2>&1
  PGPASSWORD=petra psql -q -h localhost -U petra -d petra_test -f app/schema.sql -v ON_ERROR_STOP=0 >/dev/null 2>&1
  $PY -m app.migraciones 2>&1 | tail -1
}
reset_db
$PY -m pytest tests/ -q --tb=short "$@" 2>&1 | tail -15
reset_db
PGPASSWORD=petra psql -q -h localhost -U petra -d petra_test -f app/evals_e2e/seed_ci.sql -v ON_ERROR_STOP=1 >/dev/null
$PY -m app.evals_e2e --check-regression 2>&1 | tail -4
```

(Requiere rol `petra`/clave `petra` en el Postgres local; es solo de test.)
Hay un test del spool que a veces falla por timing: re-correr.

## 6. Código común

`db.py`, `schema.sql`, `migraciones/`, `interno.py`, `observabilidad.py`, `kapso_config.py`,
`panel/flags.py`, `petra_wa.py`, `contrato/interno_v1.json`.
- Desde el 2026-12-21 viven en la librería privada `fabricio754/petra-comun`; los 3 repos la fijan por commit en `requirements.txt` (aquí quedan alias de una línea).
- Cambio común: PR en petra-comun (con OK) → subir el commit primero acá (aplica migraciones), después propietarios y panel.
- Render la instala con la llave `GH_TOKEN_COMUN` (env group) vía las variables `GIT_CONFIG_*` de cada servicio.

## 7. Estado al 15 dic 2026

**Migraciones aplicadas en prod: 001–028.** Siguiente: `029_...sql`.

PRs recientes (todos mergeados y live):
- #748 `actualizar_conjunto` acepta `listo_inm` (exige barrio, ciudad, dirección).
- #749 Fase 4.4: borrado del código de panel/propietarios de este repo (~33.8k líneas).
- #750 migración 026: `inmuebles_visitante.descripcion` (máx 1000) + MCP. Copiado: panel #17, propietarios #10.
- #751 `mandato_petra` (solo lectura) en fichas/listados MCP (= `gestionado_por_petra`, botón "✓ Petra" del panel).
- #752 migración 027: `mensajes.direccion` en minúscula + CHECK `('in','out')`; `db.log_mensaje` normaliza.
- #753 migración 028: `propietarios.asistente_trabajos` (cola del asistente de borradores). petra_prop tiene CRUD.
- Copias comunes de 027+028: panel #20 y propietarios #12 (comparar_comun = "Todo igual").

## 8. Pendientes abiertos

Para Fabricio:
- **Rotar `PANEL_TOKEN`** en Render (se pegó en un chat).
- **Recargar crédito de la API de Anthropic** (el asistente de propietarios da 400 por saldo).
- Conjunto **1017** se llama "Sin nombre".
- Conjuntos dummy sembrados 1002–1051: decidir si se borran.

Para mí (cuando Fabricio diga):
- ~30 funciones muertas en `db.py` que usan la tabla inexistente `contactos`.
- Secciones viejas de CLAUDE.md: "Mapa de módulos", "Scheduler", nota de flags, "Panel aislado" (hablan de código ya borrado).
- Rama huérfana `claude/descripcion-inmueble` (no la pude borrar: 403).
- Entradas viejas en `docs/render-filtros.json` / Build Filters de Render.
- Avisar a petra-propietarios: ya puede consultar `direccion` solo en minúscula y la tabla `asistente_trabajos` existe.
- Avisar al agente del panel: en panel #20 cambié su test `test_panel_mensajes_direccion.py` a minúscula; que no lo revierta.

## 9. App de agentes para grabar (diseño, nada construido)

Propuesta: React Native + Expo (un código para iOS y Android), repo nuevo `petra-agentes`
(`movil/` + `api/`), servicio Render nuevo `petra-agentes-api`, misma DB con schema y rol propios,
videos en R2/S3. Validación en el teléfono (giroscopio 360, QR, nitidez, toma única) + revisión IA
en servidor con las reglas del Registrador (copia del doc en `docs/registrador.md`; el Registrador
ya corre en la cuenta Ultra como tarea «SP Registrador»).
Decisiones pendientes de Fabricio: número para el OTP (nunca el bot principal), almacenamiento,
rechazo automático vs. marcar, crédito API.

## 10. Al abrir la cuenta nueva: reconectar

Conectores: GitHub (app Claude en los 3 repos + petra-videos/petra-inm), Render, Petra Agentes (MCP
`/mcp` del bot), Kapso, Notion, Petra Social / Petra Social INM, Metricool, Apify, TikTok Social.
Red del environment: permitir `api.render.com` (y los hosts que ya tenía).

Tareas programadas de la cuenta vieja que **mueren con ella** (recrear si se quieren):
- "Revisar videos SP 1 y 6 p. m." (una vez, 15 dic 23:30 UTC).
- "Revisión agentes (diaria)" 7:50 a. m. Bogotá, se reprograma sola.
- "SP Grabadora IA" y "SP Grabadora IA (a demanda)".
- "Puente a Ultra" y "Puente a Ultra v2 (disparar_brazo)" → disparan la rutina del Brazo en Ultra
  (`trig_0113rvz195txRDorAJmJ8cWV`). Si ahora todo vive en Ultra, ya no hacen falta.
- "Petra · Auditor SP (a demanda)".
- Recordatorios del **29 dic 2026, 9 a. m. Bogotá** (dos, mismo tema): armar el conjunto de pruebas (eval)
  del asistente de borradores: 20–30 casos reales aprobados por Fabricio, rúbrica con juez, comparar
  Opus 5.5 vs Sonnet 5.5 para `ASISTENTE_MODELO`. Pedir OK antes de codear.
- Apagados (no recrear salvo pedido): Desarmador, Cazador, Buscador, Comunidad, Líder reporte diario,
  Publicador, Productor, Estilista, Catalogador, Guionista, Estratega, INM Cazador prueba.
Los prompts de los agentes SP/INM viven en Notion (fichas); los textos de cada tarea están en
`docs/handoff-tareas-programadas.md` (prompts textuales de las activas).
