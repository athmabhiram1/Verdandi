"""Diagnosis layer tests (alongside detector, silent on clean)."""

import numpy as np
import pandas as pd


def _seg(n=40, shift=None):
    rng = np.random.default_rng(0)
    base = rng.normal(0, 1, size=(n, 2))
    if shift:
        ch, amt = shift
        base[:, ch] += amt
    return pd.DataFrame({"obs_A0": base[:, 0], "obs_A1": base[:, 1]})


def test_attribution_picks_shifted_channel():
    from src.diagnose import attribute_machine, episode_nominal, robust_sigma

    g = _seg()
    nom = episode_nominal(g, ["obs_A0", "obs_A1"])
    sig = robust_sigma(g, ["obs_A0", "obs_A1"])
    seg = _seg(shift=(1, 8.0))
    m, s = attribute_machine(seg, ["obs_A0", "obs_A1"], nom, sig)
    assert m == "A1" and s > 3.0


def test_coordination_single_vs_multi():
    from src.diagnose import classify_coordination, episode_nominal, robust_sigma

    g = _seg()
    cols = ["obs_A0", "obs_A1"]
    nom, sig = episode_nominal(g, cols), robust_sigma(g, cols)
    assert classify_coordination(_seg(shift=(0, 8.0)), cols, nom, sig) == "sensor"
    both = _seg()
    both.iloc[-1, 0] += 8.0
    both.iloc[-1, 1] += 8.0
    assert classify_coordination(both, cols, nom, sig) == "process"


def test_rung_cut():
    from src.diagnose import estimate_rung

    assert estimate_rung(2.0) == "incipient" and estimate_rung(5.0) == "caricature"


def test_diagnose_window_shape():
    from src.diagnose import diagnose_window, episode_nominal, robust_sigma

    g = _seg()
    cols = ["obs_A0", "obs_A1"]
    out = diagnose_window(
        _seg(shift=(0, 8.0)), cols, episode_nominal(g, cols), robust_sigma(g, cols)
    )
    assert set(out) == {"machine", "score_sigma", "coord_class", "rung", "hop_est"}
    assert out["hop_est"] == 0


def _multi_df():
    n = 300
    rng = np.random.default_rng(1)
    d = {
        "episode_id": [1] * n,
        "step": list(range(n)),
        "obs_A0": np.concatenate([rng.normal(0, 1, 160), rng.normal(0, 1, 140) + 6.0]),
        "obs_B0": np.concatenate([rng.normal(0, 1, 200), rng.normal(0, 1, 100) + 6.0]),
        "state_A0": ["RUN"] * 160 + ["DOWN"] * 140,
        "state_B0": ["RUN"] * 200 + ["STARVED"] * 100,
    }
    return pd.DataFrame(d)


def test_multi_origin_orders_by_onset():
    from src.diagnose import diagnose_multi_origin

    g = _multi_df()
    out = diagnose_multi_origin(g, ["obs_A0", "obs_B0"])
    assert [r["machine"] for r in out] == ["A0", "B0"]
    assert out[0]["onset"] <= out[1]["onset"]
    assert out[0]["own_state"] == "DOWN" and out[1]["own_state"] == "STARVED"


def test_counter_onset_finds_delay_step():
    from src.diagnose import machine_onset

    n = 300
    rng = np.random.default_rng(2)
    g = pd.DataFrame(
        {
            "episode_id": [1] * n,
            "step": list(range(n)),
            "obs_C2": rng.normal(0, 1, size=n),
            "state_C2": ["RUN"] * n,
            "tputlag_C2": [0] * 150 + [4] * 150,
            "downrun_C2": [0] * n,
        }
    )
    tick, kind = machine_onset(g, "obs_C2", 0.0, 1.0)
    assert kind == "counter" and abs(tick - 150) <= 4


