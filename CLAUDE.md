# CLAUDE.md — notas para futuros Claudes

## Reglas de Fabricio
- Explicaciones breves en español simple.
- Nada entra a `main` sin OK explícito.
- Nunca pedirle tokens, contraseñas o llaves por chat.
- El bot principal (Petra +573001278631 / nuevo +573001301331) **no se toca** y no debe aparecer en tests ni whitelists.

## ⚠ schema.sql NO corre sobre una DB vacía

`app/db.py:_asegurar_pool` ejecuta todo `app/schema.sql` en un solo `conn.execute(f.read())` al arrancar el pool. En prod funciona porque las tablas ya existen desde migraciones manuales previas, pero **sobre una DB vacía revienta**:

- Hay `ALTER TABLE` / `FOREIGN KEY` antes del `CREATE TABLE` de la misma tabla (ej. `conjuntos_visitante` se referencia en ~línea 186 pero se crea en ~línea 1797).
- Operaciones sobre tablas que nunca se crean (ej. `contactos` en ~línea 2329).
- Insertos dummy con FK que fallan si el conjunto referenciado fue eliminado por el admin.

**Consecuencia:** no se puede spinup un ambiente dev/staging desde cero sin aplicar migraciones manuales. Tampoco se puede testear schema.sql en CI.

**Si vas a modificar `schema.sql`:**
- Usa `CREATE TABLE IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`.
- Los INSERTs dummy deben validar con `WHERE EXISTS (SELECT 1 FROM tabla_padre WHERE id = ...)` para tolerar eliminaciones.
- No asumas que puedes probarlo contra DB vacía.

**Si querés arreglarlo** (ordenar + agregar tablas faltantes para que funcione en DB vacía): es ~2-4h de cirugía. Hacelo en sesión dedicada, con staging, no mezclado con features.

## Normalización de teléfonos

Desde noviembre 2026, un trigger Postgres (`trg_normalizar_telefono_co`) normaliza automáticamente `inmuebles_visitante.propietario_telefono` a formato `57XXXXXXXXXX` en todo INSERT/UPDATE. **No hace falta normalizar en Python** antes de persistir: la DB lo hace.

Al LEER o comparar teléfonos, podés asumir que la columna ya está en formato con prefijo `57`. Los teléfonos que vienen de Kapso/Meta por webhook ya vienen con `57`, así que match exacto funciona.

## Rama y branch rules

- Desarrollo: `claude/tender-fermi-ltnrzb` o la que sea la rama activa del momento.
- Push directo a `main` **está bloqueado**. Requiere PR + check `evals` verde.
- Solo el check `evals` bloquea merge. Workflows viejos no relacionados pueden estar rojos.

## Arquitectura: servicios en Render

Hoy el repo `petra-inmuebles` levanta **Panel + Bot Petra en el mismo deploy** (una app Flask). No son servicios separados, aunque el panel se ve como una cosa aparte.

Servicios activos:
- `petra-inmuebles-prod` (prod) — rama `main` → petra-inmuebles.onrender.com + panel.soypetra.com
- `petra-staging` (pruebas) — rama `develop` → petra-staging.onrender.com
- `petra-web-prod` (landing) — rama `main` → soypetra.com
- `petra-social-api-prod` (API redes) — rama `main` → petra-social-api.onrender.com
- Postgres `petra-db-prod` — **compartida entre prod y staging** (riesgo: un rompimiento en staging voltea prod).

Dominios: todo cuelga de `soypetra.com` (DNS en Squarespace Domains). Cuota Render: 2/2 custom domains usados en el plan gratis.

## Scheduler sólo en prod

El scheduler (`app/scheduler.py`) corre únicamente en `petra-inmuebles` (prod). En `petra-staging` está apagado por env var `SCHEDULER_ENABLED=0`. Esto evita que un deploy de pruebas reenvíe mensajes reales o dispare tareas periódicas duplicadas.

**No lo prendas en staging** sin asegurarte de que la whitelist y la DB estén aisladas de prod.
