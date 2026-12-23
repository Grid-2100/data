import gzip
import hashlib
import json
import zipfile
from types import SimpleNamespace

import pytest

from grid2100_data.der import sources, worker
from grid2100_data.state import State


def test_versioning_and_separation(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "key_path", lambda s: tmp_path)
    state = State(tmp_path)
    worker.seed(state)
    worker.seed(state)
    assert len(list(sources.series_ids())) == state.counts("der")[0]["count"]
    for provider in ["northernpowergrid", "spenergynetworks"]:
        for edition in ["old", "old", "new"]:
            spec = dict(series=provider + "/embedded-capacity-register", period="2026-12")
            doc = dict(
                dataset_id="embedded-capacity-register",
                metas=dict(default=dict(records_count=4, data_processed=edition, license="test")),
            )
            worker.expand(state, spec, lambda _: json.dumps(doc))
    assert state.db.execute("select count(*) from tasks where kind='der-file'").fetchone()[0] == 4


def test_sheffield_reuse_by_edition_and_origin(tmp_path):
    state = State(tmp_path)
    name = "abc.csv.gz"
    base = "https://storage.googleapis.com/sheffieldsolarcapacity/"
    doc = {day: {name: base + day + "/" + name} for day in ["20240101", "20240102"]}
    t = state.add("power-history", "pv-capacity", 1, dict(url=doc["20240101"][name]))
    state.update(t, status="done", result=json.dumps(dict(manifest="prior.json")))
    spec = dict(series="pvlive", period="2026-12")
    assert worker.expand(state, spec, lambda _: json.dumps(doc)) == dict(
        files=2, reused=["prior.json"]
    )
    assert state.next("der")["payload"]["edition"] == "20240102"
    doc["20240102"][name] = "https://untrusted.example/"
    with pytest.raises(ValueError):
        worker.expand(state, spec, lambda _: json.dumps(doc))


def test_discovery():
    def get(_):
        return (
            '<a href="https://assets.publishing.service.gov.uk/media/abc/REPD_2026.csv">CSV</a>' * 2
            + '<a href="https://elsewhere.example/REPD_fake.csv">bad</a>'
        )

    assert len(list(sources.discover("desnz/repd", "2026", get))) == 1
    fit = "fit/data/feed-tariff-installation-report-31-december-2025"
    doc = "".join(f'<a href="/sites/default/files/fit-{i}.xlsx"></a>' for i in range(3))
    assert len(list(sources.discover(fit, "2026", lambda _: doc))) == 3
    template = '<tr><td>Accredited Stations ({})</td><td><a href="https://ofgemcloud.sharepoint.com/:x:/s/RERExternalReportsLive/{}?download=1"></a></td></tr>'
    page = template.format("REGO", "a") + template.format("RO", "b")
    assert sources.station_url(page, "RO").endswith("/b?download=1")
    with pytest.raises(ValueError):
        sources.station_url(page.replace("ofgemcloud", "example"), "RO")


def test_validate(tmp_path):
    p = tmp_path / "sample.part"
    spec = dict(filename="register.csv", series="spenergynetworks/example", rows=1)
    p.write_bytes(b'a;b;c\n1;"two\nlines";3\n')
    assert worker.validate(p, spec)["rows"] == 1
    with pytest.raises(ValueError):
        worker.validate(p, dict(spec, rows=2))
    p.write_bytes(b"<html>sign in</html>")
    with pytest.raises(ValueError):
        worker.validate(p, spec)
    p.write_bytes(gzip.compress(b"a,b\n1,2\n")[:-3])
    with pytest.raises(EOFError):
        worker.validate(p, dict(filename="a.csv.gz"))
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("example", "not a workbook")
    with pytest.raises(ValueError):
        worker.validate(p, dict(filename="bad.xlsx"))
    p.write_bytes(b"OSMHeader")
    worker.validate(p, dict(filename="x.pbf", md5=hashlib.md5(p.read_bytes()).hexdigest()))
    with pytest.raises(ValueError):
        worker.validate(p, dict(filename="x.pbf", md5="bad"))


def test_crash_after_download(tmp_path, monkeypatch):
    state = State(tmp_path / "state")
    guard = SimpleNamespace(path=tmp_path.joinpath, root=tmp_path, check=lambda: None)
    spec = dict(
        series="nged", filename="ecr.csv", edition="2026", url="https://example.org/ecr.csv"
    )
    task_id = state.add("der", "der-file", 1, spec)
    state.update(task_id, status="running")
    state.recover("der")
    task = state.next("der")

    class Response:
        status_code = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def iter_content(self, n):
            yield b"a,b,c\n1,2,3\n"

    monkeypatch.setattr(worker.time, "sleep", lambda _: None)

    def crash(*args):
        raise InterruptedError()

    save = worker.atomic_json
    monkeypatch.setattr(worker, "atomic_json", crash)
    with pytest.raises(InterruptedError):
        worker.acquire(SimpleNamespace(get=lambda *a, **kw: Response()), guard, state, task, None)
    monkeypatch.setattr(worker, "atomic_json", save)
    result = worker.acquire(SimpleNamespace(), guard, state, task, None)
    assert result["rows"] == 1
    assert json.loads(guard.path(result["manifest"]).read_text())["receipt"]["received_at"]
    worker.failed(state, task, ValueError("sensitive"))
    assert state.next("der") is None
    assert state.db.execute("select error from tasks").fetchone()[0] == "ValueError"


