import numpy as np
import pytest
from pydantic import TypeAdapter, ValidationError

from pks.workload.distributions import (
    Choice,
    Constant,
    Distribution,
    Exponential,
    LogNormal,
    Uniform,
    correlated_uniforms,
)

N = 50_000


def rng(seed=0):
    return np.random.default_rng(seed)


def spearman(a, b):
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def test_constant():
    assert set(Constant(value=3).sample(rng(), 10)) == {3.0}


def test_uniform_bounds_and_mean():
    x = Uniform(low=2, high=6).sample(rng(), N)
    assert x.min() >= 2 and x.max() <= 6
    assert x.mean() == pytest.approx(4, abs=0.05)


def test_lognormal_median_and_spread():
    x = LogNormal(median=500, sigma=0.5).sample(rng(), N)
    assert np.median(x) == pytest.approx(500, rel=0.02)
    assert np.std(np.log(x)) == pytest.approx(0.5, rel=0.03)


def test_exponential_mean():
    assert Exponential(mean=60).sample(rng(), N).mean() == pytest.approx(60, rel=0.02)


def test_choice_frequencies():
    x = Choice(values=[30, 60, 120], weights=[1, 2, 1]).sample(rng(), N)
    freqs = {v: np.mean(x == v) for v in (30, 60, 120)}
    assert freqs[60] == pytest.approx(0.5, abs=0.01)
    assert freqs[30] == pytest.approx(0.25, abs=0.01)


def test_round_then_clip():
    d = LogNormal(median=500, sigma=1.0, round_to=50, clip_min=100, clip_max=2000)
    x = d.sample(rng(), N)
    assert x.min() == 100 and x.max() == 2000
    assert np.all(np.mod(x, 50) == 0)


def test_ppf_is_monotone():
    u = np.linspace(0.001, 0.999, 200)
    for d in (Uniform(low=0, high=1), LogNormal(median=1, sigma=1), Exponential(mean=1), Choice(values=[1, 2, 3])):
        assert np.all(np.diff(d.ppf(u)) >= 0), d.kind


def test_same_seed_same_samples():
    d = LogNormal(median=1, sigma=1)
    assert np.array_equal(d.sample(rng(7), 100), d.sample(rng(7), 100))


def test_discriminated_union_from_yaml_dict():
    d = TypeAdapter(Distribution).validate_python({"kind": "exponential", "mean": 5})
    assert isinstance(d, Exponential)
    with pytest.raises(ValidationError):
        TypeAdapter(Distribution).validate_python({"kind": "exponential", "mean": 5, "typo": 1})


def test_invalid_parameters():
    with pytest.raises(ValidationError):
        Uniform(low=3, high=1)
    with pytest.raises(ValidationError):
        Choice(values=[1, 2], weights=[1])
    with pytest.raises(ValidationError):
        LogNormal(median=0, sigma=1)
    with pytest.raises(ValidationError):
        Constant(value=1, clip_min=5, clip_max=1)


@pytest.mark.parametrize("rho", [-0.7, 0.0, 0.5, 0.9])
def test_copula_correlation(rho):
    u1, u2 = correlated_uniforms(rng(), N, rho)
    assert u1.min() > 0 and u2.max() < 1
    # Spearman rho of a Gaussian copula: (6/pi) * asin(rho/2)
    expected = 6 / np.pi * np.arcsin(rho / 2)
    assert spearman(u1, u2) == pytest.approx(expected, abs=0.02)
    # marginals stay uniform
    assert u2.mean() == pytest.approx(0.5, abs=0.01)
