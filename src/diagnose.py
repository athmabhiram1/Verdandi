"""Diagnosis layer: attribution + sensor/process + rung/hop + onset (alongside detector).

Detector stays frozen (invariant HistGBM). This module only runs on
windows the detector fired on (silent on clean by construction).
Ground-truth columns (root_id_step, hop_step, sensor_vs_process,
mag_rung) are NEVER used here except in tests/evaluation.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.twin import compute_hop

RUNG_CUT = 3.5


def episode_nominal(g: pd.DataFrame, obs_cols: list[str], n: int = 30) -> np.ndarray:
    """Per-channel nominal level from episode clean prefix (causal)."""
    return np.array(
        [g[c].to_numpy(dtype=float)[:n].mean() for c in obs_cols], dtype=float
    )


def robust_sigma(g: pd.DataFrame, obs_cols: list[str], n: int = 30) -> np.ndarray:
    """Per-channel MAD-based sigma from clean prefix (floor 1e-9)."""
    out = []
    for c in obs_cols:
        v = g[c].to_numpy(dtype=float)[:n]
        out.append(max(float(np.median(np.abs(v - np.median(v))) * 1.4826), 1e-9))
    return np.array(out, dtype=float)


def attribute_machine(
    seg: pd.DataFrame, obs_cols: list[str], nominal: np.ndarray, sigma: np.ndarray
) -> tuple[str, float]:
    """Argmax |last - nominal|/sigma over obs channels (alongside only)."""
    scores = {}
    last = seg.iloc[-1]
    for j, c in enumerate(obs_cols):
        scores[c] = abs(float(last[c]) - nominal[j]) / sigma[j]
    best = max(scores, key=lambda k: scores[k])
    machine = best.removeprefix("obs_")
    return machine, float(scores[best])


def classify_coordination(
    seg: pd.DataFrame,
    obs_cols: list[str],
    nominal: np.ndarray,
    sigma: np.ndarray,
    k: float = 3.0,
) -> str:
    """RBC-style: >=2 channels over kσ → process else sensor."""
    n_hit = 0
    last = seg.iloc[-1]
    for j, c in enumerate(obs_cols):
        if abs(float(last[c]) - nominal[j]) / sigma[j] > k:
            n_hit += 1
    return "process" if n_hit >= 2 else "sensor"


def estimate_rung(max_abs_sigma: float, cut: float = RUNG_CUT) -> str:
    """Severity readout: incipient (<cut) vs caricature (>=cut)."""
    return "caricature" if max_abs_sigma >= cut else "incipient"


def diagnose_window(
    seg: pd.DataFrame,
    obs_cols: list[str],
    nominal: np.ndarray,
    sigma: np.ndarray,
) -> dict:
    """Full per-window diagnosis dict (trigger-gated by caller)."""
    machine, score = attribute_machine(seg, obs_cols, nominal, sigma)
    coord = classify_coordination(seg, obs_cols, nominal, sigma)
    rung = estimate_rung(score)
    return {
        "machine": machine,
        "score_sigma": round(float(score), 3),
        "coord_class": coord,
        "rung": rung,
        "hop_est": 0,
    }


def _znorm(x: np.ndarray, n: int = 30) -> np.ndarray:
    """Prefix-robust z-score (median/MAD of first n ticks)."""
    pre = np.asarray(x, dtype=float)[:n]
    med = float(np.median(pre))
    mad = float(np.median(np.abs(pre - med)) * 1.4826) or 1e-9
    return (np.asarray(x, dtype=float) - med) / mad


def machine_onset(
    g: pd.DataFrame,
    obs_col: str,
    nominal_j: float,
    sigma_j: float,
    k: float = 2.5,
    method: str = "pelt",
) -> tuple[int, str]:
    """Onset tick for one machine: first state deviation else residual crossing.

    Returns (tick, kind) with kind in {state, residual, none}.
    method selects the residual-leg segmenter: "pelt" (single penalty 10.0)
    or "crops" (elbow over a penalty grid; fewer texture false onsets).
    """
    state_col = f"state_{obs_col[4:]}" if obs_col.startswith("obs_") else None
    steps = g["step"].to_numpy() if "step" in g.columns else np.arange(len(g))
    start_i = int(np.searchsorted(np.asarray(steps), 100))  # faults start >=120;
    # plant transient (30-70) is not an onset. Nominal stays prefix 0-30.
    machine = obs_col.removeprefix("obs_")
    # Counter path (delay signature): tputlag is a cycling counter, so a
    # bare positive run is normal. Fire only on runs exceeding the
    # prefix max, sustained 3+ ticks. Breakdown is covered by the state
    # path (DOWN); downrun is skipped (natural downruns look identical).
    cc = f"tputlag_{machine}"
    if cc in g.columns:
        cv = g[cc].to_numpy(dtype=float)
        pmax = float(cv[:start_i].max(initial=0.0))
        run = 0
        for i in range(start_i, len(cv)):
            run = run + 1 if cv[i] > pmax else 0
            if run >= 3:
                return int(steps[i - 2]), "counter"
    if state_col and state_col in g.columns:
        st = g[state_col].to_numpy()[start_i:]
        pre = g[state_col].to_numpy()[:start_i]
        pre_run = float((pre == "RUN").mean())
        for kk in range(len(st) - 2):
            w = st[kk : kk + 3]
            # sustained non-RUN run; DOWN always counts, STARVED/BLOCKED
            # only if prefix was clean-RUN dominated (else transient)
            if (w != "RUN").all() and ("DOWN" in w or pre_run > 0.8):
                return int(steps[start_i + kk]), "state"
    v = g[obs_col].to_numpy(dtype=float)
    score = np.abs(v - nominal_j) / sigma_j
    # Residual path: PELT on prefix-z-scored series + jump confirm.
    # (Raw-score penalty is on the wrong scale: 76 noise segments wash
    # out contrast. z-scores restore the BIC geometry.)
    from src.onset import pelt_l2

    z = _znorm(score)
    for cp in pelt_l2(z, penalty=10.0, min_size=5):
        if cp < start_i + 10 or cp >= len(v) - 20:
            continue
        pre = float(np.mean(z[cp - 10 : cp]))
        post = float(np.mean(z[cp : cp + 20]))
        # Fault shifts sustain (bias constant, drift ramp); texture reverts.
        if post - pre > 2.5 and post > k:
            return int(steps[cp]), "residual"
    return -1, "none"


def diagnose_multi_origin(
    g: pd.DataFrame,
    obs_cols: list[str],
    oracle_onset: dict[str, int] | None = None,
) -> list[dict]:
    """One entry per affected machine, ordered by onset (multi-start).

    Structural coordination: own DOWN/BLOCKED at onset → process-origin
    candidate; STARVED-only → downstream symptom; obs-only residual with
    states clean → sensor. Silent on clean: machines with no onset omitted.
    oracle_onset maps machine -> GT tick (ablation only: GT as input to
    isolate onset quality from ranking quality; never in production).
    """
    g = g.sort_values("step").reset_index(drop=True) if "step" in g.columns else g
    nom = episode_nominal(g, obs_cols)
    sig = robust_sigma(g, obs_cols)
    entries = []
    for j, c in enumerate(obs_cols):
        machine = c.removeprefix("obs_")
        if oracle_onset is not None and machine in oracle_onset:
            tick, kind = int(oracle_onset[machine]), "oracle"
        else:
            tick, kind = machine_onset(g, c, float(nom[j]), float(sig[j]))
        if tick < 0:
            continue
        confirmed: int | None = tick  # machine_onset is already PELT/state-confirmed
        v = g[c].to_numpy(dtype=float)
        state_col = f"state_{machine}"
        own = (
            str(g[g["step"] == tick][state_col].iloc[0])
            if state_col in g.columns
            and "step" in g.columns
            and (g["step"] == tick).any()
            else "RUN"
        )
        seg = g[g["step"] >= tick].head(16) if "step" in g.columns else g.head(16)
        coord = classify_coordination(seg, obs_cols, nom, sig) if len(seg) else "sensor"
        # Structural override: STARVED-only with no local DOWN = symptom,
        # but keep sensor/process from coordination for the report.
        entries.append(
            {
                "machine": machine,
                "onset": tick,
                "onset_kind": kind,
                "onset_confirmed": confirmed,
                "own_state": own,
                "coord_class": coord,
                "rung": estimate_rung(float(np.abs(v - nom[j]).max() / sig[j])),
                "hop_est": 0,
            }
        )

    def _rank(r: dict) -> tuple[int, int]:
        # Direction signature first: state-DOWN origin beats texture.
        # STARVED-only = downstream symptom; residual-RUN = last resort.
        if r["onset_kind"] == "state" and r["own_state"] == "DOWN":
            return (0, r["onset"])
        if r["own_state"] == "STARVED" and r["onset_kind"] != "counter":
            return (3, r["onset"])
        # "oracle" (ablation GT tick) competes exactly like an estimated
        # state/counter onset: perfect information, same ranking rules.
        if r["onset_kind"] in ("state", "counter", "oracle"):
            return (1, r["onset"])
        return (2, r["onset"])

    entries.sort(key=_rank)
    # hop_est: 0 for earliest (root candidate), BFS hop for the rest is
    # assigned by the caller with topology; default sequential here.
    for i, r in enumerate(entries):
        r["hop_est"] = 0 if i == 0 else r["hop_est"]
    return entries


def first_trigger(
    scores: np.ndarray, starts: np.ndarray, thr: float = 0.8
) -> int | None:
    """First window-start with score >= thr (locked operating point)."""
    s = np.asarray(scores, dtype=float)
    st = np.asarray(starts, dtype=int)
    hot = np.flatnonzero(s >= thr)
    return int(st[hot[0]]) if len(hot) else None


def confirm_trigger(
    scores: np.ndarray, starts: np.ndarray, thr: float = 0.8, m: int = 2, n: int = 3
) -> int | None:
    """M-of-N persistence confirm: first window-start whose trailing N
    windows contain >= M hot scores. Unconfirmed triggers stay pending
    (caller abstains from diagnosis). k=1 is first_trigger (no confirm)."""
    s = np.asarray(scores, dtype=float)
    st = np.asarray(starts, dtype=int)
    hot = (s >= thr).astype(int)
    for i in range(len(hot)):
        if hot[max(0, i - n + 1) : i + 1].sum() >= m:
            return int(st[i])
    return None


def abstain_reason(
    scores: np.ndarray, thr: float = 0.8, hi: float = 0.9, margin: float = 0.1
) -> str | None:
    """Selective-diagnosis gate: None = confident, else reason to abstain.

    maxscore < hi → low-confidence; top1-top2 < margin → ambiguous.
    (Top-2 needs per-family scores; margin check applies where available.)
    """
    s = np.asarray(scores, dtype=float)
    if float(s.max()) < hi:
        return "low-confidence"
    top2 = np.sort(s)[-2:]
    if len(top2) == 2 and float(top2[1] - top2[0]) < margin:
        return "ambiguous-margin"
    return None


def diagnose_from_trigger(
    g: pd.DataFrame,
    obs_cols: list[str],
    trigger: int,
    back: int = 16,
    oracle_onset: dict[str, int] | None = None,
    delay: int = 0,
) -> list[dict]:
    """Trigger-gated multi-origin diagnosis (alongside frozen detector).

    Drops onsets before trigger-back (pre-trigger texture is not the
    fault), then ranks by direction signature and onset distance to the
    trigger. Silent on clean: caller only invokes on fired windows.
    oracle_onset maps machine -> GT tick (ablation only, see
    diagnose_multi_origin). delay shifts the association point to
    trigger+delay: windowed detection fires early (left overlap), so the
    true onset sits ~D ticks after the trigger, not at it.
    """
    out = diagnose_multi_origin(g, obs_cols, oracle_onset=oracle_onset)
    # Ablation-only: oracle (GT) entries bypass the back gate so the true
    # root always competes; estimated entries are gated unchanged.
    kept = [
        r for r in out if r["onset"] >= trigger - back or r["onset_kind"] == "oracle"
    ]
    assoc = trigger + delay

    def _trank(r: dict) -> tuple[int, int, int]:
        if r["onset_kind"] == "state" and r["own_state"] == "DOWN":
            base = 0
        elif r["own_state"] == "STARVED" and r["onset_kind"] != "counter":
            return (3, abs(r["onset"] - assoc), r["onset"])
        elif r["onset_kind"] in ("state", "counter", "oracle"):
            base = 1
        else:
            base = 2
        return (base, abs(r["onset"] - assoc), r["onset"])

    kept.sort(key=_trank)
    # hop_est from the real twin DAG: 0 at the top candidate, BFS hops
    # downstream/upstream, -1 where unreachable (no forced path).
    if kept:
        top = kept[0]["machine"]
        kept[0]["hop_est"] = 0
        for r in kept[1:]:
            h = compute_hop(top, r["machine"], max_depth=3)
            r["hop_est"] = int(h) if h is not None else -1
    return kept


# Delay-mass noise floor: "unknown" family trips only at/above this many
# injected steps (mirrors the machine_onset counter run>=3 rule below).
_DELAY_NOISE_FLOOR = 3


def _delay_starved_inputs(
    g,
    root: str,
    evidence: dict[str, dict],
    edges: dict[str, list[str]],
    kept: list[dict],
) -> tuple[float, float, int, float] | None:
    """Derive (injected, starved, shield) inputs for the delay mass gate.

    Steps-to-steps: injected = tputlag_{root} steps above the pre-onset
    max from the root onset onward; starved = STARVED steps summed over
    downstream evidence machines from the root onset onward (state match
    is case-insensitive with explicit NaN exclusion, so categorical or
    mixed-case frames count the same); n_downstream = downstream evidence
    machines reachable from root (0 for sinks -> vacuous); shield = queued
    buffer cover at the latest step before the root onset (0.0 when no
    buffer columns or no prior step, robust to unsorted/noncontiguous
    steps). Returns None when the episode carries no delay signature (no
    tputlag column at the root candidate): gate not applicable, pass
    through unchanged.
    """
    import numpy as np

    t0 = next((r["onset"] for r in kept if r["machine"] == root), None)
    cc = f"tputlag_{root}"
    if t0 is None or cc not in g.columns:
        return None
    steps = (
        g["step"].to_numpy() if "step" in g.columns else np.arange(len(g))
    )
    cv = g[cc].to_numpy(dtype=float)
    pre = steps < t0
    pmax = float(cv[pre].max(initial=0.0)) if pre.any() else 0.0
    injected = float(((steps >= t0) & (cv > pmax)).sum())
    if injected <= 0:
        return None
    seen = {root}
    queue = [root]
    while queue:
        u = queue.pop(0)
        for v in edges.get(u, []) or []:
            if v not in seen:
                seen.add(v)
                queue.append(v)
    down = sorted(m for m in evidence if m != root and m in seen)
    starved = 0.0
    for m in down:
        sc = f"state_{m}"
        if sc in g.columns:
            sv = g[sc]
            hit = sv.notna() & (sv.astype(str).str.upper() == "STARVED")
            starved += float(((steps >= t0) & hit.to_numpy()).sum())
    shield = 0.0
    buf_cols = [c for c in g.columns if c.startswith("buffer_")]
    if buf_cols and "step" in g.columns:
        sarr = g["step"].to_numpy()
        prior = sarr[sarr < t0]
        if len(prior):
            prow = g[g["step"] == prior.max()].head(1)
            shield = float(prow[buf_cols].to_numpy(dtype=float).sum())
    return (injected, starved, len(down), shield)


def diagnose_incident(
    g,
    obs_cols: list[str],
    trigger: int,
    edges: dict[str, list[str]],
    store=None,
    seed: int = 0,
    fault_family: str = "unknown",
    back: int = 16,
    h: int = 150,
    forecast_fn=None,
    scores: dict[str, float] | None = None,
    calibrator: dict | None = None,
) -> dict:
    """Full gated diagnosis: onsets → radius-2 candidates → rank → path → link → report.

    forecast_fn(root, t_det) -> [(machine, tick, hop_est)]; default None
    (no forecast branch). store: IncidentStore or None (no persistence).
    Silent-on-clean shape: empty kept entries -> abstain report, never a guess.
    """
    from src.incidents_store import IncidentStore  # noqa: F401 (re-export hint)
    from src.possibility import (
        assert_delay_starved_mass,
        neighborhood,
        rank_nodes,
        upstream_paths,
    )
    from src.report import build_report

    kept = diagnose_from_trigger(g, obs_cols, trigger, back=back)
    # Gate-order note (vs t-calibration-61/PR36): `calibrator` is accepted
    # for signature compatibility but NOT applied here — the calibration
    # gate lives in that lane and must run AFTER this mass gate, so a
    # physics-distrusted episode abstains before confidence gating and
    # before any store writes. Lock-open here: this lane never abstains
    # on confidence.
    if not kept:
        return {
            "root": None, "fault_family": fault_family, "path": [],
            "path_prob": 0.0, "nodes": [], "upstream": "", "downstream": [],
            "linked": [], "abstain": "silent-clean",
        }
    changed = {r["machine"] for r in kept}
    anchor = max(kept, key=lambda r: r["onset"])["machine"]
    nb = neighborhood(anchor, changed, edges, radius=2)

    def _eweight(r: dict) -> float:
        # Direction signature first (mirrors diagnose_from_trigger):
        # state-DOWN origin beats everything; STARVED-only is a symptom.
        if r["onset_kind"] == "state" and r["own_state"] == "DOWN":
            return 1.0
        if r["own_state"] == "STARVED" and r["onset_kind"] != "counter":
            return 0.1
        if r["onset_kind"] in ("state", "counter", "oracle"):
            return 0.6
        return 0.3

    evidence = {}
    for r in kept:
        if r["machine"] not in nb:
            continue
        s = float(scores[r["machine"]]) if scores and r["machine"] in scores else _eweight(r)
        evidence[r["machine"]] = {"onset": r["onset"], "score": s}
    if not evidence:
        return {
            "root": None, "fault_family": fault_family, "path": [],
            "path_prob": 0.0, "nodes": [], "upstream": "", "downstream": [],
            "linked": [], "abstain": "low-recall",
        }
    probs = rank_nodes(
        evidence, {k: list(v) for k, v in edges.items()}, trigger=anchor
    )
    if isinstance(probs, tuple):
        probs = probs[0]
    # Upstream path enumeration: anchor first, extend while the new head
    # was affected (score >= tau), rank all, choose the best.
    # Delay STARVED-mass trust gate (candidate #1): the top-ranked root's
    # injected delay mass must account for downstream STARVED mass (Twin F5
    # conservation + visibility). A decoupled delay (ep 41242: injected mass
    # vanishes with empty buffers) would otherwise promote a phantom path
    # into root/path. Trip -> NEW distinct abstain code decoupled-delay
    # (all existing codes REJECTED: silent-clean/low-recall mean empty
    # evidence, single-node is owned by src/report.py path formation).
    # Downstream-safe: the trip return mirrors the pre-existing empty-
    # evidence shapes in this function (silent-clean, low-recall) — root
    # None + empty path — and returns before any store writes.
    # diagnose_incident has no production callers in-repo (only
    # tests/test_pipeline.py + tests/test_diagnose.py); the packet/reporter
    # layers already handle abstain/empty shapes (src/packet.py
    # emit_packet, src/reporter.py build_card).
    # C1 (family gating): the assertion is meaningful only for delay faults,
    # so non-delay families skip entirely. "unknown" trips only on a
    # positively identified delay origin (injected steps at/above the
    # noise floor mirroring the machine_onset counter run>=3 rule); a bare
    # 1-2 step blip under "unknown" passes through. C4: inputs are integer
    # step counts (float-typed), so the committed strict inequalities
    # cannot flake at a boundary.
    if fault_family in ("delay", "unknown"):
        top1 = max(probs, key=lambda k: probs[k]) if probs else None
        if top1 is not None:
            _dm = _delay_starved_inputs(g, top1, evidence, edges, kept)
            _identified = _dm is not None and (
                fault_family != "unknown" or _dm[0] >= _DELAY_NOISE_FLOOR
            )
            if _identified:
                try:
                    assert_delay_starved_mass(*_dm)
                except AssertionError as _exc:
                    _msg = str(_exc)
                    if "CONSERVATION" not in _msg and "VISIBILITY" not in _msg:
                        raise  # not a gate leg: never swallow
                    return {
                        "root": None, "fault_family": fault_family, "path": [],
                        "path_prob": 0.0, "nodes": [], "upstream": "",
                        "downstream": [], "linked": [], "abstain": "decoupled-delay",
                        "note": f"delay-mass gate tripped: {_exc}",
                    }
    ranked = upstream_paths(evidence, edges, anchor)
    path, path_prob = ranked[0]
    root = path[0]
    t0 = next((r["onset"] for r in kept if r["machine"] == root), trigger)
    forecast = list(forecast_fn(root, t0)) if forecast_fn else []
    meta = {
        r["machine"]: {
            "onset": r["onset"], "own_state": r["own_state"],
            "metrics": [(f"obs_{r['machine']}", r["onset_kind"])],
        }
        for r in kept
    }
    linked: list = []
    if store is not None:
        inc = store.create_incident(root, fault_family, t0, seed)
        if forecast:
            store.save_prediction(inc, forecast)
        for m in path:
            mo = next((r["onset"] for r in kept if r["machine"] == m), t0)
            st = next((r["own_state"] for r in kept if r["machine"] == m), "RUN")
            _, ok = store.link_or_create(m, mo, st, seed, h=h)
            if ok:
                linked.append((m, mo))
    return build_report(
        root=root, fault_family=fault_family, scores=probs, edges=edges,
        anchor=anchor, forecast=forecast, meta=meta, linked=linked,
        paths=ranked,
    )
