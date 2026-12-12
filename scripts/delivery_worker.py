"""Durable DB-backed plan generation and Meet polling. Run one process per worker.

Usage: python scripts/delivery_worker.py [--once]
No paid services are created by this command. A deployed worker must be provisioned separately.
"""
import argparse
import logging
import signal
import sys
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import config
import database
from sqlalchemy import text
from routers.delivery import process_one_plan
from routers.meet_intake import process_one_mapping


def run(once=False):
    config.validate()
    with database.engine.connect() as conn:
        if conn.execute(text('SELECT version_num FROM alembic_version')).scalar()!='0004_delivery':
            raise RuntimeError('Apply migrations before starting the worker')
    stop=False
    def terminate(*args):
        nonlocal stop
        stop=True
    for sig in (signal.SIGTERM,signal.SIGINT): signal.signal(sig,terminate)
    while not stop:
        busy=False
        for process in (process_one_plan,process_one_mapping):
            if stop: break
            try: busy=process() or busy
            except Exception: logging.warning('Background processing unavailable; retrying without exposing payloads')
        if once: return
        time.sleep(1 if busy else 5)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once',action='store_true')
    run(parser.parse_args().once)
