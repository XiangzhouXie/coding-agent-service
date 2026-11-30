"""Check case paths and CLI handoff without starting Docker or calling a model."""

import sys

import pytest

from coding_agent import baseline, cli, workflow


@pytest.mark.parametrize("absolute_paths", [False, True])
def test_case_paths_are_relative_to_configuration(monkeypatch, tmp_path, absolute_paths):
    case = baseline.load_practice_case()
    directory = tmp_path / "case"
    directory.mkdir()
    configuration = directory / "case.json"
    payload = case.model_dump(mode="json")
    if not absolute_paths:
        payload.update(source_dir="repo", acceptance_script="verify.py")
    baseline.save_json(configuration, payload)
    monkeypatch.chdir(tmp_path)

    loaded = baseline.load_case(configuration.relative_to(tmp_path))

    assert loaded.task == case.task
    assert loaded.allowed_files == case.allowed_files
    assert loaded.source_dir == (case.source_dir if absolute_paths else directory / "repo")
    assert loaded.acceptance_script == (
        case.acceptance_script if absolute_paths else directory / "verify.py"
    )


@pytest.mark.parametrize("command", ["run", "workflow"])
def test_cli_passes_selected_case_to_runner(monkeypatch, tmp_path, command, capsys):
    case = baseline.load_practice_case().model_copy(update={
        "case_id": "selected-case", "task": "本次选择的另一项修复任务。",
    })
    configuration = tmp_path / "case.json"
    baseline.save_json(configuration, case)
    calls = []

    def run_selected(image, *, case, **options):
        calls.append((case, options))
        return tmp_path / "result", {"accepted": True, "case": case.case_id}

    monkeypatch.setattr(workflow, "run_workflow", run_selected)
    monkeypatch.setattr(cli, "run_baseline", run_selected)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setattr(sys, "argv", ["coding-agent", command, "--case", str(configuration)])

    assert cli.main() == 0
    assert len(calls) == 1
    assert calls[0][0] == case
    assert '"case": "selected-case"' in capsys.readouterr().out
    if command == "run":
        assert calls[0][1] == {"scripted": False, "plan": None}


def test_smoke_rejects_case_selection(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["coding-agent", "smoke", "--case", "case.json"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert "--case 只用于 run 或 workflow" in capsys.readouterr().err
