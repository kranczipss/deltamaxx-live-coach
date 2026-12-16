import os
import runpy
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
os.chdir(BASE)
TARGET = BASE / "lmu_live_coach.py"
sys.argv = [str(TARGET)]
try:
    runpy.run_path(str(TARGET), run_name="__main__")
except Exception as exc:
    print(f"\nBlad uruchomienia: {exc}")
input("\nNacisnij Enter, aby zamknac...")
