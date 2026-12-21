"""python -m app.migraciones → el de petra-comun (Pre-Deploy de Render)."""
import logging

from petra_comun.migraciones import main

logging.basicConfig(level=logging.INFO)
main()
