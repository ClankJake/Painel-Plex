"""A CLI de migração e o servidor usam a mesma fábrica, em processos distintos."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[1]


def executar(pasta, *args):
    env = dict(PATH=os.environ['PATH'], HOME=str(pasta), TZ='UTC', FLASK_SKIP_DOTENV='1',
               PAINEL_PLEX_CONFIG_DIR=str(pasta))
    subprocess.run([sys.executable, *args], env=env, cwd=ROOT, check=True, timeout=90)


def test_upgrade_de_painel_configurado_so_inicia_calendario_no_servidor(tmp_path):
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade', '82bc175fde24')
    arquivo = tmp_path / 'config.json'
    config = json.loads(arquivo.read_text(encoding='utf-8'))
    config.update(IS_CONFIGURED=True, XP_RESET_ENABLED=True, XP_RESET_MONTHS=[1, 7])
    arquivo.write_text(json.dumps(config), encoding='utf-8')

    # Mesmo caminho do CMD da imagem. A CLI não pode nem abrir a fila persistida.
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade')
    assert not (tmp_path / 'scheduler_jobs.db').exists()
    with sqlite3.connect(tmp_path / 'app_data.db') as db:
        assert db.execute('SELECT COUNT(*) FROM xp_seasons').fetchone() == (0,)

    # Gunicorn importa run:app. A primeira execução deve ocorrer imediatamente,
    # sem esperar pelo próximo intervalo de 15 minutos.
    executar(tmp_path, '-c', '''
import time
from gevent import monkey
monkey.patch_all()
from app.extensions import scheduler
iniciar = scheduler.start

def inicio_lento():
    # A primeira virada não pode depender do prazo padrão de 1 s do APScheduler.
    time.sleep(1.2)
    iniciar()

scheduler.start = inicio_lento
from run import app, extensions
from app.models import XPSeason
assert extensions.scheduler.running
conquistas = extensions.scheduler.get_job("sync_achievements_job")
assert conquistas.trigger.interval.total_seconds() == 1800
assert conquistas.coalesce and conquistas.max_instances == 1
assert extensions.scheduler.get_job("xp_calendar")
assert extensions.scheduler.get_job("xp_calendar").misfire_grace_time == 900
fim = time.monotonic() + 10
while True:
    with app.app_context():
        if XPSeason.query.filter_by(active=1).count() == 1:
            break
    assert time.monotonic() < fim, "Calendário não abriu a temporada"
    time.sleep(0.05)
''')
    assert 'no such table: xp_seasons' not in (tmp_path / 'app.log').read_text(encoding='utf-8')


@pytest.mark.parametrize('falha', [False, True])
def test_run_py_aguarda_upgrade_antes_do_agendador(tmp_path, falha):
    executar(tmp_path, '-c', '''
from gevent import monkey
monkey.patch_all()
import runpy, subprocess, sys
from unittest.mock import patch
import app
from app.config import load_or_create_config, save_app_config

save_app_config(dict(load_or_create_config(), IS_CONFIGURED=True))
falha = sys.argv[1] == 'True'
ordem = []

def migrar(cmd, **kwargs):
    assert cmd[-3:] == ['flask', 'db', 'upgrade']
    ordem.append('upgrade')
    if falha:
        raise subprocess.CalledProcessError(1, cmd)
    return subprocess.CompletedProcess(cmd, 0, stdout='')

with patch.object(subprocess, 'run', migrar), \\
     patch.object(app, 'setup_scheduler', lambda a: ordem.append('agendador')), \\
     patch.object(app.extensions.socketio, 'run', lambda *a, **kw: ordem.append('servidor')):
    try:
        runpy.run_path('run.py', run_name='__main__')
    except SystemExit as erro:
        assert falha and erro.code != 0

assert ordem == (['upgrade'] if falha else ['upgrade', 'agendador', 'servidor']), ordem
''', str(falha))
