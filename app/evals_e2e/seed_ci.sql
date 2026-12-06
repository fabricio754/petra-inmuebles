-- Datos de ejemplo SOLO para CI (evals-e2e corre contra una Postgres fresca).
-- Antes vivían en app/schema.sql y se recreaban en prod en cada deploy
-- (el conjunto 2530 volvía aunque se borrara desde el panel).
-- Las goldens 22/23 usan los inmuebles del 1001. NUNCA correr esto en prod.

-- Seed inicial: Arrayanes (Bogota) con cod 1001 y Prados 1 (Zipaquira) con cod 2530
INSERT INTO conjuntos_visitante (codigo, nombre, ciudad)
  VALUES ('1001', 'Conjunto Arrayanes', 'Bogota')
  ON CONFLICT (codigo) DO NOTHING;
INSERT INTO conjuntos_visitante (codigo, nombre, ciudad)
  VALUES ('2530', 'Prados 1', 'Zipaquira')
  ON CONFLICT (codigo) DO NOTHING;

-- Inmuebles seed Arrayanes + Prados 1
DO $$
DECLARE
  v_arr_id INT;
  v_pra_id INT;
BEGIN
  SELECT id INTO v_arr_id FROM conjuntos_visitante WHERE codigo = '1001';
  SELECT id INTO v_pra_id FROM conjuntos_visitante WHERE codigo = '2530';

  INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, habitaciones, banos, m2, precio, fuente)
  SELECT v_arr_id, '204', 'arriendo', 2, 2, 65, 1950000, 'seed'
  WHERE NOT EXISTS (SELECT 1 FROM inmuebles_visitante WHERE conjunto_id = v_arr_id AND nro = '204' AND operacion = 'arriendo' AND fuente = 'seed');

  INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, habitaciones, banos, m2, precio, fuente)
  SELECT v_arr_id, '508', 'arriendo', 1, 1, 48, 1650000, 'seed'
  WHERE NOT EXISTS (SELECT 1 FROM inmuebles_visitante WHERE conjunto_id = v_arr_id AND nro = '508' AND operacion = 'arriendo' AND fuente = 'seed');

  INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, habitaciones, banos, m2, precio, fuente)
  SELECT v_arr_id, '804', 'arriendo', 3, 2, 85, 2450000, 'seed'
  WHERE NOT EXISTS (SELECT 1 FROM inmuebles_visitante WHERE conjunto_id = v_arr_id AND nro = '804' AND operacion = 'arriendo' AND fuente = 'seed');

  INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, habitaciones, banos, m2, precio, fuente)
  SELECT v_arr_id, '1102', 'venta', 3, 2, 95, 385000000, 'seed'
  WHERE NOT EXISTS (SELECT 1 FROM inmuebles_visitante WHERE conjunto_id = v_arr_id AND nro = '1102' AND operacion = 'venta' AND fuente = 'seed');

  INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, habitaciones, banos, m2, precio, fuente)
  SELECT v_arr_id, '602', 'venta', 2, 2, 72, 285000000, 'seed'
  WHERE NOT EXISTS (SELECT 1 FROM inmuebles_visitante WHERE conjunto_id = v_arr_id AND nro = '602' AND operacion = 'venta' AND fuente = 'seed');

  -- Prados 1 (Zipaquira)
  INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, habitaciones, banos, m2, precio, fuente)
  SELECT v_pra_id, '301', 'arriendo', 2, 1, 55, 1250000, 'seed'
  WHERE NOT EXISTS (SELECT 1 FROM inmuebles_visitante WHERE conjunto_id = v_pra_id AND nro = '301' AND operacion = 'arriendo' AND fuente = 'seed');

  INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, habitaciones, banos, m2, precio, fuente)
  SELECT v_pra_id, '405', 'arriendo', 3, 2, 70, 1650000, 'seed'
  WHERE NOT EXISTS (SELECT 1 FROM inmuebles_visitante WHERE conjunto_id = v_pra_id AND nro = '405' AND operacion = 'arriendo' AND fuente = 'seed');

  INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, habitaciones, banos, m2, precio, fuente)
  SELECT v_pra_id, '201', 'venta', 2, 1, 60, 185000000, 'seed'
  WHERE NOT EXISTS (SELECT 1 FROM inmuebles_visitante WHERE conjunto_id = v_pra_id AND nro = '201' AND operacion = 'venta' AND fuente = 'seed');
END $$;