def test_private_access_waits_and_is_origin_scoped(tmp_path, monkeypatch):
    state = State(tmp_path / "state")
    path = tmp_path / "key"
    monkeypatch.setattr(worker, "key_path", lambda s: path)
    series = "ukpowernetworks/ukpn-embedded-capacity-register"
    t = state.add("der", "der-file", 0, dict(series=series))
    worker.seed(state)
    assert (
        state.db.execute("select status from tasks where id=?", (t,)).fetchone()[0]
        == "waiting_access"
    )
    assert not worker.restricted("spenergynetworks/embedded-capacity-register-50kv-1mw")
    path.write_text("example")
    url = "https://ukpowernetworks.opendatasoft.com/api/example"
    path.chmod(0o644)
    with pytest.raises(ValueError):
        worker.headers(series, url)
    path.chmod(0o600)
    worker.seed(state)
    assert state.next("der")["id"] == t
    assert worker.headers(series, url) == {"Authorization": "Apikey example"}
    assert worker.headers("nged", url) == {}
    with pytest.raises(ValueError):
        worker.headers(series, url.replace("com/", "com.example/"))


def test_ssen_monthly_files_and_heat_pump_editions():
    row = dict(
        name="Nov",
        last_modified="2026-12-01",
        url="https://data-api.ssen.co.uk/dataset/example.xlsx",
    )
    doc = {
        "result": {"resources": [row, dict(row, name="Latest"), dict(row, url=row["url"] + ".csv")]}
    }
    assert len(list(sources.discover("ssen", "2026", lambda _: json.dumps(doc)))) == 1

    def fetch(url):
        if "collections" in url:
            return '<a href="/government/statistics/heat-pump-deployment-statistics-june-2025"></a>'
        return '<a href="https://assets.publishing.service.gov.uk/media/test/heat.xlsx"></a>'

    assert next(sources.discover("desnz/heat-pumps", "2026", fetch))["filename"] == "heat.xlsx"


@pytest.mark.parametrize("point", ["before", "during", "after"])
def test_portal_edition_change(tmp_path, monkeypatch, point):
    state = State(tmp_path / "state")
    guard = SimpleNamespace(root=tmp_path, path=tmp_path.joinpath, check=lambda: None)
    series = "northernpowergrid/embedded-capacity-register"
    edition = "old"

    def read(url):
        return json.dumps(
            dict(
                dataset_id="embedded-capacity-register",
                metas=dict(default=dict(records_count=1, data_processed=edition, license="test")),
            )
        )

    spec = next(sources.discover(series, "", read))
    state.add("der", "der-file", 3, spec)
    task = state.next("der")
    task["created_at"] = "2026-12-21T00:00:00Z"
    calls = []

    class Response:
        status_code = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def iter_content(self, n):
            nonlocal edition
            calls.append(1)
            if point == "during":
                edition = "new"
            yield b"a;b;c\n1;2;3\n"

    client = SimpleNamespace(get=lambda *a, **kw: Response())
    monkeypatch.setattr(worker.time, "sleep", lambda *_: None)
    if point == "before":
        edition = "new"
    if point != "after":
        with pytest.raises(worker.EditionChanged):
            worker.acquire(client, guard, state, task, read)
        assert len(calls) == int(point == "during")
        assert not list(tmp_path.rglob("*.receipt.json"))
        assert not list(tmp_path.rglob("*.csv"))
    else:
        with monkeypatch.context() as patch:
            patch.setattr(
                worker, "atomic_json", lambda *_: (_ for _ in ()).throw(InterruptedError())
            )
            with pytest.raises(InterruptedError):
                worker.acquire(client, guard, state, task, read)
        edition = "new"
        result = worker.acquire(None, guard, state, task, None)
        saved = json.loads(guard.path(result["manifest"]).read_text())
        assert saved["source"] == spec and len(calls) == 1
        assert saved["receipt"]["source_id"] == sources.source_key(spec)
        worker.expand(state, state.next("der")["payload"], read)
    assert state.db.execute("select count(*) from tasks where kind='der-file'").fetchone()[0] == 2
