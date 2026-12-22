"""Entry point for the local A-share swing strategy desk."""

import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'swing'))
RUNTIME = ROOT / '.runtime'
if RUNTIME.is_dir():
    # Optional embedded runtime used by some local Windows installations.
    sys.path.insert(1, str(RUNTIME))

if __name__ == '__main__':
    cap = max(1, (os.cpu_count() or 2) // 2)
    for variable in ('SWING_MAX_THREADS', 'OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS',
                     'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
        current = os.environ.get(variable, '')
        os.environ[variable] = str(min(cap, int(current) if current.isdecimal() and int(current) > 0 else 2))
    if len(sys.argv) == 1 or '--desktop' in sys.argv:
        from desktop import main
    else:
        from strategy_cli import main
    raise SystemExit(main())
