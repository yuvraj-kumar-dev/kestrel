import httpx
import yaml
from typer.testing import CliRunner

from jobpilot.http import RetryingClient
from jobpilot.resolver import find_company, slug_candidates
from tests.test_sources import ASHBY, GH, LEVER

# Recorded shapes (2026-12-24): unknown boards answer 404 on Greenhouse, Ashby and Workable,
# and 200 + {"ok": false} on Lever.
BOARDS = {
    ("boards-api.greenhouse.io", "/v1/boards/acme"): {"name": "Acme Corp", "content": ""},
    ("boards-api.greenhouse.io", "/v1/boards/acme/jobs"): {"jobs": GH["jobs"] * 3},  # 3 open jobs
    ("api.ashbyhq.com", "/posting-api/job-board/acme"): ASHBY,
    ("api.lever.co", "/v0/postings/hugging-face"): LEVER,
}


def recorded(request: httpx.Request):
    body = BOARDS.get((request.url.host, request.url.path))
    if body is not None:
        return httpx.Response(200, json=body)
    if request.url.host == "api.lever.co":
        return httpx.Response(200, json={"ok": False, "error": "Document not found"})
    return httpx.Response(404, json={"status": 404})


def client():
    return RetryingClient(httpx.Client(transport=httpx.MockTransport(recorded)), sleep=lambda s: None)


def test_slug_candidates():
    assert slug_candidates("Hugging Face, Inc.") == ["huggingface", "hugging-face"]
    assert slug_candidates("Procter & Gamble") == ["procterandgamble", "procter-and-gamble", "proctergamble",
                                                   "procter-gamble"]
    assert slug_candidates("  ") == []


def test_hit_on_one_ats():
    [hit] = find_company("Hugging Face", client=client())
    assert (hit.board, hit.job_count) == ("lever:hugging-face", 1)


def test_multiple_ats_sorted_by_job_count():
    hits = find_company("Acme", client=client())
    assert [(h.board, h.job_count) for h in hits] == [("greenhouse:acme", 3), ("ashby:acme", 1)]
    gh = next(h for h in hits if h.source == "greenhouse")
    assert gh.name == "Acme Corp"


def test_miss():
    assert find_company("Zzyzx Labs", client=client()) == []


def test_cli_find_and_import(tmp_path, monkeypatch):
    from jobpilot import cli
    from jobpilot.config import init_workspace

    init_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "find_companies", lambda names: {n: find_company(n, client=client()) for n in names})
    runner = CliRunner()

    res = runner.invoke(cli.app, ["watch", "find", "Hugging Face", "Zzyzx Labs", "--yes"])
    assert res.exit_code == 0, res.output
    assert "no board found" in res.output

    (tmp_path / "companies.csv").write_text("name,url\nAcme,\nPalantir,https://jobs.lever.co/palantir\n",
                                            encoding="utf-8")
    res = runner.invoke(cli.app, ["watch", "import", "companies.csv", "--yes"])
    assert res.exit_code == 0, res.output
    watchlist = yaml.safe_load((tmp_path / "jobpilot.yaml").read_text(encoding="utf-8"))["sources"]["watchlist"]
    assert "lever:hugging-face=Hugging Face" in watchlist
    assert "lever:palantir=Palantir" in watchlist
    assert "greenhouse:acme" in watchlist and "ashby:acme=Acme" not in watchlist  # --yes adds the best only
