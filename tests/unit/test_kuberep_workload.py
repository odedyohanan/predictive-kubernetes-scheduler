import json

import pytest

from pks.workload.generator import generate_trace
from pks.workload.kuberep_workload import to_workload, write_workload
from tests.unit.test_generator import tiny_spec


def test_every_row_becomes_a_bare_pod(tmp_path):
    trace = generate_trace(tiny_spec(), 42)
    doc = json.loads(write_workload(trace, tmp_path / "w.json").read_text())
    assert len(doc["jobs"]) == len(trace)
    assert doc["provenance"]["trace_hash"] == trace.hash and doc["seed"] == 42
    for j, (_, row) in zip(doc["jobs"], trace.df.iterrows(), strict=True):
        assert j["object"] == "pod" and j["id"] == row["workload_id"]
        assert j["cpu"] == f"{row['cpu_request_m']}m" and j["memory"] == f"{row['mem_request_mi']}Mi"
        assert ("cpu_limit" in j) == (row["cpu_limit_m"] > 0)
        cpu, mem = trace.usage_profiles(row)
        assert j["usage"]["cpu"]["profile"] == cpu.kind and j["usage"]["memory"]["base"] == mem.base


def test_kuberep_accepts_the_file_and_computes_the_same_usage():
    model = pytest.importorskip("kuberep.workloads.model")
    trace = generate_trace(tiny_spec(), 7)
    wl = model.BatchWorkload.model_validate(to_workload(trace))
    for j, (_, row) in zip(wl.jobs, trace.df.iterrows(), strict=True):
        cpu, mem = trace.usage_profiles(row)
        for t in (0.0, 3.5, 17.0, 100.0):
            assert j.usage.cpu.value_at(t) == pytest.approx(cpu.value_at(t))
            assert j.usage.memory.value_at(t) == pytest.approx(mem.value_at(t))
