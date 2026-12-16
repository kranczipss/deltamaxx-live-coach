#!/usr/bin/env python3
"""
Importer rekordow PB z plikow .duckdb gry Le Mans Ultimate do folderu pb_refs/.
Pracuje wylacznie w trybie tylko do odczytu na plikach LMU.
"""

from __future__ import annotations

import pathlib
import sys
from typing import Dict, List, Optional, Tuple

import duckdb
import numpy as np

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from lmu_live_coach import LapGrid, PB_DIR, fmt_time, slugify

DEFAULT_TELEMETRY_DIRS = [
    pathlib.Path(r"H:\SteamLibrary\steamapps\common\Le Mans Ultimate\UserData\Telemetry"),
    pathlib.Path(r"C:\Program Files (x86)\Steam\steamapps\common\Le Mans Ultimate\UserData\Telemetry"),
]


def extract_best_lap_from_duckdb(duckdb_path: pathlib.Path) -> Optional[LapGrid]:
    """Wyciaga najszybsze czyste (oficjalne) okrazenie z pliku .duckdb."""
    if not duckdb_path.exists() or duckdb_path.stat().st_size < 500_000:
        return None
    try:
        con = duckdb.connect(str(duckdb_path), read_only=True)
    except Exception:
        return None

    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        required = {"metadata", "channelsList", "Lap", "Lap Time", "Lap Dist", "Ground Speed", "Throttle Pos", "Brake Pos"}
        if not required.issubset(tables):
            return None

        meta = dict(con.execute("SELECT key, value FROM metadata").fetchall())
        track = str(meta.get("TrackName", "")).strip()
        car = str(meta.get("CarName", "")).strip()
        if not track or not car:
            return None

        lap_events = con.execute('SELECT ts, value FROM "Lap" ORDER BY ts').fetchall()
        lap_times = con.execute('SELECT ts, value FROM "Lap Time" ORDER BY ts').fetchall()
        if len(lap_events) < 2 or not lap_times:
            return None

        # Dopasuj oficjalne czasy do interwalow okrazen (ts Lap Time odpowiada koncowi okrazenia)
        valid_laps: List[Tuple[float, float, float]] = []  # (lap_time, t0, t1)
        for i in range(len(lap_events) - 1):
            t0 = float(lap_events[i][0])
            t1 = float(lap_events[i + 1][0])
            dur = t1 - t0
            if dur < 40.0 or dur > 400.0:
                continue
            # Szukaj oficjalnego Lap Time w okolicach t1 (+/- 1.5s)
            matched_lt = None
            for lt_ts, lt_val in lap_times:
                if abs(float(lt_ts) - t1) <= 1.5 and float(lt_val) > 40.0:
                    matched_lt = float(lt_val)
                    break
            if matched_lt is not None and abs(matched_lt - dur) <= 3.0:
                valid_laps.append((matched_lt, t0, t1))

        if not valid_laps:
            return None

        best_lt, best_t0, best_t1 = min(valid_laps, key=lambda x: x[0])

        freqs = dict(con.execute("SELECT channelName, frequency FROM channelsList").fetchall())
        t_base = float(lap_events[0][0])

        def load_1d(name: str) -> Tuple[np.ndarray, np.ndarray]:
            f = float(freqs[name])
            cols = [r[0] for r in con.execute(f'DESCRIBE "{name}"').fetchall()]
            arr = con.execute(f'SELECT * FROM "{name}"').fetchnumpy()[cols[0]]
            ts = t_base + np.arange(len(arr), dtype=np.float64) / f
            return ts, arr.astype(np.float64)

        t_d, d = load_1d("Lap Dist")
        t_v, v = load_1d("Ground Speed")
        t_th, th = load_1d("Throttle Pos")
        t_br, br = load_1d("Brake Pos")

        track_len = float(np.max(d))
        if track_len < 1000.0:
            return None

        if np.max(v) < 100.0:
            v = v * 3.6
        if np.max(th) > 1.5:
            th = th / 100.0
        if np.max(br) > 1.5:
            br = br / 100.0

        t_hi = min(best_t1, float(t_d[-1]) - 0.1)
        if t_hi - best_t0 < best_lt * 0.85:
            return None

        ts_g = np.arange(best_t0, t_hi, 0.02)
        dd = np.interp(ts_g, t_d, d)
        vv = np.interp(ts_g, t_v, v)
        thg = np.interp(ts_g, t_th, th)
        brg = np.interp(ts_g, t_br, br)

        # Wytnij zawiniecia dystansu na samym poczatku/koncu
        m = (dd > 5.0) & (dd < track_len - 5.0)
        if np.sum(m) < 200:
            return None
        dd, tt, vv, thg, brg = dd[m], (ts_g - best_t0)[m], vv[m], thg[m], brg[m]
        if float(np.min(dd)) > track_len * 0.10 or float(np.max(dd)) < track_len * 0.90:
            return None

        order = np.argsort(dd)
        dd, tt, vv, thg, brg = dd[order], tt[order], vv[order], thg[order], brg[order]
        keep = np.concatenate(([True], np.diff(dd) > 0.2))
        dd, tt, vv, thg, brg = dd[keep], tt[keep], vv[keep], thg[keep], brg[keep]

        # Normalizacja czasu do oficjalnego best_lt
        tt = tt - tt[0]
        if tt[-1] > 20.0:
            scale = best_lt / tt[-1]
            if 0.90 <= scale <= 1.10:
                tt = tt * scale

        grid_dist = np.arange(0.0, track_len, 10.0)
        return LapGrid(
            track=track,
            car=car,
            lap_time=best_lt,
            track_len=track_len,
            grid_dist=grid_dist,
            grid_time=np.interp(grid_dist, dd, tt),
            grid_speed=np.interp(grid_dist, dd, vv),
            grid_throttle=np.interp(grid_dist, dd, thg),
            grid_brake=np.interp(grid_dist, dd, brg),
        )
    except Exception:
        return None
    finally:
        con.close()


def import_all_pbs(dirs: Optional[List[pathlib.Path]] = None) -> List[str]:
    """Skanuje foldery telemetrii LMU i zapisuje najlepsze PB dla kazdej pary (tor, auto)."""
    scan_dirs = dirs or [d for d in DEFAULT_TELEMETRY_DIRS if d.exists()]
    best_by_key: Dict[str, LapGrid] = {}
    files_checked = 0

    for d in scan_dirs:
        if not d.exists():
            continue
        for f in sorted(d.glob("*.duckdb")):
            files_checked += 1
            grid = extract_best_lap_from_duckdb(f)
            if grid is None:
                continue
            key = f"{slugify(grid.track)}__{slugify(grid.car)}"
            prev = best_by_key.get(key)
            if prev is None or grid.lap_time < prev.lap_time:
                best_by_key[key] = grid

    summary: List[str] = []
    for key, grid in sorted(best_by_key.items()):
        out_path = PB_DIR / f"{key}.npz"
        existing = LapGrid.load(out_path)
        if existing is None or grid.lap_time < existing.lap_time:
            grid.save(out_path)
            summary.append(f"[NOWE PB] {grid.track} | {grid.car} -> {fmt_time(grid.lap_time)}")
        else:
            summary.append(f"[OK]      {grid.track} | {grid.car} -> {fmt_time(existing.lap_time)} (bez zmian)")

    if not summary:
        summary.append(f"Przeskanowano {files_checked} plikow, brak nowych czystych okrazen.")
    return summary


if __name__ == "__main__":
    for line in import_all_pbs():
        print(line)
