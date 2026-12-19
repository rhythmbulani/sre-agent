from injector.cases import ALL_CASES


def test_machine_split_covers_every_case_once():
    from eval.run import machine_split

    split = machine_split()
    every = [cid for share in split.values() for cid in share]
    assert sorted(every) == sorted(ALL_CASES) and len(every) == len(set(every))
    assert len(split["pc"]) < len(split["kaggle"])


def test_replay_run_resumes_and_skips_missing_snapshots(tmp_path, monkeypatch, capsys):
    import json

    from eval import run

    calls = []

    def row(sid):
        keys = ["top1_service", "top1_cause", "action_tool", "action_service"]
        return {
            "scenario": sid,
            **dict.fromkeys(keys),
            "top1_ok": False,
            "fix_ok": False,
            "seconds_to_diagnosis": 0,
        }

    monkeypatch.setenv("SRE_AGENT_RUNS_DIR", str(tmp_path))
    monkeypatch.setattr(run, "run_one", lambda sid, *a: calls.append(sid) or row(sid))
    out = tmp_path / "eval" / "r.jsonl"
    out.parent.mkdir()
    out.write_text(json.dumps({"scenario": "S01", "run": 1}) + "\n")
    rc = run.main(
        ["--system", "baseline", "--replay", "--scenarios", "S01,S02", "--out", "r.jsonl"]
    )
    assert rc == 0 and calls == ["S02"]
    assert len(out.read_text().splitlines()) == 2
