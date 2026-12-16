import os
import runpy
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
os.chdir(BASE)
TARGET = BASE / "lmu_live_coach_gui.py"
sys.argv = [str(TARGET), "--no-voice"]
runpy.run_path(str(TARGET), run_name="__main__")
