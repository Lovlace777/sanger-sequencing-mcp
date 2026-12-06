import io
import json
import zipfile

import httpx
import pytest

from seqmcp import client


def make_zip(name="sample.seq", data=b"ACGT"):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(name, data)
    return output.getvalue()


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(client, "load", lambda _: {"cookies": []})
    with client.Vendor("bgi") as vendor:
        yield vendor


def test_pagination_keeps_all_pages(api, monkeypatch):
    seen = []
    def response(method, path, data):
        seen.append(data["page"])
        return {"data": {"rows": [{"id": data["page"]}], "rowCount": 2}}
    monkeypatch.setattr(api, "request", response)
    assert api.pages("/list") == [{"id": 1}, {"id": 2}]
    assert seen == [1, 2]


def test_incomplete_pagination_is_error(api, monkeypatch):
    monkeypatch.setattr(api, "request", lambda *a, **k: {"data": {"rows": [], "rowCount": 2}})
    with pytest.raises(client.SequencingError, match="分页数量"):
        api.pages("/list")


def test_total_changes_are_error(api, monkeypatch):
    responses = iter([{"data": {"rows": [1], "rowCount": 2}},
                      {"data": {"rows": [2], "rowCount": 3}}])
    monkeypatch.setattr(api, "request", lambda *a, **k: next(responses))
    with pytest.raises(client.SequencingError, match="总条数变化"):
        api.pages("/list")


def test_login_redirect_not_a_download(api):
    api.http.close()
    api.http = httpx.Client(transport=httpx.MockTransport(
        lambda _: httpx.Response(302, headers={"location": "/login"})))
    with pytest.raises(client.SequencingError) as error:
        api.request("GET", "/file", binary=True)
    assert error.value.code == "not_logged_in"


def test_scope_rejects_unowned_order(api, monkeypatch):
    monkeypatch.setattr(api, "orders", lambda: [{"order_id": "abc", "order_number": "H1"}])
    with pytest.raises(client.SequencingError) as error:
        api.resolve_order("someone-elses-id")
    assert error.value.code == "order_not_found"


@pytest.mark.parametrize("name", ["../secret", "/absolute", r"..\secret", "C:/secret"])
def test_zip_rejects_traversal(name):
    with pytest.raises(client.SequencingError) as error:
        client.validate_zip(make_zip(name))
    assert error.value.code == "unsafe_archive"


def test_html_is_not_zip():
    with pytest.raises(client.SequencingError):
        client.validate_zip(b"<html>login</html>")


def test_archive_inventory():
    result = client.validate_zip(make_zip())
    assert result[0]["name"] == "sample.seq"
    assert result[0]["bytes"] == 4


def test_dedup_and_corrupt_file_repair(api, monkeypatch, tmp_path):
    monkeypatch.setattr(client, "DATA", tmp_path)
    order = {"provider": "bgi", "order_id": "abc", "order_number": "H1"}
    monkeypatch.setattr(api, "resolve_order", lambda _: order)
    monkeypatch.setattr(api, "samples", lambda _: [{"reaction_id": "r1", "sample_id": "s1"}])
    calls = []
    def request(method, path, **kwargs):
        calls.append(path)
        return make_zip() if path.startswith("/downfile/") else {"data": {"fileid": "f1"}}
    monkeypatch.setattr(api, "request", request)
    first = api.download("H1")
    assert first["status"] == "downloaded"
    assert api.download("H1")["status"] == "unchanged"
    assert len(calls) == 2
    from pathlib import Path
    Path(first["path"]).write_bytes(b"broken")
    assert api.download("H1")["status"] == "downloaded"
    assert len(calls) == 4


def test_failed_reaction_is_retained(api, monkeypatch):
    monkeypatch.setattr(api, "pages", lambda *a: [{
        "sampleName": "failed clone", "orderNumber": "H1", "sampleId": "s1",
        "experimentId": "r1", "result": "失败，取消测序"}])
    samples = api.samples()
    assert len(samples) == 1
    assert samples[0]["result"] == "失败，取消测序"


def test_bgi_fuzzy_order_filter_does_not_mix_supplements(api, monkeypatch):
    monkeypatch.setattr(api, "pages", lambda *a: [
        {"orderNumber": "H123", "sampleId": "s1", "experimentId": "r1"},
        {"orderNumber": "H123-1", "sampleId": "s2", "experimentId": "r2"}])
    result = api.samples({"order_number": "H123"})
    assert [r["sample_id"] for r in result] == ["s1"]


def test_read_rejects_outside_data(tmp_path):
    outside = tmp_path / "outside.zip"
    outside.write_bytes(make_zip())
    with pytest.raises(client.SequencingError):
        client.read_result(str(outside), "sample.seq")
