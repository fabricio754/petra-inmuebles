"""Fase 0, paso 0.5: crons de propietarios separados de los del bot QR."""
import os
import subprocess
import sys


class _SchedFalso:
    def __init__(self):
        self.ids = []

    def add_job(self, fn, *a, **kw):
        self.ids.append(kw.get("id"))

    def start(self):
        pass


def test_registrar_jobs_propietarios_son_3():
    from app import scheduler_propietarios as sp
    s = _SchedFalso()
    sp.registrar_jobs(s)
    assert sorted(s.ids) == ["asistente_borradores", "petra_pipeline_inmuebles",
                             "reconciliar_bienvenidas"]


def _jobs_scheduler_qr(monkeypatch, propietarios_enabled):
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
    monkeypatch.setenv("PROPIETARIOS_ENABLED", propietarios_enabled)
    monkeypatch.setenv("OUT_SPOOL_DRAIN_ON_START", "false")
    monkeypatch.setattr(scheduler, "aplicar_horarios_al_boot", lambda: None)
    from app import db
    monkeypatch.setattr(db, "OUT_SPOOL_DRAIN_ON_START", False)
    scheduler.iniciar()
    return creados[0].ids


def test_scheduler_qr_sin_jobs_propietarios_si_flag_0(monkeypatch):
    ids = _jobs_scheduler_qr(monkeypatch, "0")
    assert "reconciliar_bienvenidas" not in ids
    assert "petra_pipeline_inmuebles" not in ids
    assert "asistente_borradores" not in ids
    assert "petra_control_calidad" in ids


def test_scheduler_qr_con_jobs_propietarios_si_flag_1(monkeypatch):
    ids = _jobs_scheduler_qr(monkeypatch, "1")
    assert "reconciliar_bienvenidas" in ids
    assert "petra_pipeline_inmuebles" in ids
    assert ids.count("asistente_borradores") == 1


def test_reexports_legacy():
    from app import scheduler, scheduler_propietarios as sp
    assert scheduler._reconciliar_bienvenidas is sp._reconciliar_bienvenidas
    assert scheduler._asistente_tick is sp._asistente_tick
    assert callable(scheduler.iniciar_propietarios)


def test_propietarios_server_no_carga_scheduler_qr_ni_panel():
    """En un proceso limpio, propietarios_server no importa los crons del
    bot QR ni el panel."""
    env = dict(os.environ)
    env.pop("DATABASE_URL", None)  # no arrancar scheduler real
    code = (
        "import sys; import app.propietarios_server; "
        "bad=[m for m in ('app.scheduler','app.petra_panel') if m in sys.modules]; "
        "print(','.join(bad))"
    )
    out = subprocess.run([sys.executable, "-c", code], env=env,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1:] in ([], [""]), out.stdout
