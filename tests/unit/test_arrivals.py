import numpy as np
import pytest

from pks.workload.arrivals import MMPP, Periodic, Poisson


def rng(seed=0):
    return np.random.default_rng(seed)


def check_basic(times, regimes, horizon):
    assert len(times) == len(regimes)
    assert np.all(np.diff(times) > 0)
    assert times.min() >= 0 and times.max() < horizon


def test_poisson_count_and_interarrivals():
    p = Poisson(rate_per_s=2.0)
    horizon = 20_000
    t, r = p.sample(rng(), horizon)
    check_basic(t, r, horizon)
    expected = 2.0 * horizon
    assert abs(len(t) - expected) < 4 * np.sqrt(expected)
    gaps = np.diff(t)
    assert gaps.mean() == pytest.approx(0.5, rel=0.02)
    assert gaps.std() == pytest.approx(0.5, rel=0.03)  # exponential: std == mean
    assert set(r) == {"steady"}


def test_mmpp_regimes_and_rates():
    m = MMPP(calm_rate_per_s=0.5, burst_rate_per_s=5.0, calm_mean_dwell_s=100, burst_mean_dwell_s=25)
    horizon = 400_000
    t, r = m.sample(rng(1), horizon)
    check_basic(t, r, horizon)
    assert len(t) / horizon == pytest.approx(m.mean_rate(), rel=0.05)
    # time share in burst = 25/125 = 0.2; arrivals in burst = 5*0.2 / (0.5*0.8 + 5*0.2)
    burst_share_expected = (5.0 * 0.2) / (0.5 * 0.8 + 5.0 * 0.2)
    assert np.mean(r == "burst") == pytest.approx(burst_share_expected, abs=0.03)


def test_mmpp_is_burstier_than_poisson():
    """Index of dispersion of counts in 30 s windows: 1 for Poisson, > 1 for a modulated process."""
    m = MMPP(calm_rate_per_s=0.2, burst_rate_per_s=2.0, calm_mean_dwell_s=150, burst_mean_dwell_s=40)
    horizon = 200_000
    t_m, _ = m.sample(rng(2), horizon)
    t_p, _ = Poisson(rate_per_s=m.mean_rate()).sample(rng(2), horizon)
    bins = np.arange(0, horizon + 30, 30)
    disp = lambda t: np.var(np.histogram(t, bins)[0]) / np.mean(np.histogram(t, bins)[0])  # noqa: E731
    assert disp(t_p) == pytest.approx(1.0, abs=0.1)
    assert disp(t_m) > 3


def test_periodic_rate_follows_sine():
    p = Periodic(base_rate_per_s=1.0, amplitude=0.8, period_s=100)
    horizon = 100_000
    t, r = p.sample(rng(3), horizon)
    check_basic(t, r, horizon)
    assert len(t) / horizon == pytest.approx(1.0, rel=0.03)
    phase = np.mod(t, 100)
    # rising half (sin > 0) vs falling half: expected ratio (1 + 2*0.8/pi) / (1 - 2*0.8/pi)
    hi, lo = np.sum(phase < 50), np.sum(phase >= 50)
    expected = (1 + 1.6 / np.pi) / (1 - 1.6 / np.pi)
    assert hi / lo == pytest.approx(expected, rel=0.05)
    assert set(r) == {"high", "low"}


def test_same_seed_same_arrivals():
    m = MMPP(calm_rate_per_s=0.3, burst_rate_per_s=2, calm_mean_dwell_s=60, burst_mean_dwell_s=20)
    a, ra = m.sample(rng(9), 1000)
    b, rb = m.sample(rng(9), 1000)
    assert np.array_equal(a, b) and np.array_equal(ra, rb)