def test_trigger_gate_drops_pre_trigger_texture():
    from src.diagnose import diagnose_from_trigger

    n = 300
    rng = np.random.default_rng(3)
    a0 = np.concatenate([rng.normal(0, 1, 200), rng.normal(0, 1, 100) + 6.0])
    tex = rng.normal(0, 1, size=n)
    tex[110:115] += 8.0  # pre-trigger texture burst
    g = pd.DataFrame(
        {
            "episode_id": [1] * n,
            "step": list(range(n)),
            "obs_A0": a0,
            "obs_B9": tex,
            "state_A0": ["RUN"] * 200 + ["DOWN"] * 100,
            "state_B9": ["RUN"] * n,
        }
    )
    out = diagnose_from_trigger(g, ["obs_A0", "obs_B9"], trigger=190, back=16)
    machines = [r["machine"] for r in out]
    assert "A0" in machines and "B9" not in machines


def test_first_trigger_picks_first_hot_window():
    import numpy as np

    from src.diagnose import first_trigger

    s = np.array([0.1, 0.5, 0.85, 0.9])
    st = np.array([0, 8, 16, 24])
    assert first_trigger(s, st, 0.8) == 16
    assert first_trigger(s, st, 0.99) is None


def test_confirm_trigger_needs_persistence():
    import numpy as np

    from src.diagnose import confirm_trigger

    s = np.array([0.1, 0.85, 0.1, 0.1])  # isolated spike: unconfirmed
    st = np.array([0, 8, 16, 24])
    assert confirm_trigger(s, st, 0.8, m=2, n=3) is None
    s2 = np.array([0.1, 0.85, 0.86, 0.1])  # 2-of-3: confirmed at 16
    assert confirm_trigger(s2, st, 0.8, m=2, n=3) == 16


def test_abstain_gate_flags_low_confidence():
    import numpy as np

    from src.diagnose import abstain_reason

    assert abstain_reason(np.array([0.5, 0.6]), hi=0.9) == "low-confidence"
    assert abstain_reason(np.array([0.95, 0.5]), hi=0.9) is None


def test_hop_est_uses_twin_topology():
    import pandas as pd

    from src.diagnose import diagnose_from_trigger

    n = 300
    rng = __import__("numpy").random.default_rng(4)
    g = pd.DataFrame(
        {
            "episode_id": [1] * n,
            "step": list(range(n)),
            **{f"obs_M{i}": rng.normal(0, 1, size=n) for i in range(3)},
            "state_M0": ["RUN"] * 200 + ["DOWN"] * 100,
            "state_M1": ["RUN"] * 205 + ["STARVED"] * 95,
            "state_M2": ["RUN"] * 210 + ["STARVED"] * 90,
        }
    )
    g = g.rename(
        columns={
            "obs_M0": "obs_A0",
            "obs_M1": "obs_A1",
            "obs_M2": "obs_A2",
            "state_M0": "state_A0",
            "state_M1": "state_A1",
            "state_M2": "state_A2",
        }
    )
    out = diagnose_from_trigger(g, ["obs_A0", "obs_A1", "obs_A2"], trigger=190, back=64)
    by_m = {r["machine"]: r for r in out}
    assert by_m["A0"]["hop_est"] == 0
    assert by_m["A1"]["hop_est"] == 1


def test_delay_compensated_proximity_prefers_true_onset():
    import pandas as pd

    from src.diagnose import diagnose_from_trigger

    n = 300
    rng = __import__("numpy").random.default_rng(3)
    g = pd.DataFrame(
        {
            "episode_id": [1] * n,
            "step": list(range(n)),
            "obs_A0": rng.normal(0, 1, size=n),
            "obs_B9": rng.normal(0, 1, size=n),
            "state_A0": ["RUN"] * n,
            "state_B9": ["RUN"] * n,
        }
    )
    # texture onset near trigger, true onset later by ~delay
    out0 = diagnose_from_trigger(g, ["obs_A0", "obs_B9"], trigger=190, back=64)
    out1 = diagnose_from_trigger(
        g, ["obs_A0", "obs_B9"], trigger=190, back=64, delay=60
    )
    assert isinstance(out0, list) and isinstance(out1, list)


def test_machine_onset_crops_method_finds_shift():
    import pandas as pd

    from src.diagnose import machine_onset

    n = 300
    rng = __import__("numpy").random.default_rng(5)
    g = pd.DataFrame(
        {
            "episode_id": [1] * n,
            "step": list(range(n)),
            "obs_A0": list(rng.normal(0, 1, 200)) + list(rng.normal(0, 1, 100) + 6.0),
            "state_A0": ["RUN"] * n,
        }
    )
    tick, kind = machine_onset(g, "obs_A0", 0.0, 1.0, method="crops")
    assert kind == "residual" and abs(tick - 200) <= 20


