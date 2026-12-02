-- 001: primera migración versionada. No cambia datos: deja constancia de
-- que desde acá los cambios de schema van en app/migraciones/.
COMMENT ON TABLE schema_migraciones IS
  'Migraciones versionadas aplicadas (app/migraciones/). Ver docs/plan-separacion-repos.md';
