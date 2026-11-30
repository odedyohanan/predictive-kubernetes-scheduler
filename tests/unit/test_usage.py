import pytest
import yaml
from pydantic import ValidationError

from pks.annotations import USAGE_FIELDS, usage_key
from pks.versions import REPO_ROOT
from pks.workload.usage import UsageProfile, _num

USAGE_YAML = REPO_ROOT / "infrastructure/kwok/metrics/usage-from-profile.yaml"


def test_constant():
    p = UsageProfile(base=250)
    assert p.value_at(0) == p.value_at(1e6) == 250


def test_ramp_rises_then_holds():
    p = UsageProfile(kind="ramp", base=100, peak=500, period_s=100)
    assert p.value_at(0) == 100
    assert p.value_at(50) == pytest.approx(300)
    assert p.value_at(100) == p.value_at(1000) == 500


def test_ramp_can_decrease():
    p = UsageProfile(kind="ramp", base=500, peak=100, period_s=10)
    assert p.value_at(5) == pytest.approx(300)


def test_square_cycle():
    p = UsageProfile(kind="square", base=100, peak=900, period_s=10, on_s=3)
    assert [p.value_at(t) for t in (0, 2.9, 3.0, 9.9, 10.0, 12.5, 13.1)] == [900, 900, 100, 100, 900, 900, 100]


def test_square_on_must_not_exceed_period():
    with pytest.raises(ValidationError):
        UsageProfile(kind="square", base=1, peak=2, period_s=5, on_s=6)


def test_negative_rejected():
    with pytest.raises(ValidationError):
        UsageProfile(base=-1)


def test_annotations_complete_and_parseable():
    ann = UsageProfile(kind="square", base=0.5, peak=1500, period_s=30, on_s=10).annotations("cpu")
    assert set(ann) == {usage_key("cpu", f) for f in USAGE_FIELDS}
    assert ann[usage_key("cpu", "base")] == "0.5"
    assert ann[usage_key("cpu", "peak")] == "1500"
    for f in ("base", "peak", "period-s", "on-s"):
        float(ann[usage_key("cpu", f)])


@pytest.mark.parametrize(("x", "s"), [(0, "0"), (1.0, "1"), (2.5, "2.5"), (1e-7, "0"), (123456.0, "123456")])
def test_num_never_uses_exponent(x, s):
    assert _num(x) == s


def test_cel_expression_uses_every_annotation_and_profile():
    """Light sync check between the Python model and the KWOK CEL (numeric agreement is an integration test)."""
    doc = yaml.safe_load(USAGE_YAML.read_text())
    usage = doc["spec"]["usages"][0]["usage"]
    for resource, cel_key in (("cpu", "cpu"), ("mem", "memory")):
        expr = usage[cel_key]["expression"]
        for f in USAGE_FIELDS:
            assert f'"{usage_key(resource, f)}"' in expr, (resource, f)
        for kind in ("ramp", "square"):
            assert f'"{kind}"' in expr
