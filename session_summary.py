"""
Lekki eksporter podsumowan sesji Deltamaxx (.md) do folderu session_summaries/.
Bez surowych probek co klatke - zoptymalizowany pod szybka analize i niski koszt tokenow AI.
"""

from __future__ import annotations

import datetime as dt
import pathlib
from collections import defaultdict
from typing import Any, Dict, List, Optional

import numpy as np

import sys

from lmu_live_coach import fmt_time, slugify

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
APP_DIR = pathlib.Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else SCRIPT_DIR
SUMMARIES_DIR = APP_DIR / "session_summaries"
SUMMARIES_DIR.mkdir(parents=True, exist_ok=True)


def _fmt_delta(val: Optional[float]) -> str:
    if val is None:
        return "—"
    sign = "+" if val >= 0 else "-"
    return f"{sign}{abs(val):.3f} s"


def _fmt_delta_short(val: float) -> str:
    sign = "+" if val >= 0 else "-"
    return f"{sign}{abs(val):.2f}s"


def _summarize_corner_reason(items: List[Any], avg_spd: float, ref_spd: float) -> str:
    """Wylicza realna srednia przyczyne straty w zakrecie (zamiast losowego pierwszego stringa)."""
    dv_apex = avg_spd - ref_spd
    early_brakes = [float(getattr(x, "early_brake_m", 0.0)) for x in items]
    dv_exits = [float(getattr(x, "dv_exit", 0.0)) for x in items]
    avg_eb = float(np.mean(early_brakes)) if early_brakes else 0.0
    avg_exit = float(np.mean(dv_exits)) if dv_exits else 0.0

    if dv_apex <= -2.0:
        return f"śr. wolniej w szczycie o {abs(dv_apex):.1f} km/h"
    if avg_eb >= 8.0:
        return f"hamowanie śr. ok. {int(round(avg_eb))} m wcześniej"
    if avg_exit <= -2.0:
        return f"śr. wolniejsze wyjście o {abs(avg_exit):.1f} km/h"
    if dv_apex >= 2.0:
        return f"szybciej w szczycie (+{dv_apex:.1f} km/h), strata na wejściu/wyjściu"
    return "linia lub moment gazu"


