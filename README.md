# Deltamaxx Live Coach

Real-time telemetry coach and delta overlay for **Le Mans Ultimate (LMU)**.

Reads live game data directly from `LMU_Data` shared memory (`pyLMUSharedMemory`) without modifying game files or connecting to the internet.

## Features
- **Live Delta vs Personal Best (PB):** real-time time gain/loss graph across the lap
- **Corner-by-Corner Breakdown:** table of corners with time loss reasons (braking, apex, exit)
- **Car Telemetry Tiles:** 4-wheel tire temps/wear, fuel, and engine status
- **Polish Voice Coach (optional):** spoken lap feedback after each lap
- **Auto PB Import:** imports best laps from LMU `UserData\Telemetry` (`.duckdb`)
- **Session Summaries:** saves structured session summaries for post-session review

## Requirements
- Windows 10/11
- Python 3.12+
- `numpy`

```bash
pip install -r requirements.txt
```

## Quick Start
- **GUI (without voice):** double-click `URUCHOM_LIVE_COACH_BEZ_GLOSU.pyw` or run:
  ```bash
  python lmu_live_coach_gui.py --no-voice
  ```
- **GUI (with voice):**
  ```bash
  python lmu_live_coach_gui.py
  ```
- **Console mode:** run `URUCHOM_LIVE_COACH_KONSOLA.py`
