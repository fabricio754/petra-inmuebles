"""Fase 0, paso 0.5: crons de propietarios separados de los del bot QR."""


class _SchedFalso:
    def __init__(self):
        self.ids = []

    def add_job(self, fn, *a, **kw):
        self.ids.append(kw.get("id"))

    def start(self):
        pass


def _jobs_scheduler_qr(monkeypatch):
    from app import scheduler
    import apscheduler.schedulers.background as bg
    creados = []

    class _Fake(_SchedFalso):
        def __init__(self, *a, **kw):
            super().__init__()
            creados.append(self)

        def get_job(self, *a, **kw):
            return None

        def reschedule_job(self, *a, **kw):
            pass
    monkeypatch.setattr(bg, "BackgroundScheduler", _Fake)
    monkeypatch.setenv("OUT_SPOOL_DRAIN_ON_START", "false")
    monkeypatch.setattr(scheduler, "aplicar_horarios_al_boot", lambda: None)
    from app import db
    monkeypatch.setattr(db, "OUT_SPOOL_DRAIN_ON_START", False)
    scheduler.iniciar()
    return creados[0].ids


def test_scheduler_qr_nunca_corre_jobs_propietarios(monkeypatch):
    """Fase 2.22: sin flag; los crons de propietarios solo en su servicio."""
    monkeypatch.setenv("PROPIETARIOS_ENABLED", "1")  # ya no tiene efecto
    ids = _jobs_scheduler_qr(monkeypatch)
    assert "reconciliar_bienvenidas" not in ids
    assert "petra_pipeline_inmuebles" not in ids
    assert "asistente_borradores" not in ids
    assert "petra_control_calidad" in ids