def save_session_summary(
    laps: List[Any],
    out_dir: pathlib.Path = SUMMARIES_DIR,
    tag: str = "",
) -> Optional[pathlib.Path]:
    """Zapisuje kompaktowe podsumowanie sesji z listy obiektow LapEvent."""
    if not laps:
        return None

    out_dir.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now()
    last_ev = laps[-1]
    track = last_ev.lap_grid.track or "Nieznany tor"
    car = last_ev.lap_grid.car or "Nieznane auto"

    # Wykryj tryb sesji (Qual/PB vs Wyscig)
    race_laps = [ev for ev in laps if getattr(ev, "race_mode", False)]
    is_race_session = len(race_laps) > len(laps) / 2
    ref_name = "śr. 5 okr." if is_race_session else "PB"

    # Czas odniesienia PB (z wydarzen w trybie Qual/PB; w wyscigu z ostatniego ref_grid)
    qual_pb_times = [ev.ref_grid.lap_time for ev in laps if ev.ref_grid is not None and not getattr(ev, "race_mode", False)]
    all_ref_times = [ev.ref_grid.lap_time for ev in laps if ev.ref_grid is not None]
    ref_pb = min(qual_pb_times) if qual_pb_times else (all_ref_times[-1] if all_ref_times else None)

    clean_laps = [ev for ev in laps if getattr(ev, "is_official", True)]
    best_ev = min(clean_laps, key=lambda e: e.lap_grid.lap_time) if clean_laps else min(laps, key=lambda e: e.lap_grid.lap_time)
    best_time = best_ev.lap_grid.lap_time

    # Szybkie okrążenia do uśredniania zakrętów (wykluczamy bardzo wolne startowe/dogrzewkowe > best + 2.5s)
    fast_diff_laps = [ev for ev in laps if ev.diffs and (ev.lap_grid.lap_time - best_time) <= 2.5]
    if not fast_diff_laps:
        fast_diff_laps = [ev for ev in laps if ev.diffs]

    lines: List[str] = []
    lines.append(f"# Deltamaxx — Podsumowanie sesji ({track})")
    lines.append("")
    lines.append(f"- **Data:** {now.strftime('%Y-%m-%d %H:%M')}")
    lines.append(f"- **Tor:** {track}")
    lines.append(f"- **Auto:** {car}")
    lines.append(f"- **Tryb:** {'Wyścig (odniesienie: śr. 5 okr.)' if is_race_session else 'Qual / PB'}")
    lines.append(f"- **Okrążenia:** {len(laps)} (czystych: {len(clean_laps)}, track limits: {len(laps) - len(clean_laps)})")
    lines.append(f"- **Najlepsze w sesji:** `{fmt_time(best_time)}` (L{best_ev.lap_num})")
    lines.append(
        f"- **Odniesienie {ref_name}:** `{fmt_time(ref_pb)}`" if ref_pb else f"- **Odniesienie {ref_name}:** brak (pierwsza baza)"
    )
    lines.append("")

    # 1. Tabela okrazen
    lines.append("## 1. Ukończone okrążenia")
    lines.append("")
    lines.append(f"| Okr. | Czas | Delta vs {ref_name} | Delta vs Best sesji | Status | Paliwo |")
    lines.append("|---:|---:|---:|---:|---|---:|")
    for ev in laps:
        lt = ev.lap_grid.lap_time
        ev_ref_t = ev.ref_grid.lap_time if ev.ref_grid is not None else ref_pb
        d_pb = (lt - ev_ref_t) if ev_ref_t is not None else None
        d_best = lt - best_time
        if getattr(ev, "is_official", True):
            if ev.is_new_pb and not is_race_session:
                status = "NOWE PB"
            elif d_best > 4.0:
                status = "czyste (start/wolne)"
            else:
                status = "czyste"
        else:
            status = "track limits"
        fuel_s = f"{ev.fuel_used:.2f} L" if (ev.fuel_used and 0.5 <= ev.fuel_used <= 10.0) else "—"
        lines.append(
            f"| L{ev.lap_num} | {fmt_time(lt)} | {_fmt_delta(d_pb)} | {_fmt_delta(d_best)} | {status} | {fuel_s} |"
        )
    lines.append("")

    # 2. Podsumowanie zakret po zakrecie (z szybkich okrazen + kolumna dla Best okr.)
    corner_groups: Dict[str, List[Any]] = defaultdict(list)
    corner_order: Dict[str, int] = {}
    for ev in fast_diff_laps:
        for c in ev.diffs:
            corner_groups[c.name].append(c)
            corner_order[c.name] = c.apex_m

    best_lap_diffs: Dict[str, Any] = {c.name: c for c in (best_ev.diffs or [])}

    corner_stats = []
    for name, items in corner_groups.items():
        dts = [x.dt for x in items]
        spds = [x.apex_spd for x in items]
        ref_spd = float(np.mean([x.ref_apex_spd for x in items]))
        avg_spd = float(np.mean(spds))
        best_c = best_lap_diffs.get(name)
        reason = _summarize_corner_reason(items, avg_spd, ref_spd)
        corner_stats.append(
            {
                "name": name,
                "apex_m": corner_order[name],
                "avg_dt": float(np.mean(dts)),
                "worst_dt": float(np.max(dts)),
                "best_dt": float(np.min(dts)),
                "best_lap_dt": float(best_c.dt) if best_c is not None else None,
                "best_lap_spd": float(best_c.apex_spd) if best_c is not None else None,
                "best_lap_reason": best_c.reason if best_c is not None else None,
                "avg_spd": avg_spd,
                "min_spd": float(np.min(spds)),
                "ref_spd": ref_spd,
                "reason": reason,
            }
        )

    lines.append(f"## 2. Zakręt po zakręcie (względem {ref_name}, szybkie okr.: {len(fast_diff_laps)})")
    lines.append("")
    if corner_stats:
        lines.append(f"| Zakręt | Best (L{best_ev.lap_num}) | Śr. delta | Najgorsza | Szczyt śr./min (km/h) | {ref_name} (km/h) | Główna przyczyna |")
        lines.append("|---|---:|---:|---:|---:|---:|---|")
        for cs in sorted(corner_stats, key=lambda x: x["apex_m"]):
            best_dt_s = _fmt_delta_short(cs["best_lap_dt"]) if cs["best_lap_dt"] is not None else "—"
            lines.append(
                f"| {cs['name']} | {best_dt_s} | {_fmt_delta_short(cs['avg_dt'])} | {_fmt_delta_short(cs['worst_dt'])} "
                f"| {cs['avg_spd']:.1f} / {cs['min_spd']:.1f} | {cs['ref_spd']:.1f} | {cs['reason']} |"
            )
    else:
        lines.append(f"Brak porównania zakrętów (brak okrążenia odniesienia {ref_name} w tej sesji).")
    lines.append("")

    # 3. Opony, paliwo i silnik
    press_mat = np.array([ev.pressures for ev in laps], dtype=float)
    temp_mat = np.array([ev.temps for ev in laps], dtype=float)
    end_p = press_mat[-1]
    avg_p = np.mean(press_mat, axis=0)
    end_t = temp_mat[-1]
    avg_t = np.mean(temp_mat, axis=0)
    end_w = last_ev.wear

    valid_fuels = [ev.fuel_used for ev in laps if ev.fuel_used and 0.5 <= ev.fuel_used <= 10.0]
    avg_fuel = float(np.mean(valid_fuels)) if valid_fuels else None
    max_water = max(ev.water_c for ev in laps)
    max_oil = max(ev.oil_c for ev in laps)

    lines.append("## 3. Opony, paliwo i temperatury")
    lines.append("")
    lines.append(
        f"- **Ciśnienia koniec (kPa) FL/FR/RL/RR:** {end_p[0]:.1f} / {end_p[1]:.1f} / {end_p[2]:.1f} / {end_p[3]:.1f} "
        f"(śr.: {avg_p[0]:.1f} / {avg_p[1]:.1f} / {avg_p[2]:.1f} / {avg_p[3]:.1f})"
    )
    lines.append(
        f"- **Temperatury rdzeń koniec (°C) FL/FR/RL/RR:** {end_t[0]:.0f} / {end_t[1]:.0f} / {end_t[2]:.0f} / {end_t[3]:.0f} "
        f"(śr.: {avg_t[0]:.0f} / {avg_t[1]:.0f} / {avg_t[2]:.0f} / {avg_t[3]:.0f})"
    )
    lines.append(f"- **Stan opon koniec (% pozostało) FL/FR/RL/RR:** {end_w[0]:.1f} / {end_w[1]:.1f} / {end_w[2]:.1f} / {end_w[3]:.1f}")
    if avg_fuel is not None:
        laps_left = last_ev.fuel_left / avg_fuel
        lines.append(f"- **Paliwo:** śr. {avg_fuel:.2f} L/okr., na końcu {last_ev.fuel_left:.1f} L (~{laps_left:.1f} okr.)")
    else:
        lines.append(f"- **Paliwo na końcu:** {last_ev.fuel_left:.1f} L")
    lines.append(f"- **Silnik max:** woda {max_water:.1f}°C, olej {max_oil:.1f}°C")
    lines.append("")

    # 4. Kompaktowy blok DO WKLEJENIA DO AI
    top_losses = sorted([c for c in corner_stats if c["avg_dt"] > 0.02], key=lambda x: x["avg_dt"], reverse=True)[:5]
    if not top_losses and corner_stats:
        top_losses = sorted(corner_stats, key=lambda x: x["avg_dt"], reverse=True)[:3]

    best_losses = sorted(
        [c for c in corner_stats if c["best_lap_dt"] is not None and c["best_lap_dt"] > 0.02],
        key=lambda x: x["best_lap_dt"],
        reverse=True,
    )[:3]

    lines.append("## DO WKLEJENIA DO AI")
    lines.append("")
    lines.append("```text")
    lines.append(f"LMU SESJA | {now.strftime('%Y-%m-%d %H:%M')} | {track} | {car}")
    pb_str = fmt_time(ref_pb) if ref_pb else "brak"
    gap_str = _fmt_delta(best_time - ref_pb) if ref_pb else "baza"
    lines.append(
        f"OKRAZENIA: {len(laps)} (czyste: {len(clean_laps)}) | Best: {fmt_time(best_time)} (L{best_ev.lap_num}) | {ref_name}: {pb_str} ({gap_str})"
    )
    lap_list = ", ".join(
        f"L{ev.lap_num}:{fmt_time(ev.lap_grid.lap_time)}{'[TL]' if not getattr(ev, 'is_official', True) else ''}"
        for ev in laps[-10:]
    )
    lines.append(f"CZASY: {lap_list}")
    if best_losses:
        b_parts = ", ".join(
            f"{c['name']} {_fmt_delta_short(c['best_lap_dt'])} ({c['best_lap_spd']:.1f} vs {c['ref_spd']:.1f} km/h)"
            for c in best_losses
        )
        lines.append(f"BEST OKR. L{best_ev.lap_num} STRATY: {b_parts}")
    if top_losses:
        lines.append(f"SR. STRATY W ZAKRETACH (vs {ref_name}, szybkie okr.):")
        for c in top_losses:
            lines.append(
                f"  - {c['name']}: sr. {_fmt_delta_short(c['avg_dt'])} (max {_fmt_delta_short(c['worst_dt'])}), "
                f"szczyt {c['avg_spd']:.1f} vs {c['ref_spd']:.1f} km/h ({c['reason']})"
            )
    lines.append(
        f"OPONY KONIEC: kPa {end_p[0]:.0f}/{end_p[1]:.0f}/{end_p[2]:.0f}/{end_p[3]:.0f} | "
        f"C(rdzen) {end_t[0]:.0f}/{end_t[1]:.0f}/{end_t[2]:.0f}/{end_t[3]:.0f} | "
        f"stan% {end_w[0]:.1f}/{end_w[1]:.1f}/{end_w[2]:.1f}/{end_w[3]:.1f}"
    )
    fuel_line = f"{avg_fuel:.2f} L/okr., zostalo {last_ev.fuel_left:.1f} L" if avg_fuel else f"zostalo {last_ev.fuel_left:.1f} L"
    lines.append(f"PALIWO/SILNIK: {fuel_line} | woda max {max_water:.0f}C, olej max {max_oil:.0f}C")
    lines.append("```")
    lines.append("")

    suffix = f"_{slugify(tag)}" if tag else ""
    fname = f"{now.strftime('%Y-%m-%d_%H-%M-%S')}_{slugify(track)}{suffix}.md"
    out_path = out_dir / fname
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path
