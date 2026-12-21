"""Exercise the installed ECMWF SDK with a synthetic credential and no sockets."""

import json
import warnings

import pytest
import requests

from grid2100_data.copernicus import ADS, CDS, copernicus_client, copernicus_key, job_id
from grid2100_data.http import PermanentFailure, TransientFailure

TOKEN = "synthetic-test-value"


@pytest.fixture
def credential(tmp_path):
    path = tmp_path / "credential"
    path.write_text(f"url: {CDS}\nkey: {TOKEN}\n")
    return path


@pytest.fixture(autouse=True)
def sent(monkeypatch):
    requests_sent = []

    def send(adapter, request, **kwargs):
        requests_sent.append(request)
        response = requests.Response()
        response.url = request.url
        response.request = request
        response.status_code = 200
        response._content = b'{"jobs":[]}'
        if request.url.endswith("/jobs/example"):
            link = {"rel": "self", "href": "https://other.invalid/jobs/example"}
            response._content = json.dumps({"links": [link]}).encode()
        if request.url.endswith("/redirect"):
            response.status_code = 307
            response.headers["Location"] = "https://other.invalid/next"
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return requests_sent


@pytest.mark.parametrize("endpoint", [CDS, ADS])
def test_client_uses_selected_origin_including_catalogue(credential, sent, endpoint):
    client = copernicus_client(endpoint, credential)
    assert client.get_jobs().json["jobs"] == []
    assert len(sent) == 2
    assert all(req.url.startswith(endpoint + "/") for req in sent)
    assert all(req.headers["PRIVATE-TOKEN"] == TOKEN for req in sent)
    assert not client.session.trust_env


def test_redirect_and_sdk_link_blocked_before_transport(credential, sent):
    client = copernicus_client(CDS, credential)
    with pytest.raises(PermanentFailure, match="origin"):
        client.get_process("redirect")
    remote = client.get_remote("example")
    with pytest.raises(PermanentFailure, match="origin"):
        _ = remote.status
    assert len(sent) == 3
    assert all(req.url.startswith(CDS + "/") for req in sent)


@pytest.mark.parametrize(
    "url",
    [
        ADS,
        CDS.replace("https:", "http:"),
        CDS.replace("/api", ":8443/api"),
        CDS.replace("/api", ".other.invalid/api"),
        CDS.replace("/api", "@other.invalid/api"),
    ],
)
def test_reject_changed_origin(credential, sent, url):
    session = copernicus_client(CDS, credential).session
    with pytest.raises(PermanentFailure, match="origin"):
        session.get(url)
    assert len(sent) == 1


@pytest.mark.parametrize(
    "contents",
    [
        f"url: {ADS}\nkey: {TOKEN}",
        f"url: https://other.invalid/api\nkey: {TOKEN}",
        f"url: {CDS}\nkey: [{TOKEN}",
        f'url: {CDS}\nkey: "{TOKEN}\\n"',
        f"url: {CDS}\nkey: null",
        f"url: {CDS}\nkey: 123",
    ],
)
def test_invalid_credentials_are_private(credential, contents, sent):
    credential.write_text(contents)
    with pytest.raises(PermanentFailure) as error:
        copernicus_client(CDS, credential)
    assert TOKEN not in str(error.value)
    assert not sent


def test_catalogue_failure_does_not_warn_or_log_raw_exception(credential, monkeypatch, caplog):
    def unavailable(*args, **kwargs):
        raise requests.ConnectionError(TOKEN)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", unavailable)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        copernicus_client(CDS, credential)
    assert not caught
    assert TOKEN not in caplog.text


def test_unknown_endpoint_fails_before_loading_credential(credential):
    with pytest.raises(PermanentFailure, match="Unsupported"):
        copernicus_key("https://other.invalid/api", credential)


def test_job_id_excludes_query_or_path_fragments():
    assert job_id("abc-123") == "abc-123"
    for bad in (f"abc?signature={TOKEN}", "../job", "", None, "a" * 129):
        with pytest.raises(PermanentFailure) as error:
            job_id(bad)
        assert TOKEN not in str(error.value)


@pytest.mark.parametrize("status", [307, 429, 503])
def test_catalogue_cannot_swallow_blocked_redirect_or_retry_after(
    credential, monkeypatch, sent, status
):
    def send(adapter, request, **kwargs):
        sent.append(request)
        response = requests.Response()
        response.url = request.url
        response.request = request
        response.status_code = status
        response._content = b"{}"
        response.headers.update({"Location": "https://other.invalid", "Retry-After": "370"})
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    with pytest.raises(PermanentFailure if status == 307 else TransientFailure) as error:
        copernicus_client(CDS, credential)
    if status != 307:
        assert error.value.retry_after == 370
    assert len(sent) == 1
