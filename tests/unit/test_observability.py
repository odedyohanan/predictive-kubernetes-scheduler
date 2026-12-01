import re

import pytest
import yaml

from pks.observability import CLUSTER_FACING, Observability, container_kubeconfig, summarize_targets
from pks.testbed.base import TestbedError
from pks.testbed.kwok import KwokTestbed
from pks.versions import REPO_ROOT, Versions, load_versions, parse_env

INFRA = REPO_ROOT / "infrastructure"
V = Versions(kube="v1.35.7", kwok="v0.8.0", cluster_name="pks", kwok_runtime="docker")


class FakeRunner:
    def __init__(self, running=(), fail_connect_with=None):
        self.calls = []
        self.running = running
        self.fail_connect_with = fail_connect_with

    def __call__(self, argv, env=None, stdin=None):
        argv = list(argv)
        self.calls.append(argv)
        if argv[:2] == ["docker", "ps"]:
            return "\n".join(self.running)
        if argv[:3] == ["docker", "network", "connect"] and self.fail_connect_with:
            raise TestbedError(self.fail_connect_with)
        return ""


# ---- static config checks ------------------------------------------------------------------------
def prom_config():
    return yaml.safe_load((INFRA / "prometheus" / "prometheus.yaml").read_text())


def test_prometheus_targets_match_cluster_name():
    """prometheus.yaml has no templating, so container names must follow CLUSTER_NAME."""
    cluster = load_versions().cluster_name
    text = (INFRA / "prometheus" / "prometheus.yaml").read_text()
    names = set(
        re.findall(
            r"kwok-([a-z0-9-]+?)-(?:kube-apiserver|kube-scheduler|kube-controller-manager|kwok-controller)", text
        )
    )
    assert names == {cluster}


def test_prometheus_jobs_and_credentials():
    cfg = prom_config()
    jobs = {j["job_name"]: j for j in cfg["scrape_configs"]}
    assert set(jobs) >= {
        "kube-apiserver",
        "kube-scheduler",
        "kube-controller-manager",
        "kwok-controller",
        "kwok-node-metrics",
        "kube-state-metrics",
    }
    for name in ("kube-apiserver", "kube-scheduler", "kube-controller-manager"):
        tls = jobs[name]["tls_config"]
        assert jobs[name]["scheme"] == "https"
        assert tls["cert_file"].startswith("/pks/cluster/") and tls["key_file"].startswith("/pks/cluster/")
        # without ca_file Prometheus cannot reload TLS after the client cert changes (cluster recreate)
        assert tls["ca_file"] == "/pks/cluster/ca.crt"
    assert "insecure_skip_verify" not in jobs["kube-apiserver"]["tls_config"]  # apiserver cert is verified
    assert "http_sd_configs" in jobs["kwok-node-metrics"]
    assert cfg["global"]["scrape_interval"] == "5s"


def test_compose_images_come_from_versions_env_and_ports_are_local():
    env = parse_env((INFRA / "versions.env").read_text())
    compose = yaml.safe_load((INFRA / "compose.yaml").read_text())
    services = compose["services"]
    for svc in services.values():
        var = re.fullmatch(r"\$\{(\w+)\}", svc["image"]).group(1)
        assert env.get(var), f"{var} missing in versions.env"
        for port in svc.get("ports", []):
            assert port.startswith("127.0.0.1:"), port
    assert services["kube-state-metrics"]["profiles"] == ["kube-state-metrics"]
    assert "../.pks/cluster:/pks/cluster:ro" in services["prometheus"]["volumes"]
    assert "./prometheus:/etc/prometheus:ro" in services["prometheus"]["volumes"]


# ---- Observability logic with a fake runner -----------------------------------------------------
def test_up_uses_env_file_wait_and_optional_profile(tmp_path):
    r = FakeRunner()
    obs = Observability(runner=r, credentials_dir=tmp_path / "cred")
    obs.up()
    obs.up(with_ksm=True)
    plain, ksm = r.calls
    assert plain[:3] == ["docker", "compose", "-f"] and "--env-file" in plain
    assert plain[-3:] == ["up", "-d", "--wait"] and "--profile" not in plain
    assert ksm[ksm.index("--profile") + 1] == "kube-state-metrics"
    assert (tmp_path / "cred").is_dir()  # bind-mount source created before compose up


def test_link_is_noop_without_running_stack(tmp_path):
    r = FakeRunner(running=())
    assert Observability(runner=r, credentials_dir=tmp_path).link(KwokTestbed(V, runner=r)) == []


@pytest.fixture
def fake_pki(tmp_path, monkeypatch):
    pki = tmp_path / "pki"
    pki.mkdir()
    for n in ("admin.crt", "admin.key", "ca.crt"):
        (pki / n).write_text(f"fake {n}")
    monkeypatch.setattr(KwokTestbed, "pki_dir", lambda self: pki)
    return pki


def test_link_copies_credentials_connects_and_restarts_ksm(tmp_path, fake_pki):
    r = FakeRunner(running=("pks-prometheus", "pks-grafana", "pks-kube-state-metrics"))
    cred = tmp_path / "cred"
    connected = Observability(runner=r, credentials_dir=cred).link(KwokTestbed(V, runner=r))
    assert connected == list(CLUSTER_FACING)
    assert ["docker", "network", "connect", "kwok-pks", "pks-prometheus"] in r.calls
    assert not any(c[:3] == ["docker", "network", "connect"] and c[-1] == "pks-grafana" for c in r.calls)
    assert ["docker", "restart", "pks-kube-state-metrics"] in r.calls
    assert (cred / "admin.key").read_text() == "fake admin.key"
    kubeconfig = yaml.safe_load((cred / "kubeconfig.yaml").read_text())
    assert kubeconfig["clusters"][0]["cluster"]["server"] == "https://kwok-pks-kube-apiserver:6443"


def test_link_tolerates_already_connected(tmp_path, fake_pki):
    r = FakeRunner(running=("pks-prometheus",), fail_connect_with="endpoint with name pks-prometheus already exists")
    assert Observability(runner=r, credentials_dir=tmp_path).link(KwokTestbed(V, runner=r)) == ["pks-prometheus"]


def test_link_propagates_other_errors(tmp_path, fake_pki):
    r = FakeRunner(running=("pks-prometheus",), fail_connect_with="network kwok-pks not found")
    with pytest.raises(TestbedError, match="not found"):
        Observability(runner=r, credentials_dir=tmp_path).link(KwokTestbed(V, runner=r))


def test_container_kubeconfig_uses_container_paths():
    kc = container_kubeconfig(KwokTestbed(V, runner=FakeRunner()))
    user = kc["users"][0]["user"]
    assert all(v.startswith("/pks/cluster/") for v in user.values())
    assert kc["clusters"][0]["cluster"]["certificate-authority"] == "/pks/cluster/ca.crt"


def test_summarize_targets():
    targets = [
        {"job": "kube-scheduler", "health": "up"},
        {"job": "kube-state-metrics", "health": "down"},
        {"job": "kwok-node-metrics", "health": "up"},
        {"job": "kwok-node-metrics", "health": "down"},
    ]
    assert summarize_targets(targets) == {
        "kube-scheduler": "up",
        "kube-state-metrics": "down",
        "kwok-node-metrics": "1/2 up",
    }
