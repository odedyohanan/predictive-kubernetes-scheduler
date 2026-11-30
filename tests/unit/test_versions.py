import pytest

from pks.versions import Versions, load_versions, parse_env


def test_parse_env_ignores_comments_and_blanks():
    text = '# comment\n\nA=1\nB = two \nC="quoted"\nEMPTY=\n'
    assert parse_env(text) == {"A": "1", "B": "two", "C": "quoted", "EMPTY": ""}


def test_parse_env_rejects_malformed_line():
    with pytest.raises(ValueError, match="line 1"):
        parse_env("NOT_A_PAIR")


def test_repo_versions_file_is_valid_and_pinned():
    v = load_versions()
    assert v.kube.startswith("v1.")
    assert v.kwok.startswith("v0.")
    assert v.cluster_name
    # Phase C (Trimaran via scheduler-plugins v0.35.x) needs the control plane on 1.35.
    assert v.kube_minor == "1.35"


def test_missing_key_is_reported(tmp_path):
    f = tmp_path / "versions.env"
    f.write_text("KUBE_VERSION=v1.35.7\n")
    with pytest.raises(ValueError, match="KWOK_VERSION"):
        load_versions(f)


def test_kube_minor():
    assert Versions("v1.35.7", "v0.8.0", "x", "docker").kube_minor == "1.35"
