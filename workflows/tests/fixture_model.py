"""Synthetic subprocess fixture. This is NOT DSSAT or APSIM."""
import json
from pathlib import Path
import sqlite3
import sys
import time

tree = json.loads(Path(sys.argv[1]).read_text())
mode = tree.get('fixture_mode', 'success')
if mode == 'error':
    sys.exit(7)
if mode == 'timeout':
    time.sleep(10)
if mode == 'empty':
    sys.exit(0)
value = tree.get('gain', 2.)
with sqlite3.connect(Path(sys.argv[1]).with_suffix('.db')) as db:
    db.execute('CREATE TABLE Daily (SimulationID INTEGER, Cycle INTEGER, Date TEXT, LAI REAL, Biomass REAL)')
    db.execute('CREATE TABLE Seasonal (SimulationID INTEGER, Cycle INTEGER, Yield REAL)')
    for cycle in range(1, tree.get('cycles', 1) + 1):
        for day in range(1, 4):
            db.execute('INSERT INTO Daily VALUES (1, ?, ?, ?, ?)',
                       (cycle, f'200{cycle}-01-0{day}', value * day, value * day * 100))
        db.execute('INSERT INTO Seasonal VALUES (1, ?, ?)', (cycle, value * 1000))
