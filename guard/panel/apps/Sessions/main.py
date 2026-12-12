#!/usr/bin/env python3
from pathlib import Path
import sys
import runpy

if __name__ == '__main__':
    folder = Path(__file__).resolve().parent.parent/'Guard'
    sys.path.insert(0,str(folder))
    app=runpy.run_path(str(folder/'main.py'),run_name='guard_screen')
    raise SystemExit(app['main'](sessions_only=True))
