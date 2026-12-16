#!/usr/bin/env python3
"""
LMU Live Coach - lokalny inzynier wyscigowy na zywo dla Le Mans Ultimate.
Czyta natywna pamiec wspoldzielona LMU_Data (0 tokenow, bez dodatkowych wtyczek),
porownuje kazde okrazenie z rekordem (PB) zakret po zakrecie, wypisuje podsumowanie
na ekranie i czyta krotki komunikat po polsku przez syntezator Windows.
"""

from __future__ import annotations

import argparse
import ctypes
import math
import pathlib
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
APP_DIR = pathlib.Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else SCRIPT_DIR
sys.path.insert(0, str(SCRIPT_DIR))

from pyLMUSharedMemory import lmu_data
from pyLMUSharedMemory.lmu_mmap import MMapControl
from track_maps import TRACK_CORNERS

PB_DIR = APP_DIR / "pb_refs"
PB_DIR.mkdir(parents=True, exist_ok=True)


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", text.strip().lower()).strip("_")
    return s or "unknown_track"


def fmt_time(sec: float) -> str:
    if not math.isfinite(sec) or sec <= 0:
        return "--:--.---"
    m = int(sec // 60)
    s = sec - m * 60
    return f"{m}:{s:06.3f}"


def fmt_time_speech(sec: float) -> str:
    m = int(sec // 60)
    s = sec - m * 60
    whole = int(s)
    tenths = int(round((s - whole) * 10))
    if tenths == 10:
        whole += 1
        tenths = 0
    if m > 0:
        return f"{m} {whole} przecinek {tenths}"
    return f"{whole} przecinek {tenths}"


class PolishSpeaker:
    """Nieblokujacy syntezator mowy Windows (Microsoft Paulina / pl-PL)."""

    def __init__(self, enabled: bool = True, rate: int = 1):
        self.enabled = enabled
        self.rate = max(-5, min(5, int(rate)))
        self._q: queue.Queue[Optional[str]] = queue.Queue()
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        if self.enabled:
            self._start()

    def _start(self) -> None:
        ps_script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.Rate = {self.rate}; "
            "$pl = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'pl*' } | Select-Object -First 1; "
            "if ($pl) { $s.SelectVoice($pl.VoiceInfo.Name) }; "
            "while (($line = [Console]::In.ReadLine()) -ne $null) { "
            "  if ($line.Trim().Length -gt 0) { $s.Speak($line) } "
            "}"
        )
        try:
            self._proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", ps_script],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._thread = threading.Thread(target=self._worker, daemon=True)
            self._thread.start()
        except Exception as e:
            print(f"[TTS] Nie udalo sie uruchomic syntezatora: {e}")
            self.enabled = False

    def _worker(self) -> None:
        while True:
            msg = self._q.get()
            if msg is None:
                break
            if self._proc and self._proc.stdin and self._proc.poll() is None:
                try:
                    clean = msg.replace("\n", " ").strip()
                    self._proc.stdin.write(clean + "\n")
                    self._proc.stdin.flush()
                except Exception:
                    pass

    def say(self, text: str) -> None:
        if not self.enabled or not text:
            return
        # Naturalna polska wymowa dla Microsoft Paulina
        spoken = text.replace("\n", " ").strip()
        spoken = spoken.replace("km/h", "kilometrów na godzinę")
        spoken = re.sub(r"(\d)\.(\d)", r"\1,\2", spoken)
        # Czyscimy kolejke, zeby nie zalegaly stare komunikaty z poprzednich kolek
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        self._q.put(spoken)

    def close(self) -> None:
        if self.enabled:
            self._q.put(None)
        if self._proc:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
                self._proc.terminate()
            except Exception:
                pass


@dataclass
class LapSample:
    dist: float
    et: float
    speed_kmh: float
    throttle: float
    brake: float


@dataclass
class LapGrid:
    track: str
    car: str
    lap_time: float
    track_len: float
    grid_dist: np.ndarray
    grid_time: np.ndarray
    grid_speed: np.ndarray
    grid_throttle: np.ndarray
    grid_brake: np.ndarray

    def save(self, path: pathlib.Path) -> None:
        np.savez_compressed(
            path,
            track=np.array([self.track]),
            car=np.array([self.car]),
            lap_time=np.array([self.lap_time]),
            track_len=np.array([self.track_len]),
            grid_dist=self.grid_dist,
            grid_time=self.grid_time,
            grid_speed=self.grid_speed,
            grid_throttle=self.grid_throttle,
            grid_brake=self.grid_brake,
        )

    @classmethod
    def load(cls, path: pathlib.Path) -> Optional["LapGrid"]:
        if not path.exists():
            return None
        try:
            z = np.load(path, allow_pickle=False)
            return cls(
                track=str(z["track"][0]),
                car=str(z["car"][0]),
                lap_time=float(z["lap_time"][0]),
                track_len=float(z["track_len"][0]),
                grid_dist=z["grid_dist"],
                grid_time=z["grid_time"],
                grid_speed=z["grid_speed"],
                grid_throttle=z["grid_throttle"],
                grid_brake=z["grid_brake"],
            )
        except Exception:
            return None


def build_lap_grid(
    samples: List[LapSample],
    track: str,
    car: str,
    lap_time: float,
    track_len: float,
    step_m: float = 10.0,
) -> Optional[LapGrid]:
    if len(samples) < 40 or track_len < 500:
        return None
    dists = np.array([s.dist for s in samples], dtype=np.float64)
    ets = np.array([s.et for s in samples], dtype=np.float64)
    speeds = np.array([s.speed_kmh for s in samples], dtype=np.float64)
    throttles = np.array([s.throttle for s in samples], dtype=np.float64)
    brakes = np.array([s.brake for s in samples], dtype=np.float64)

    # Sortuj po dystansie i odrzuc duplikaty/cofniecia
    order = np.argsort(dists)
    dists, ets, speeds, throttles, brakes = (
        dists[order],
        ets[order],
        speeds[order],
        throttles[order],
        brakes[order],
    )
    # Sprawdz pokrycie toru (odrzuca niepelne okrazenia / outlapy z boksu)
    if dists[0] > track_len * 0.12 or dists[-1] < track_len * 0.88:
        return None

    # Usun punkty o identycznym dystansie
    keep = np.concatenate(([True], np.diff(dists) > 0.2))
    dists, ets, speeds, throttles, brakes = (
        dists[keep],
        ets[keep],
        speeds[keep],
        throttles[keep],
        brakes[keep],
    )
    if len(dists) < 30:
        return None

    # Przeskaluj czas, zeby zgadzal sie z oficjalnym czasem okrazenia
    ets = ets - ets[0]
    if lap_time > 10.0 and ets[-1] > 10.0:
        scale = lap_time / ets[-1]
        if 0.90 <= scale <= 1.10:
            ets = ets * scale

    grid_dist = np.arange(0.0, track_len, step_m)
    grid_time = np.interp(grid_dist, dists, ets)
    grid_speed = np.interp(grid_dist, dists, speeds)
    grid_throttle = np.interp(grid_dist, dists, throttles)
    grid_brake = np.interp(grid_dist, dists, brakes)

    return LapGrid(
        track=track,
        car=car,
        lap_time=lap_time,
        track_len=track_len,
        grid_dist=grid_dist,
        grid_time=grid_time,
        grid_speed=grid_speed,
        grid_throttle=grid_throttle,
        grid_brake=grid_brake,
    )


def detect_corners(ref: LapGrid) -> List[Tuple[int, str]]:
    """Zwraca liste (metr_apexu, nazwa_zakretu) dla toru."""
    tlow = ref.track.lower()
    for key, corners in TRACK_CORNERS.items():
        if key in tlow:
            return [(m, name) for m, name in corners if m < ref.track_len - 50]

    # Automatyczne wykrywanie lokalnych minimow predkosci (dla dowolnego toru)
    spd = ref.grid_speed
    dist = ref.grid_dist
    n = len(spd)
    win = 15  # 150 m w obie strony
    corners: List[Tuple[int, str]] = []
    i = win
    idx = 1
    while i < n - win:
        local = spd[i - win : i + win + 1]
        if spd[i] == np.min(local) and (np.max(local) - spd[i]) >= 18.0:
            # Nie dubluj zakretow blizej niz 220 m
            if not corners or (dist[i] - corners[-1][0]) > 220:
                corners.append((int(dist[i]), f"Zakret {idx} ({int(dist[i])}m)"))
                idx += 1
                i += 15
                continue
        i += 1
    return corners


@dataclass
class CornerDiff:
    name: str
    apex_m: int
    dt: float  # >0 oznacza strate wzgledem PB
    apex_spd: float
    ref_apex_spd: float
    reason: str
    early_brake_m: float = 0.0
    dv_exit: float = 0.0


def read_tyre_temps_c(tv) -> List[float]:
    """Czyta temperature rdzenia opony (carcass) w C; fallback do srodka powierzchni."""
    temps: List[float] = []
    for i in range(4):
        w = tv.mWheels[i]
        carcass_k = float(getattr(w, "mTireCarcassTemperature", 0.0))
        if 200.0 < carcass_k < 500.0:
            temps.append(carcass_k - 273.15)
        else:
            temps.append(float(w.mTemperature[1]) - 273.15)
    return temps


def compare_laps(lap: LapGrid, ref: LapGrid) -> List[CornerDiff]:
    """Porownuje okrazenie z wzorcem zakret po zakrecie (bez nakladania okien)."""
    corners = detect_corners(ref)
    if not corners:
        return []

    # Dopasuj siatke, jesli minimalnie rozna dlugosc
    d = ref.grid_dist
    lap_t = np.interp(d, lap.grid_dist, lap.grid_time)
    lap_v = np.interp(d, lap.grid_dist, lap.grid_speed)
    lap_b = np.interp(d, lap.grid_dist, lap.grid_brake)

    ref_t = ref.grid_time
    ref_v = ref.grid_speed
    ref_b = ref.grid_brake

    diffs: List[CornerDiff] = []
    n_c = len(corners)
    for idx_c, (apex_m, name) in enumerate(corners):
        s_m = max(0, apex_m - 140)
        e_m = min(int(ref.track_len - 20), apex_m + 140)
        # Zapobiegaj nakladaniu sie okien sasiednich zakretow (np. T6 i T7 na Road Atlanta)
        if idx_c > 0:
            prev_apex = corners[idx_c - 1][0]
            mid_prev = (prev_apex + apex_m) // 2
            s_m = max(s_m, mid_prev)
        if idx_c < n_c - 1:
            next_apex = corners[idx_c + 1][0]
            mid_next = (apex_m + next_apex) // 2
            e_m = min(e_m, mid_next)

        mask = (d >= s_m) & (d <= e_m)
        if np.sum(mask) < 4:
            continue
        idxs = np.where(mask)[0]
        i0, i1 = idxs[0], idxs[-1]

        dt = (lap_t[i1] - lap_t[i0]) - (ref_t[i1] - ref_t[i0])
        v_min = float(np.min(lap_v[i0 : i1 + 1]))
        ref_v_min = float(np.min(ref_v[i0 : i1 + 1]))
        dv_apex = v_min - ref_v_min

        # Predkosc na wyjsciu (koniec okna)
        dv_exit = float(lap_v[i1] - ref_v[i1])

        # Punkt hamowania (pierwszy punkt w oknie z hamulcem > 15%)
        lb_idx = np.where(lap_b[i0 : i1 + 1] > 0.15)[0]
        rb_idx = np.where(ref_b[i0 : i1 + 1] > 0.15)[0]
        early_brake_m = 0.0
        if len(lb_idx) > 0 and len(rb_idx) > 0:
            early_brake_m = float((rb_idx[0] - lb_idx[0]) * 10.0)

        if dv_apex <= -2.5:
            reason = f"wolniej w szczycie o {abs(dv_apex):.1f} km/h"
        elif early_brake_m >= 10.0:
            reason = f"hamowanie ok. {int(early_brake_m)} m wczesniej"
        elif dv_exit <= -2.5:
            reason = f"wolniejsze wyjscie o {abs(dv_exit):.1f} km/h"
        elif dv_apex >= 2.5:
            reason = f"szybciej w szczycie o {dv_apex:.1f} km/h"
        else:
            reason = "linia lub moment gazu"

        diffs.append(
            CornerDiff(
                name=name,
                apex_m=apex_m,
                dt=float(dt),
                apex_spd=v_min,
                ref_apex_spd=ref_v_min,
                reason=reason,
                early_brake_m=early_brake_m,
                dv_exit=dv_exit,
            )
        )
    return diffs


def load_duckdb_reference(duckdb_path: pathlib.Path) -> Optional[LapGrid]:
    """Opcjonalne wczytanie najszybszego okrazenia z pliku .duckdb jako wzorca PB."""
    import duckdb

    if not duckdb_path.exists():
        return None
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        meta = dict(con.execute("SELECT key, value FROM metadata").fetchall())
        track = meta.get("TrackName", duckdb_path.stem)
        car = meta.get("CarName", "LMGT3")
        track_len = float(meta.get("TrackLength", 5000.0))

        # Szybkie znalezienie okrazen przez Lap Dist i Lap Time
        laps_df = con.execute(
            """
            SELECT
                CAST(FLOOR(d.ts) AS BIGINT) AS bucket
            FROM "Lap Dist" d LIMIT 1
            """
        ).fetchall()
    except Exception:
        con.close()
        return None
    con.close()
    return None


def is_lmu_running() -> bool:
    k32 = ctypes.windll.kernel32
    h = k32.OpenFileMappingW(0x0004, False, "LMU_Data")
    if h:
        k32.CloseHandle(h)
        return True
    return False


def format_report_and_speech(
    lap_num: int,
    lap_grid: LapGrid,
    ref_grid: Optional[LapGrid],
    is_new_pb: bool,
    pressures: List[float],
    temps: List[float],
    wear: List[float],
    fuel_used: Optional[float],
    fuel_left: float,
    water_c: float,
    oil_c: float,
) -> Tuple[str, str]:
    lines: List[str] = []
    speech_parts: List[str] = []

    sep = "=" * 68
    lines.append(sep)
    if ref_grid is None:
        header = f"OKRAZENIE {lap_num} | {fmt_time(lap_grid.lap_time)}  [BAZA / PIERWSZY WZORZEC]"
        speech_parts.append(f"Okrazenie {fmt_time_speech(lap_grid.lap_time)}. Zapisano jako wzorzec.")
    else:
        delta = lap_grid.lap_time - ref_grid.lap_time
        sign = "+" if delta >= 0 else "-"
        tag = " *** NOWY REKORD PB! ***" if is_new_pb else f" ({sign}{abs(delta):.3f} s vs PB)"
        header = f"OKRAZENIE {lap_num} | {fmt_time(lap_grid.lap_time)}{tag}"
        if is_new_pb:
            speech_parts.append(
                f"Nowy rekord, {fmt_time_speech(lap_grid.lap_time)}, szybciej o {abs(delta):.2f} sekundy."
            )
        else:
            speech_parts.append(
                f"{fmt_time_speech(lap_grid.lap_time)}, strata {delta:.2f} sekundy."
            )
    lines.append(header)
    lines.append(f"Tor: {lap_grid.track} | Auto: {lap_grid.car}")

    if ref_grid is not None:
        diffs = compare_laps(lap_grid, ref_grid)
        losses = sorted([c for c in diffs if c.dt > 0.04], key=lambda c: c.dt, reverse=True)
        gains = sorted([c for c in diffs if c.dt < -0.05], key=lambda c: c.dt)

        if losses:
            lines.append("Najwieksze straty vs PB:")
            for c in losses[:3]:
                lines.append(
                    f"  - {c.name:<16} +{c.dt:.2f} s | szczyt {c.apex_spd:.1f} vs {c.ref_apex_spd:.1f} km/h ({c.reason})"
                )
            top = losses[0]
            speech_parts.append(f"Najwieksza strata: {top.name}, plus {top.dt:.2f}, {top.reason}.")
            if len(losses) >= 2 and losses[1].dt >= 0.08:
                c2 = losses[1]
                speech_parts.append(f"Oraz {c2.name}, plus {c2.dt:.2f}.")
        elif not is_new_pb:
            lines.append("Rowny przejazd, brak pojedynczego duzego bledu.")

        if gains:
            best_g = gains[0]
            lines.append(
                f"Najwiekszy zysk:  {best_g.name:<16} {best_g.dt:.2f} s | szczyt {best_g.apex_spd:.1f} vs {best_g.ref_apex_spd:.1f} km/h"
            )

    # Opony i paliwo
    fl, fr, rl, rr = pressures
    tfl, tfr, trl, trr = temps
    wfl, wfr, wrl, wrr = wear
    lines.append(
        f"Opony kPa: FL {fl:.0f} | FR {fr:.0f} | RL {rl:.0f} | RR {rr:.0f}   "
        f"Temp C: {tfl:.0f}/{tfr:.0f}/{trl:.0f}/{trr:.0f}   "
        f"Zuzycie %: {wfl:.0f}/{wfr:.0f}/{wrl:.0f}/{wrr:.0f}"
    )

    # Ostrzezenia o oponach / silniku (tylko gdy przekroczone progi)
    max_p = max(pressures)
    if max_p >= 177.0:
        idx_max = int(np.argmax(pressures))
        names_pl = ["lewy przod", "prawy przod", "lewy tyl", "prawy tyl"]
        lines.append(f"UWAGA CISNIENIE: {names_pl[idx_max]} osiagnal {max_p:.0f} kPa!")
        speech_parts.append(f"Uwaga, {names_pl[idx_max]} ma {int(round(max_p))} kilopaskali.")

    if water_c >= 102.0 or oil_c >= 110.0:
        lines.append(f"UWAGA TEMPERATURA: woda {water_c:.1f} C, olej {oil_c:.1f} C!")
        speech_parts.append("Uwaga, wysoka temperatura silnika.")

    if fuel_used and 0.5 <= fuel_used <= 10.0:
        laps_left = fuel_left / fuel_used
        lines.append(
            f"Paliwo: {fuel_left:.1f} L (~{fuel_used:.2f} L/okr., wystarczy na ok. {laps_left:.1f} okr.) | "
            f"Woda {water_c:.0f} C / Olej {oil_c:.0f} C"
        )
        if laps_left < 2.5:
            speech_parts.append(f"Uwaga paliwo, zostalo na {laps_left:.1f} okrazenia.")
    else:
        lines.append(f"Paliwo: {fuel_left:.1f} L | Woda {water_c:.0f} C / Olej {oil_c:.0f} C")

    return "\n".join(lines), " ".join(speech_parts)


def run_live(voice: bool = True, rate: int = 1, hz: float = 25.0) -> None:
    speaker = PolishSpeaker(enabled=voice, rate=rate)
    print("LMU Live Coach uruchomiony.")
    print(f"Glos: {'WLACZONY (Windows PL)' if speaker.enabled else 'WYLACZONY'} | Zapisane PB: {PB_DIR}")
    print("Czekam na uruchomiona gre Le Mans Ultimate i wyjazd na tor... (Ctrl+C aby zakonczyc)\n")

    mmap = MMapControl(lmu_data.LMUConstants.LMU_SHARED_MEMORY_FILE, lmu_data.LMUObjectOut)
    connected = False
    current_track = ""
    current_car = ""
    ref_grid: Optional[LapGrid] = None
    last_lap_num: Optional[int] = None
    lap_samples: List[LapSample] = []
    lap_start_fuel: Optional[float] = None
    had_pit_this_lap = False

    dt_sleep = 1.0 / max(10.0, hz)

    try:
        while True:
            if not connected:
                if is_lmu_running():
                    try:
                        mmap.create(0)
                        connected = True
                        print("[LMU] Polaczono z pamiecia LMU_Data.")
                    except Exception:
                        time.sleep(1.0)
                        continue
                else:
                    time.sleep(1.0)
                    continue

            try:
                mmap.update()
                d = mmap.data
            except Exception:
                connected = False
                mmap.close()
                print("[LMU] Utracono polaczenie, czekam na gre...")
                time.sleep(1.0)
                continue

            if not d.telemetry.playerHasVehicle or d.scoring.scoringInfo.mNumVehicles <= 0:
                time.sleep(0.25)
                continue

            idx = int(d.telemetry.playerVehicleIdx)
            if idx < 0 or idx >= 104:
                time.sleep(0.25)
                continue

            tv = d.telemetry.telemInfo[idx]
            sv = d.scoring.vehScoringInfo[idx]
            si = d.scoring.scoringInfo

            track = si.mTrackName.decode("utf-8", errors="replace").strip("\x00 ").strip()
            car = tv.mVehicleName.decode("utf-8", errors="replace").strip("\x00 ").strip()
            track_len = float(si.mLapDist)

            if not track or track_len < 500:
                time.sleep(0.25)
                continue

            # Zmiana toru lub auta
            if track != current_track or car != current_car:
                current_track = track
                current_car = car
                pb_file = PB_DIR / f"{slugify(track)}__{slugify(car)}.npz"
                ref_grid = LapGrid.load(pb_file)
                last_lap_num = int(sv.mTotalLaps)
                lap_samples = []
                lap_start_fuel = float(tv.mFuel)
                had_pit_this_lap = bool(sv.mInPits)
                print(f"\n[SESJA] Tor: {track} ({track_len:.0f} m) | Auto: {car}")
                if ref_grid:
                    print(f"[PB] Wczytano wzorzec: {fmt_time(ref_grid.lap_time)}")
                    speaker.say(f"Polaczono. {track}. Rekord {fmt_time_speech(ref_grid.lap_time)}.")
                else:
                    print("[PB] Brak zapisanego wzorca - pierwsze czyste okrazenie bedzie baza.")
                    speaker.say(f"Polaczono. {track}. Brak rekordu, jade po pierwsze okrazenie bazowe.")

            lap_num = int(sv.mTotalLaps)
            in_pits = bool(sv.mInPits)
            if in_pits:
                had_pit_this_lap = True

            # Wykrycie ukonczenia okrazenia
            if last_lap_num is not None and lap_num > last_lap_num:
                completed_lap_num = last_lap_num
                official_lt = float(sv.mLastLapTime)
                measured_lt = (lap_samples[-1].et - lap_samples[0].et) if len(lap_samples) >= 40 else -1.0
                is_official = official_lt > 20.0
                last_lap_time = official_lt if is_official else measured_lt
                fuel_now = float(tv.mFuel)
                fuel_used = (lap_start_fuel - fuel_now) if (lap_start_fuel is not None) else None

                pressures = [float(tv.mWheels[i].mPressure) for i in range(4)]
                temps = read_tyre_temps_c(tv)
                wear = [float(tv.mWheels[i].mWear * 100.0) for i in range(4)]
                water_c = float(tv.mEngineWaterTemp)
                oil_c = float(tv.mEngineOilTemp)

                if not had_pit_this_lap and last_lap_time > 20.0:
                    grid = build_lap_grid(lap_samples, track, car, last_lap_time, track_len)
                    if grid is not None:
                        is_new_pb = is_official and ref_grid is not None and grid.lap_time < ref_grid.lap_time
                        report, speech = format_report_and_speech(
                            lap_num=completed_lap_num,
                            lap_grid=grid,
                            ref_grid=ref_grid,
                            is_new_pb=is_new_pb,
                            pressures=pressures,
                            temps=temps,
                            wear=wear,
                            fuel_used=fuel_used,
                            fuel_left=fuel_now,
                            water_c=water_c,
                            oil_c=oil_c,
                        )
                        if not is_official:
                            report = "[TRACK LIMITS - NIEOFICJALNE]\n" + report
                            speech = "Track limits. " + speech
                        print("\n" + report)
                        speaker.say(speech)

                        if is_official and (ref_grid is None or is_new_pb):
                            ref_grid = grid
                            pb_file = PB_DIR / f"{slugify(track)}__{slugify(car)}.npz"
                            ref_grid.save(pb_file)
                    else:
                        print(f"\n[OKR {completed_lap_num}] {fmt_time(last_lap_time)} (niepelne probkowanie, pominieto porownanie)")
                else:
                    print(f"\n[OKR {completed_lap_num}] Okrazenie wyjazdowe / pit - pominieto.")

                # Reset na nowe okrazenie
                last_lap_num = lap_num
                lap_samples = []
                lap_start_fuel = fuel_now
                had_pit_this_lap = in_pits

            elif last_lap_num is not None and lap_num < last_lap_num:
                # Restart sesji / powrot do garazu
                last_lap_num = lap_num
                lap_samples = []
                lap_start_fuel = float(tv.mFuel)
                had_pit_this_lap = in_pits

            # Zbieranie probek w trakcie okrazenia
            speed_ms = math.sqrt(tv.mLocalVel.x**2 + tv.mLocalVel.y**2 + tv.mLocalVel.z**2)
            speed_kmh = speed_ms * 3.6
            dist = float(sv.mLapDist)
            if dist < 0:
                dist += track_len
            et = float(tv.mElapsedTime - tv.mLapStartET)
            if 0.0 <= dist <= track_len and et >= 0.0 and not in_pits:
                if not (et < 5.0 and dist > track_len * 0.85):
                    lap_samples.append(
                        LapSample(
                            dist=dist,
                            et=et,
                            speed_kmh=speed_kmh,
                            throttle=float(tv.mUnfilteredThrottle),
                            brake=float(tv.mUnfilteredBrake),
                        )
                    )

            time.sleep(dt_sleep)

    except KeyboardInterrupt:
        print("\nZakonczono LMU Live Coach.")
    finally:
        speaker.close()
        if connected:
            mmap.close()


def run_self_test(speak: bool = False) -> None:
    """Test na sucho z syntetycznym okrazeniem na Watkins Glen (L5 vs wolniejsze L6)."""
    track_len = 5404.0
    d = np.arange(0.0, track_len, 10.0)
    # Symulacja profilu predkosci z zakretami Watkins Glen
    base_v = np.full_like(d, 230.0)
    for m, v_min in [(360, 128), (1992, 176), (2316, 168), (2798, 135), (3292, 119), (3974, 115), (4296, 104), (4754, 181), (5016, 157)]:
        base_v -= (230.0 - v_min) * np.exp(-0.5 * ((d - m) / 65.0) ** 2)

    ref_dt = 10.0 / (base_v / 3.6)
    ref_t = np.cumsum(ref_dt) - ref_dt[0]
    ref_b = (np.gradient(base_v) < -3.0).astype(float)
    ref = LapGrid("Watkins Glen International", "Lexus RCF LMGT3", float(ref_t[-1]), track_len, d, ref_t, base_v, np.ones_like(d), ref_b)

    # Symulowane wolniejsze okrazenie: strata w T6 (2798m) i T9 (4296m)
    lap_v = base_v.copy()
    lap_v -= 5.0 * np.exp(-0.5 * ((d - 2798) / 60.0) ** 2)
    lap_v -= 4.0 * np.exp(-0.5 * ((d - 4296) / 60.0) ** 2)
    lap_dt = 10.0 / (lap_v / 3.6)
    lap_t = np.cumsum(lap_dt) - lap_dt[0]
    lap = LapGrid("Watkins Glen International", "Lexus RCF LMGT3", float(lap_t[-1]), track_len, d, lap_t, lap_v, np.ones_like(d), ref_b)

    report, speech = format_report_and_speech(
        lap_num=6,
        lap_grid=lap,
        ref_grid=ref,
        is_new_pb=False,
        pressures=[178.0, 168.0, 173.0, 169.0],
        temps=[92.0, 81.0, 85.0, 79.0],
        wear=[91.0, 93.0, 92.0, 93.0],
        fuel_used=3.21,
        fuel_left=18.5,
        water_c=86.0,
        oil_c=93.0,
    )
    print(report)
    print("\n[TESTOWY KOMUNIKAT GLOSOWY]:", speech)
    if speak:
        sp = PolishSpeaker(enabled=True, rate=1)
        sp.say(speech)
        time.sleep(6.0)
        sp.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="LMU Live Coach - analiza na zywo z LMU_Data")
    parser.add_argument("--no-voice", action="store_true", help="Wylacz komunikaty glosowe")
    parser.add_argument("--rate", type=int, default=1, help="Predkosc mowy (-5 do 5, domyslnie 1)")
    parser.add_argument("--hz", type=float, default=25.0, help="Czestotliwosc probkowania (domyslnie 25 Hz)")
    parser.add_argument("--test", action="store_true", help="Uruchom test na sucho bez jazdy")
    parser.add_argument("--test-voice", action="store_true", help="Test na sucho + odczyt glosowy")
    args = parser.parse_args()

    if args.test or args.test_voice:
        run_self_test(speak=args.test_voice)
    else:
        run_live(voice=not args.no_voice, rate=args.rate, hz=args.hz)


if __name__ == "__main__":
    main()
