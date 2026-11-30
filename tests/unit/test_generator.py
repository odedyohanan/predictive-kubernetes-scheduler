import numpy as np
import pandas as pd
import pytest

from pks.annotations import DURATION
from pks.testbed.topology import load_topology
from pks.versions import REPO_ROOT
from pks.workload.generator import generate_trace
from pks.workload.spec import ScenarioSpec, load_scenario
from pks.workload.trace import TRACE_COLUMNS, Trace

SCENARIOS = ["stable", "bursty", "periodic"]


def tiny_spec(**overrides) -> ScenarioSpec:
    data = {
        "name": "tiny",
        "horizon_s": 300,
        "arrivals": {"kind": "poisson", "rate_per_s": 0.5},
        "classes": [
            {
                "name": "a",
                "weight": 1,
                "cpu_request_m": {"kind": "lognormal", "median": 500, "sigma": 0.5, "round_to": 50, "clip_min": 50},
                "mem_request_mi": {"kind": "constant", "value": 512},
                "cpu_limit_factor": 2.0,
                "duration_s": {"kind": "exponential", "mean": 30, "clip_min": 5},
                "cpu_usage": {
                    "ratio": {"kind": "lognormal", "median": 0.7, "sigma": 0.4},
                    "profiles": {"constant": 1, "ramp": 1, "square": 1},
                },
                "mem_usage": {"ratio": {"kind": "uniform", "low": 0.5, "high": 1.0}},
                "usage_correlation": 0.6,
            },
            {
                "name": "b",
                "weight": 1,
                "cpu_request_m": {"kind": "constant", "value": 1000},
                "mem_request_mi": {"kind": "constant", "value": 2048},
                "duration_s": {"kind": "constant", "value": 60},
                "cpu_usage": {"ratio": {"kind": "constant", "value": 1.2}},
                "mem_usage": {"ratio": {"kind": "constant", "value": 0.5}},
            },
        ],
    }
    data.update(overrides)
    return ScenarioSpec.model_validate(data)


def test_same_seed_same_trace_and_hash():
    a, b = generate_trace(tiny_spec(), 42), generate_trace(tiny_spec(), 42)
    pd.testing.assert_frame_equal(a.df, b.df)
    assert a.hash == b.hash


def test_different_seed_different_trace():
    assert generate_trace(tiny_spec(), 1).hash != generate_trace(tiny_spec(), 2).hash


def test_golden_hash():
    """Guards against accidental changes to the generator (stream order, rounding, column layout).

    If this fails after an intentional change, bump GENERATOR_VERSION and update the expected hash.
    Saved traces are the source of truth for replay either way.
    """
    assert generate_trace(tiny_spec(), 42).hash == GOLDEN_TINY_SEED42


GOLDEN_TINY_SEED42 = "sha256:aca1bd25067bd1c2051fdbfa1224aa9c9a9d57da04a3db475c2dd1cdb01443fa"


def test_changing_usage_model_keeps_arrivals_and_requests():
    """Independent random streams: editing one concern must not reshuffle the others."""
    base = tiny_spec()
    classes = [c.model_dump() for c in base.classes]
    classes[0]["cpu_usage"]["profiles"] = {"constant": 1}
    classes[0]["usage_correlation"] = 0.0
    other = tiny_spec(classes=classes)
    a, b = generate_trace(base, 5).df, generate_trace(other, 5).df
    for col in ("arrival_s", "workload_class", "cpu_request_m", "mem_request_mi", "duration_s"):
        assert a[col].equals(b[col]), col
    assert not a["cpu_profile"].equals(b["cpu_profile"])


