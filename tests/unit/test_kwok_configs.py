"""Static checks of the KWOK configuration files in infrastructure/kwok/."""

import pytest
import yaml

from pks.annotations import DURATION
from pks.versions import REPO_ROOT

KWOK = REPO_ROOT / "infrastructure" / "kwok"
ALL_YAML = sorted(KWOK.rglob("*.yaml"))


def load(path):
    return yaml.safe_load(path.read_text())


@pytest.mark.parametrize("path", ALL_YAML, ids=lambda p: str(p.relative_to(KWOK)))
def test_yaml_parses_with_kind(path):
    assert load(path).get("kind")


def test_expected_stages_present():
    names = {load(p)["metadata"]["name"] for p in (KWOK / "stages").glob("*.yaml")}
    assert names == {
        "node-initialize",
        "node-heartbeat-with-lease",
        "node-not-ready",
        "pod-ready",
        "pod-complete-trace",
        "pod-delete",
    }


def test_pod_complete_trace_is_exact_and_annotation_driven():
    spec = load(KWOK / "stages" / "pod-complete-trace.yaml")["spec"]
    delay = spec["delay"]
    # No jitter: kwok's jitter uses unseeded randomness and is an upper bound, not an addition.
    assert set(delay) == {"durationFrom"}
    assert DURATION in delay["durationFrom"]["expressionFrom"]
    keys = [e["key"] for e in spec["selector"]["matchExpressions"]]
    assert any(DURATION in k for k in keys)


@pytest.mark.parametrize("path", sorted((KWOK / "stages").glob("*.yaml")), ids=lambda p: p.name)
def test_copied_files_carry_attribution(path):
    head = path.read_text().splitlines()[:8]
    assert any("Apache License 2.0" in line for line in head)


def test_scheduler_config_sets_client_limits():
    cfg = load(KWOK / "scheduler-config.yaml")
    assert cfg["apiVersion"] == "kubescheduler.config.k8s.io/v1"
    assert cfg["clientConnection"]["qps"] >= 1000
    assert [p["schedulerName"] for p in cfg["profiles"]] == ["default-scheduler"]
