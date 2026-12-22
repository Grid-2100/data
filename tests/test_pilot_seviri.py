"""Offline EUMETSAT transport checks, with no access to actual credentials."""

import json
from types import SimpleNamespace

import pytest

from scripts import pilot_seviri as pilot


class Response:
    def __init__(self, status=200, data=None, body=None, headers=None):
        self.status_code = status
        self.data = data
        self.headers = headers or {}
        if body is not None:
            self.raw = SimpleNamespace(read=lambda n, **kw: body[:n])

    def json(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


def test_range_windows():
    # Generate three small windows instead of allocating a 64 MiB object.
    def get(url, headers, stream):
        assert stream and url.endswith(".nat") and headers["Accept-Encoding"] == "identity"
        lo, hi = map(int, headers["Range"].split("=")[1].split("-"))
        buf = bytes(i % 251 for i in range(lo, hi + 1))
        return Response(
            206,
            body=buf,
            headers={"Content-Range": f"bytes {lo}-{hi}/300000000", "ETag": '"version"'},
        )

    assert pilot.ranges(get, pilot.PRODUCTS[0])["verified"]


def test_range_fail_closed():
    assert not pilot.ranges(lambda *a, **kw: Response(), pilot.PRODUCTS[0])["verified"]
    for response in (
        Response(401),
        Response(429),
        Response(206, headers={"Content-Range": "bytes 1-3/20"}),
        Response(206, body=b"12", headers={"Content-Range": "bytes 0-2/20"}),
    ):
        with pytest.raises(pilot.PilotError):
            pilot.probe(lambda *a, **kw: response, "example", 0, 3)


def test_resume_and_clean_only_our_job(monkeypatch, tmp_path):
    monkeypatch.setattr(pilot, "STATE", tmp_path / "job.json")
    data = {"jobs": {}}
    calls = []

    def call(method, url, **kw):
        calls.append(method)
        if method == "POST":
            return Response(200, {"data": ["ours"]})
        if method == "PATCH":
            assert kw["json"] == {"uuids": ["ours"]}
            return Response(204)
        if len(calls) == 2:
            raise TimeoutError
        if url.endswith("/download"):
            return Response(body=b"data")
        assert url.endswith("/ours")
        return Response(200, {"ours": {"status": "DONE", "output_products": ["file.tif"]}})

    monkeypatch.setattr(pilot, "check_tiff", lambda body: {"bytes": len(body)})
    with pytest.raises(TimeoutError):
        pilot.measure(call, data, pilot.PRODUCTS[0])
    data = json.loads(pilot.STATE.read_text())
    pilot.measure(call, data, pilot.PRODUCTS[0])
    pilot.measure(call, data, pilot.PRODUCTS[0])
    assert calls == ["POST", "GET", "GET", "GET", "PATCH"]
    assert "cycle_s" not in data["jobs"][pilot.PRODUCTS[0]]


def test_ambiguous_submission(monkeypatch, tmp_path):
    monkeypatch.setattr(pilot, "STATE", tmp_path / "job.json")

    def call(*a, **kw):
        raise TimeoutError

    with pytest.raises(TimeoutError):
        pilot.measure(call, {"jobs": {}}, pilot.PRODUCTS[0])
    with pytest.raises(pilot.PilotError, match="Ambiguous"):
        pilot.measure(None, json.loads(pilot.STATE.read_text()), pilot.PRODUCTS[0])


def test_sample():
    assert len(set(pilot.PRODUCTS)) == 12
    for n in range(1, 5):
        assert sum(p.startswith(f"MSG{n}-") for p in pilot.PRODUCTS) == 3
    assert pilot.CHAIN["roi"]["NSWE"] == [61.75, 48.75, -10.25, 3.75]


def test_geo_validation():
    np = pytest.importorskip("numpy")
    rio = pytest.importorskip("rasterio")

    def sample(top):
        with rio.io.MemoryFile() as f:
            with f.open(
                driver="GTiff",
                count=1,
                width=280,
                height=260,
                dtype="uint16",
                crs="EPSG:4326",
                transform=rio.transform.from_bounds(-10.25, 48.75, 3.75, top, 280, 260),
            ) as out:
                out.write(np.arange(280 * 260, dtype="uint16").reshape(260, 280), 1)
            return f.read()

    result = pilot.check_tiff(sample(61.75))
    assert result["valid_pixels"] == 280 * 260
    assert result["gb_centres"] == 270 * 250
    assert result["gb_missing"] == 0
    with pytest.raises(pilot.PilotError):
        pilot.check_tiff(sample(60.0))