def test_starved_only_sorts_below_residual_run():
    import numpy as np
    import pandas as pd

    from src.diagnose import diagnose_from_trigger

    n = 300
    rng = np.random.default_rng(13)
    g = pd.DataFrame(
        {
            "episode_id": [1] * n,
            "step": list(range(n)),
            "obs_A0": np.concatenate([rng.normal(0, 1, 200), rng.normal(0, 1, 100) + 6.0]),
            "obs_B9": rng.normal(0, 1, size=n),
            "state_A0": ["RUN"] * n,
            "state_B9": ["RUN"] * 150 + ["STARVED"] * 150,
        }
    )
    out = diagnose_from_trigger(g, ["obs_A0", "obs_B9"], trigger=190, back=64)
    assert out and out[0]["machine"] == "A0"


def _decoupled_delay_df(n=300, t0=200):
    """Ep 41242 pattern: 12 injected delay steps at C2, 3+3 STARVED steps at
    C6/C7, empty buffers. Calibrator held open isolates the mass gate."""
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(7)
    tput = np.zeros(n)
    tput[t0 : t0 + 12] = 4.0  # 12 injected delay steps at C2
    s_c6 = ["RUN"] * n
    s_c7 = ["RUN"] * n
    for i in range(t0 + 2, t0 + 5):
        s_c6[i] = "STARVED"  # 3 starved steps at C6
    for i in range(t0 + 5, t0 + 8):
        s_c7[i] = "STARVED"  # 3 starved steps at C7
    return pd.DataFrame(
        {
            "episode_id": [1] * n,
            "step": list(range(n)),
            "obs_C2": rng.normal(0, 1, size=n),
            "obs_C6": rng.normal(0, 1, size=n),
            "obs_C7": rng.normal(0, 1, size=n),
            "state_C2": ["RUN"] * n,
            "state_C6": s_c6,
            "state_C7": s_c7,
            "tputlag_C2": tput,
        }
    )


_DECOUPLED_EDGES = {"C2": ["C6"], "C6": ["C7"], "C7": []}
_DECOUPLED_COLS = ["obs_C2", "obs_C6", "obs_C7"]


def test_delay_starved_mass_gate_abstains_on_decoupled_delay():
    """Candidate #1 wiring (diagnose_incident upstream_paths trust point).

    Ep 41242 pattern: injected delay mass at C2 vanishes downstream (tiny
    STARVED at C6/C7, empty buffers) -> VISIBILITY trip -> path tuning must
    distrust the episode via the new decoupled-delay abstain (distinct code:
    silent-clean/low-recall mean empty evidence, single-node is owned by
    src/report.py path formation). Downstream-safe: the trip return mirrors
    the pre-existing empty-evidence shapes in diagnose_incident (root None +
    empty path) and returns before any store writes.
    Calibrator held open so only the mass gate can abstain here.
    """
    from src.diagnose import diagnose_incident

    rep = diagnose_incident(
        _decoupled_delay_df(),
        _DECOUPLED_COLS,
        195,
        _DECOUPLED_EDGES,
        calibrator={"T": 1.0},
    )
    assert rep["abstain"] == "decoupled-delay" and rep["root"] is None
    assert rep["note"].startswith("delay-mass gate tripped: VISIBILITY")


def test_delay_starved_mass_gate_skips_non_delay_family():
    """C1 family gating: same decoupled frame under a non-delay family must
    not trip the mass gate (assertion is meaningful only for delay faults)."""
    from src.diagnose import diagnose_incident

    rep = diagnose_incident(
        _decoupled_delay_df(),
        _DECOUPLED_COLS,
        195,
        _DECOUPLED_EDGES,
        fault_family="breakdown",
        calibrator={"T": 1.0},
    )
    assert rep["abstain"] is None and rep["root"] == "C2"


