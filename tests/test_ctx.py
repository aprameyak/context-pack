from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from context_pack.cli import main
from context_pack.commands import cmd_decision, cmd_init, cmd_inspect, cmd_status, cmd_sync
from context_pack.discover import parse_agents_pack_path
from context_pack.doctor import run_doctor
from context_pack.manifest import load_manifest
from context_pack.secrets import scan_text


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / ".git").mkdir()
    return tmp_path


def test_parse_agents_pack_path() -> None:
    text = "# AGENTS\n\n## Context Pack\nUses pack at `.context/`.\n\n## Other\nx\n"
    assert parse_agents_pack_path(text) == ".context"


def test_init_status_doctor_happy(repo: Path) -> None:
    msg = cmd_init(cwd=repo)
    assert "Initialized" in msg
    assert (repo / ".context" / "manifest.toml").is_file()
    assert (repo / ".context" / "POLICY.md").is_file()
    assert "## Context Pack" in (repo / "AGENTS.md").read_text(encoding="utf-8")
    gi = (repo / ".gitignore").read_text(encoding="utf-8")
    assert ".context/private/" in gi

    status = cmd_status(cwd=repo)
    assert "protocol: 0.1" in status
    assert "always_on_bytes:" in status

    findings = run_doctor(cwd=repo)
    assert all(f.severity != "error" for f in findings)


def test_decision_and_inspect(repo: Path) -> None:
    cmd_init(cwd=repo)
    path = Path(cmd_decision("Use Postgres for primary store", cwd=repo))
    assert path.is_file()
    assert "postgres" in path.name

    prefs = repo / ".context" / "prefs" / "go-style.md"
    prefs.write_text("# Go style\nUse gofmt.\n", encoding="utf-8")

    out = cmd_inspect("postgres database architecture", cwd=repo)
    assert str(Path("decisions") / path.name) in out
    assert "routed_estimate_tokens:" in out
    assert "load_all_estimate_tokens:" in out
    assert "savings_ratio:" in out
    assert "% fewer tokens)" in out


def test_doctor_catches_secrets_and_budget(repo: Path) -> None:
    cmd_init(cwd=repo)
    bad = repo / ".context" / "prefs" / "leak.md"
    bad.write_text("api_key = \"sk-1234567890abcdef\"\n", encoding="utf-8")
    findings = run_doctor(cwd=repo)
    assert any(f.code == "secret_like" for f in findings)

    policy = repo / ".context" / "POLICY.md"
    policy.write_text("x" * 3000, encoding="utf-8")
    findings = run_doctor(cwd=repo)
    assert any(f.code == "always_on_budget" for f in findings)


def test_doctor_broken_supersedes(repo: Path) -> None:
    cmd_init(cwd=repo)
    d = repo / ".context" / "decisions" / "20261004-new.md"
    d.write_text(
        "---\nsupersedes: 20260101-missing.md\n---\n\n# New\n",
        encoding="utf-8",
    )
    findings = run_doctor(cwd=repo)
    assert any(f.code == "broken_supersedes" for f in findings)


def test_sync_adapters(repo: Path) -> None:
    cmd_init(cwd=repo)
    out = cmd_sync(cwd=repo)
    assert "CLAUDE.md" in out
    assert (repo / "CLAUDE.md").is_file()
    assert "@AGENTS.md" in (repo / "CLAUDE.md").read_text(encoding="utf-8")
    assert (repo / ".cursor" / "rules" / "context-pack.mdc").is_file()
    assert (repo / ".github" / "copilot-instructions.md").is_file()


def test_secret_patterns() -> None:
    assert scan_text("AKIAIOSFODNN7EXAMPLE")
    assert scan_text("github token ghp_abcdefghijklmnopqrstuv")
    assert not scan_text("no secrets here, just postgres and redis")


def test_status_help_shows_example(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["status", "--help"])
    assert exc.value.code == 0
    assert "Example:\n  ctx status" in capsys.readouterr().out


