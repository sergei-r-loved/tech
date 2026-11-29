import json

REPO = "tech/quarantine_plugin"
GIT_COMMIT = "ag14fosht45g"
RUNS_URL = "/v1/runs"


def test_server_accepts_real_plugin_report(client, pytester, monkeypatch):
    """Контракт: JSON, который пишет настоящий плагин, сервер принимает."""
    for var in ("RUN_ID", "BRANCH", "CI_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("REPO", REPO)
    monkeypatch.setenv("GIT_COMMIT", GIT_COMMIT)
    pytester.makepyfile(
        """
        def test_passes():
            pass

        def test_fails():
            assert 1 == 2
        """
    )

    pytester.runpytest("--flaky-report=r.json")
    report = json.loads((pytester.path / "r.json").read_text("utf-8"))

    response = client.post(RUNS_URL, json=report)

    assert response.status_code == 202, response.json()