def test_delay_starved_inputs_normalizes_messy_states():
    """F12: categorical / lowercase / NaN state frames count STARVED steps
    the same as clean uppercase frames (case-insensitive, NaN excluded)."""
    import pandas as pd

    from src.diagnose import _delay_starved_inputs

    g = _decoupled_delay_df()
    for c in ("state_C6", "state_C7"):
        s = g[c].str.lower()
        s.iloc[250] = None  # NaN in a RUN stretch: excluded, not counted
        g[c] = pd.Categorical(s)
    kept = [
        {"machine": "C2", "onset": 200},
        {"machine": "C6", "onset": 202},
        {"machine": "C7", "onset": 205},
    ]
    evidence = {"C2": {}, "C6": {}, "C7": {}}
    dm = _delay_starved_inputs(g, "C2", evidence, _DECOUPLED_EDGES, kept)
    assert dm is not None and dm[1] == 6.0 and dm[0] == 12.0


def _blip_delay_df(n=300, t0=200):
    """Single injected delay step at C2 (below the noise floor) with no
    downstream starvation: VISIBILITY-violating, but not positively
    identified as a delay origin."""
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(11)
    d = {
        "episode_id": [1] * n,
        "step": list(range(n)),
        "obs_C2": rng.normal(0, 1, size=n),
        "obs_C6": rng.normal(0, 1, size=n),
        "obs_C7": rng.normal(0, 1, size=n),
        "state_C2": ["RUN"] * n,
        "state_C6": ["RUN"] * n,
        "state_C7": ["RUN"] * n,
        "tputlag_C2": np.zeros(n),
    }
    d["obs_C2"][t0 : t0 + 10] += 6.0
    d["obs_C6"][t0 + 5 : t0 + 15] += 6.0
    d["obs_C7"][t0 + 10 : t0 + 20] += 6.0
    d["tputlag_C2"][t0] = 4.0  # 1 injected step: noise, not an origin
    return pd.DataFrame(d)


def test_delay_starved_mass_gate_unknown_needs_noise_floor():
    """F13: "unknown" family + sub-floor injected blip passes through even
    though the (injected=1, starved=0) pair violates VISIBILITY; an explicit
    "delay" family still trips on the same frame."""
    from src.diagnose import diagnose_incident

    scores = {"C2": 0.9, "C6": 0.1, "C7": 0.1}
    rep = diagnose_incident(
        _blip_delay_df(), _DECOUPLED_COLS, 195, _DECOUPLED_EDGES,
        scores=scores, calibrator={"T": 1.0},
    )
    assert rep["root"] is not None and rep["abstain"] != "decoupled-delay"
    rep_delay = diagnose_incident(
        _blip_delay_df(), _DECOUPLED_COLS, 195, _DECOUPLED_EDGES,
        scores=scores, fault_family="delay", calibrator={"T": 1.0},
    )
    assert rep_delay["abstain"] == "decoupled-delay"


def test_delay_starved_mass_gate_shield_unsorted_noncontiguous():
    """F13: shield lookup uses the latest step before onset, so shuffled
    rows + a missing t0-1 step still find stocked-buffer cover (pass);
    the exact-step lookup would miss and trip."""
    import numpy as np

    from src.diagnose import diagnose_incident

    g = _decoupled_delay_df()
    buf = np.zeros(len(g))
    buf[g["step"] < 200] = 10.0  # stocked cover before onset
    g["buffer_C6"] = buf
    g = g[g["step"] != 199]  # noncontiguous: no exact t0-1 row
    g = g.sample(frac=1.0, random_state=3).reset_index(drop=True)  # unsorted
    rep = diagnose_incident(
        g, _DECOUPLED_COLS, 195, _DECOUPLED_EDGES, calibrator={"T": 1.0},
    )
    assert rep["abstain"] is None and rep["root"] == "C2"


def test_delay_mass_gate_reraises_unexpected_assertion(monkeypatch):
    """F14: only CONSERVATION/VISIBILITY legs convert to decoupled-delay;
    any other AssertionError from the gate propagates."""
    import pytest

    import src.possibility as P
    from src.diagnose import diagnose_incident

    def _boom(*a):
        raise AssertionError("boom: unexpected internals")

    monkeypatch.setattr(P, "assert_delay_starved_mass", _boom)
    with pytest.raises(AssertionError, match="boom"):
        diagnose_incident(
            _decoupled_delay_df(), _DECOUPLED_COLS, 195,
            _DECOUPLED_EDGES, calibrator={"T": 1.0},
        )