def test_cli_main_doctor(repo: Path) -> None:
    cmd_init(cwd=repo)
    assert main(["--cwd", str(repo), "doctor"]) == 0
    assert main(["--cwd", str(repo), "status"]) == 0


def test_cli_module_entrypoint(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cmd_init(cwd=repo)
    src = str(Path(__file__).resolve().parents[1] / "src")
    monkeypatch.setenv("PYTHONPATH", src)
    proc = subprocess.run(
        [sys.executable, "-m", "context_pack", "--cwd", str(repo), "status"],
        check=False,
        capture_output=True,
        text=True,
        cwd=repo,
    )
    assert proc.returncode == 0, proc.stderr
    assert "protocol: 0.1" in proc.stdout


def test_load_manifest_missing_file(repo: Path) -> None:
    pack = repo / ".context"
    pack.mkdir()
    with pytest.raises(FileNotFoundError):
        load_manifest(pack)


def test_load_manifest_invalid_toml(repo: Path) -> None:
    pack = repo / ".context"
    pack.mkdir()
    (pack / "manifest.toml").write_text("this is not = [valid toml", encoding="utf-8")
    with pytest.raises(tomllib.TOMLDecodeError):
        load_manifest(pack)


def test_load_manifest_fills_defaults_for_missing_fields(repo: Path) -> None:
    pack = repo / ".context"
    pack.mkdir()
    (pack / "manifest.toml").write_text('name = "demo"\n', encoding="utf-8")
    manifest = load_manifest(pack)
    assert manifest.name == "demo"
    assert manifest.context_protocol == "0.1"
    assert manifest.always_on == ["POLICY.md"]
    assert manifest.max_always_on_bytes == 2048
    assert manifest.roots == ["decisions", "prefs", "state"]
    assert manifest.private_roots == ["private"]
    assert manifest.write_back == ["decisions", "prefs", "state"]
    assert manifest.forbid_write == ["POLICY.md", "manifest.toml"]


def test_load_manifest_preserves_custom_overrides(repo: Path) -> None:
    pack = repo / ".context"
    pack.mkdir()
    (pack / "manifest.toml").write_text(
        '''context_protocol = "0.2"
name = "custom"
always_on = []
max_always_on_bytes = 512
roots = ["knowledge", "notes"]
private_roots = ["local"]
write_back = ["notes"]
forbid_write = ["locked.md"]
''',
        encoding="utf-8",
    )

    manifest = load_manifest(pack)

    assert manifest.context_protocol == "0.2"
    assert manifest.name == "custom"
    assert manifest.always_on == []
    assert manifest.max_always_on_bytes == 512
    assert manifest.roots == ["knowledge", "notes"]
    assert manifest.private_roots == ["local"]
    assert manifest.write_back == ["notes"]
    assert manifest.forbid_write == ["locked.md"]


def test_load_manifest_unknown_version_still_loads(repo: Path) -> None:
    pack = repo / ".context"
    pack.mkdir()
    (pack / "manifest.toml").write_text('context_protocol = "9.9"\n', encoding="utf-8")
    manifest = load_manifest(pack)
    assert manifest.context_protocol == "9.9"


def test_doctor_reports_unknown_protocol_version(repo: Path) -> None:
    cmd_init(cwd=repo)
    manifest_path = repo / ".context" / "manifest.toml"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8").replace('"0.1"', '"9.9"'),
        encoding="utf-8",
    )
    findings = run_doctor(cwd=repo)
    assert any(f.code == "unknown_protocol" for f in findings)


def test_doctor_reports_bad_manifest_on_invalid_toml(repo: Path) -> None:
    cmd_init(cwd=repo)
    (repo / ".context" / "manifest.toml").write_text("not = [valid", encoding="utf-8")
    findings = run_doctor(cwd=repo)
    assert any(f.code == "bad_manifest" for f in findings)
