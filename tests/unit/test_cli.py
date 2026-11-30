import pytest

from pks import cli


def test_parser_requires_command():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args([])


def test_tool_version_missing_tool():
    assert cli.tool_version(["definitely-not-a-real-tool-xyz"], r"(\d+)") is None


def test_doctor_reports_missing_tools(monkeypatch, capsys):
    monkeypatch.setattr(cli, "tool_version", lambda cmd, pattern: None)
    assert cli.main(["doctor"]) == 1
    assert "problems found" in capsys.readouterr().out


def test_doctor_ok_when_versions_match(monkeypatch, capsys):
    from pks.versions import load_versions

    pinned = load_versions().kwok
    monkeypatch.setattr(cli, "tool_version", lambda cmd, pattern: pinned if cmd[0] == "kwokctl" else "1.0.0")
    assert cli.main(["doctor"]) == 0
    assert capsys.readouterr().out.strip().endswith("ok")