def test_schema_and_value_ranges():
    df = generate_trace(tiny_spec(), 3).df
    assert tuple(df.columns) == TRACE_COLUMNS
    assert df["workload_id"].is_unique
    assert df["arrival_s"].is_monotonic_increasing
    assert (df["cpu_request_m"] > 0).all() and (df["mem_request_mi"] > 0).all()
    assert (df["duration_s"] >= 1).all()
    a = df[df["workload_class"] == "a"]
    b = df[df["workload_class"] == "b"]
    assert (a["cpu_limit_m"] >= a["cpu_request_m"]).all()
    assert (b["cpu_limit_m"] == 0).all()  # no limit factor -> 0 = no limit
    assert set(df["cpu_profile"]) <= {"constant", "ramp", "square"}
    assert (df["cpu_period_s"] >= 1).all()
    assert (df["cpu_on_s"] <= df["cpu_period_s"]).all()


def test_requests_and_usage_are_not_the_same_thing():
    df = generate_trace(tiny_spec(), 3).df
    b = df[df["workload_class"] == "b"]
    assert (b["cpu_base"] == 1200).all()  # ratio 1.2: under-requested
    assert (b["mem_base"] == 1024).all()  # ratio 0.5: over-requested
    a = df[(df["workload_class"] == "a") & (df["cpu_profile"] == "constant")]
    ratios = a["cpu_base"] / a["cpu_request_m"]
    assert ratios.std() > 0.1


def test_usage_correlation_is_applied():
    spec = tiny_spec(horizon_s=20_000)
    df = generate_trace(spec, 11).df
    a = df[df["workload_class"] == "a"]
    cpu_level = np.where(a["cpu_profile"] == "ramp", a["cpu_peak"], a["cpu_base"]) / a["cpu_request_m"]
    mem_level = a["mem_base"] / a["mem_request_mi"]
    rank = lambda x: pd.Series(x).rank().to_numpy()  # noqa: E731
    assert np.corrcoef(rank(cpu_level), rank(mem_level))[0, 1] > 0.4


def test_every_row_makes_valid_profiles_and_annotations():
    trace = generate_trace(tiny_spec(), 4)
    for _, row in trace.df.iterrows():
        cpu, mem = trace.usage_profiles(row)
        ann = trace.annotations(row)
        assert ann[DURATION].endswith("s") and float(ann[DURATION][:-1]) == pytest.approx(row["duration_s"])
        assert cpu.kind == row["cpu_profile"] and mem.kind == row["mem_profile"]
        assert len(ann) == 11


def test_save_load_roundtrip(tmp_path):
    trace = generate_trace(tiny_spec(), 8)
    trace.save(tmp_path / "t")
    loaded = Trace.load(tmp_path / "t")
    assert loaded.hash == trace.hash
    assert loaded.seed == 8 and loaded.spec == trace.spec
    pd.testing.assert_frame_equal(loaded.df, trace.df)


def test_load_detects_tampering(tmp_path):
    trace = generate_trace(tiny_spec(), 8)
    trace.save(tmp_path / "t")
    df = pd.read_parquet(tmp_path / "t" / "trace.parquet")
    df.loc[0, "cpu_request_m"] += 1
    df.to_parquet(tmp_path / "t" / "trace.parquet", index=False)
    with pytest.raises(ValueError, match="hash mismatch"):
        Trace.load(tmp_path / "t")


def test_empty_trace_is_handled():
    t = generate_trace(tiny_spec(horizon_s=0.001), 1)
    assert len(t) == 0 and tuple(t.df.columns) == TRACE_COLUMNS
    assert t.summary() == {"rows": 0}


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenario_files_are_calibrated_for_small_topology(name):
    """Little's-law requested CPU should load the small topology substantially but not absurdly."""
    spec = load_scenario(REPO_ROOT / "scenarios" / f"{name}.yaml")
    capacity = sum(int(g.cpu) * g.count for g in load_topology(REPO_ROOT / "scenarios/topologies/small.yaml").groups)
    s = generate_trace(spec, 42).summary()
    utilisation = s["littles_law_cpu_requested_cores"] / capacity
    assert 0.5 <= utilisation <= 1.0, (name, utilisation)
    assert s["rows"] > 300


def test_scenarios_share_the_workload_mix():
    specs = [load_scenario(REPO_ROOT / "scenarios" / f"{n}.yaml") for n in SCENARIOS]
    assert all(s.classes == specs[0].classes for s in specs[1:])
