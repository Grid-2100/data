"""Lossless, CF-described regional ERA5 Icechunk stores; one writer per store."""

import ctypes
import json
from datetime import datetime, timezone
from pathlib import Path

import eccodes as ec
import icechunk
import numpy as np
import zarr
from zarr.codecs import BloscCodec

from .http import PermanentFailure
from .state import utcnow

PROJECT = Path(__file__).resolve().parents[1]
CATALOGUE = json.loads((PROJECT / "catalogue/datasets.json").read_text())["records"]
SL_ALIASES = [
    "t2m",
    "d2m",
    "skt",
    "u10",
    "v10",
    "u100",
    "v100",
    "fg10",
    "tcc",
    "lcc",
    "mcc",
    "hcc",
    "sp",
    "msl",
    "blh",
    "tp",
    "sf",
    "sd",
    "stl1",
    "stl2",
    "stl3",
    "stl4",
    "swvl1",
    "swvl2",
    "swvl3",
    "swvl4",
    "sst",
    "sshf",
    "slhf",
    "ssrd",
    "fdir",
    "ssrdc",
    "cdir",
]
PL_ALIASES = ["t", "r", "u", "v", "z", "w"]
LEVELS = [1000, 975, 950, 925, 900, 850, 700, 500]
SPECS = {}
for kind, dataset, aliases in [
    ("single", "era5-single-levels-region", SL_ALIASES),
    ("pressure", "era5-pressure-levels-region", PL_ALIASES),
]:
    variables = next(r["variables"] for r in CATALOGUE if r["id"] == dataset)
    SPECS[kind] = {alias: dict(v, alias=alias) for alias, v in zip(aliases, variables, strict=True)}


def epoch(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def units(value):
    return value.replace("**", "").replace("(0 - 1)", "1")


def repository(path):
    config = icechunk.RepositoryConfig()
    config.max_concurrent_requests = 4
    config.max_concurrent_decodes = 2
    storage = icechunk.local_filesystem_storage(str(path))
    return icechunk.Repository.open_or_create(storage, config=config)


def codec():
    return [BloscCodec(cname="zstd", clevel=3, shuffle="bitshuffle")]


def create_array(
    group, name, shape, dtype, chunks, dimensions, *, fill_value=None, attrs=None, data=None
):
    kwargs = dict(
        dtype=dtype,
        chunks=chunks,
        dimension_names=dimensions,
        compressors=codec(),
        fill_value=fill_value,
        attributes=attrs or {},
    )
    if data is None:
        return group.create_array(name, shape=shape, **kwargs)
    kwargs.pop("dtype")
    return group.create_array(name, data=np.asarray(data, dtype=dtype), **kwargs)


def ensure_weather(group, kind, config):
    """Allocate coordinates/metadata, never a dense empty weather cube."""
    if "grid2100_layout_version" in group.attrs:
        if group.attrs["grid2100_layout_version"] != 1:
            raise PermanentFailure("Unsupported weather layout")
        return
    start = epoch(config["era5"]["start"])
    end = epoch(config["era5"]["allocated_end_exclusive"])
    n = (end - start) // 3600
    lat = np.arange(47, 63.001, 0.25, dtype=np.float64)
    lon = np.arange(-16, 6.001, 0.25, dtype=np.float64)
    fields = list(SPECS[kind])
    group.attrs.update(
        dict(
            grid2100_layout_version=1,
            Conventions="CF-1.10",
            title=f"Grid 2100 ERA5 {kind} levels",
            source="ECMWF ERA5 via CDS and official ARCO; see each ingestion manifest",
            licence="CC-BY-4.0",
            attribution="Generated using Copernicus Climate Change Service information (ERA5).",
            processing="Float32 values with lossless compression; native units and grid retained; latitude sorted ascending; original provider bytes retained.",
            time_start=config["era5"]["start"],
            allocated_end_exclusive=config["era5"]["allocated_end_exclusive"],
            coverage_notice="Allocated times are not availability. Consult _coverage/present and _ingest manifests.",
            publication_time="Unknown unless explicitly recorded in source manifests; never inferred from valid time.",
            receipt_time="Actual HTTP receipt times and source-object coverage are recorded in linked ingestion manifests.",
            variables=fields,
            created_at=utcnow(),
        )
    )
    time_attrs = dict(
        units="seconds since 1970-01-01 00:00:00",
        calendar="proleptic_gregorian",
        standard_name="time",
        axis="T",
    )
    create_array(
        group,
        "time",
        (n,),
        "i8",
        (min(8736, n),),
        ("time",),
        data=np.arange(start, end, 3600, dtype=np.int64),
        attrs=time_attrs,
    )
    create_array(
        group,
        "latitude",
        lat.shape,
        "f8",
        lat.shape,
        ("latitude",),
        data=lat,
        attrs=dict(units="degrees_north", standard_name="latitude", axis="Y"),
    )
    create_array(
        group,
        "longitude",
        lon.shape,
        "f8",
        lon.shape,
        ("longitude",),
        data=lon,
        attrs=dict(units="degrees_east", standard_name="longitude", axis="X"),
    )
    shape = (n, len(lat), len(lon))
    dims = ("time", "latitude", "longitude")
    chunks = (168, 32, 32)
    prefix = (len(fields),)
    pdims = ("variable",)
    if kind == "pressure":
        create_array(
            group,
            "pressure_level",
            (len(LEVELS),),
            "i4",
            (len(LEVELS),),
            ("pressure_level",),
            data=LEVELS,
            attrs=dict(units="hPa", standard_name="air_pressure", positive="down", axis="Z"),
        )
        shape = (n, len(LEVELS), len(lat), len(lon))
        dims = ("time", "pressure_level", "latitude", "longitude")
        chunks = (168, 1, 32, 32)
        prefix += (len(LEVELS),)
        pdims += ("pressure_level",)
    for name, spec in SPECS[kind].items():
        attrs = dict(
            long_name=spec["name"].replace("_", " "),
            units=units(spec["units"]),
            cds_variable=spec["name"],
            grib_parameter_id=spec["grib_parameter_id"],
            temporal_semantics=spec["temporal_semantics"],
        )
        if "Accumulated" in spec["temporal_semantics"]:
            attrs["cell_methods"] = "time: sum (interval: 1 hour)"
            attrs["interval_end_coordinate"] = "time"
            attrs["interval_duration_seconds"] = 3600
        create_array(group, name, shape, "f4", chunks, dims, fill_value=float("nan"), attrs=attrs)
    cover = group.create_group("_coverage")
    cover.attrs.update(
        dict(
            variable_names=fields,
            meaning="0 not ingested; 1 ingested including legitimate provider missing values",
            latitude_tile_width=32,
            longitude_tile_width=32,
        )
    )
    create_array(
        cover,
        "present",
        prefix + (n, 3, 3),
        "u1",
        (1,) * len(prefix) + (168, 1, 1),
        pdims + ("time", "latitude_tile", "longitude_tile"),
        fill_value=0,
    )
    provenance = group.create_group("_provenance")
    provenance.attrs.update(
        dict(
            variable_names=fields,
            expver_codes={"0": "not reported or not ingested", "1": "ERA5", "5": "ERA5T"},
            source_notice="ARCO drops GRIB reference times/expver; those remain unknown, not invented.",
        )
    )
    create_array(
        provenance,
        "expver",
        prefix + (n,),
        "u1",
        (1,) * len(prefix) + (168,),
        pdims + ("time",),
        fill_value=0,
    )
    create_array(
        provenance,
        "forecast_reference_time",
        prefix + (n,),
        "i8",
        (1,) * len(prefix) + (168,),
        pdims + ("time",),
        fill_value=int(np.iinfo(np.int64).min),
        attrs=dict(time_attrs, meaning="GRIB reference time; not operational publication time"),
    )
    for name in ["start_step_hours", "end_step_hours"]:
        create_array(
            provenance,
            name,
            prefix + (n,),
            "i2",
            (1,) * len(prefix) + (168,),
            pdims + ("time",),
            fill_value=-32768,
            attrs=dict(units="h"),
        )
    group.create_group("_ingest")


def finish_commit(repo, session, group, task, guard, manifest, metadata):
    guard.check()
    marker = group["_ingest"].create_group(task["id"])
    marker.attrs.update(
        dict(task_id=task["id"], manifest=manifest, completed_at=utcnow(), **metadata)
    )
    snapshot = session.commit(
        f"Ingest {task['kind']} {task['id'][:12]}",
        metadata={"task_id": task["id"], "manifest": manifest},
    )
    # Make the local commit durable before the queue is marked complete. There is
    # exactly one writer per store; reads pin snapshots.
    if ctypes.CDLL(None, use_errno=True).syncfs(guard.fd) != 0:
        raise OSError("Archive syncfs failed")
    guard.check()
    return snapshot


def already_committed(repo, task):
    session = repo.readonly_session("main")
    try:
        group = zarr.open_group(session.store, mode="r", use_consolidated=False)
    except zarr.errors.GroupNotFoundError:
        return None
    if "_ingest" in group and task["id"] in group["_ingest"]:
        return session.snapshot_id, dict(group["_ingest"][task["id"]].attrs)
    return None


def ingest_arco(task, buffer, start_time, latitude_slice, longitude_slice, guard, config, manifest):
    path = guard.path("standardised/era5/gb-surroundings/single-levels.icechunk")
    repo = repository(path)
    existing = already_committed(repo, task) if repo.lookup_branch("main") else None
    if existing:
        return existing[0]
    session = repo.writable_session("main")
    group = zarr.open_group(session.store, mode="a", use_consolidated=False)
    ensure_weather(group, "single", config)
    name = task["payload"]["variable"]
    i = list(SPECS["single"]).index(name)
    t0 = (start_time - epoch(config["era5"]["start"])) // 3600
    t1 = t0 + buffer.shape[0]
    for a in range(0, len(buffer), 168):
        guard.check()
        group[name][t0 + a : t0 + min(a + 168, len(buffer)), latitude_slice, longitude_slice] = (
            buffer[a : a + 168]
        )
    yt, xt = latitude_slice.start // 32, longitude_slice.start // 32
    group["_coverage/present"][i, t0:t1, yt, xt] = 1
    for j in sorted({0, len(buffer) // 2, len(buffer) - 1}):
        got = group[name][t0 + j, latitude_slice, longitude_slice]
        if not np.array_equal(got, buffer[j], equal_nan=True):
            raise PermanentFailure("Icechunk ARCO read-back mismatch")
    return finish_commit(
        repo,
        session,
        group,
        task,
        guard,
        manifest,
        dict(
            source="ECMWF ARCO",
            variable=name,
            time_indices=[t0, t1],
            latitude_indices=[latitude_slice.start, latitude_slice.stop],
            longitude_indices=[longitude_slice.start, longitude_slice.stop],
            provider_expver="not_reported",
        ),
    )


def decode_grib(path, task, guard, config):
    """Stream messages into a bounded disk-backed monthly buffer; validate all."""
    payload = task["payload"]
    kind = payload["product"]
    specs = SPECS[kind]
    names = payload["variables"]
    levels = LEVELS if kind == "pressure" else [0]
    nt = (epoch(payload["end_exclusive"]) - epoch(payload["start"])) // 3600
    stage = guard.path(f"staging/{task['id']}")
    stage.mkdir(parents=True, exist_ok=True)
    shape = (len(names), len(levels), nt, 65, 89)
    data = np.memmap(stage / "decoded.float32", dtype="f4", mode="w+", shape=shape)
    seen = np.zeros(shape[:3], dtype=bool)
    versions = np.zeros(shape[:3], dtype="u1")
    refs = np.full(shape[:3], np.iinfo(np.int64).min, dtype="i8")
    starts = np.full(shape[:3], -32768, dtype="i2")
    ends = starts.copy()
    param_map = {specs[name]["grib_parameter_id"]: name for name in names}
    expected_lat = np.arange(47, 63.001, 0.25)
    expected_lon = np.arange(-16, 6.001, 0.25)
    messages = 0
    with Path(path).open("rb") as stream:
        while (gid := ec.codes_grib_new_from_file(stream)) is not None:
            try:
                guard.check()
                param = int(ec.codes_get(gid, "paramId"))
                if param not in param_map:
                    raise PermanentFailure("Unexpected GRIB parameter")
                name = param_map[param]
                vi = names.index(name)
                if units(ec.codes_get(gid, "units")) != units(specs[name]["units"]):
                    raise PermanentFailure("Unexpected GRIB units")
                level = int(ec.codes_get(gid, "level")) if kind == "pressure" else 0
                if level not in levels:
                    raise PermanentFailure("Unexpected GRIB pressure level")
                li = levels.index(level)
                date = int(ec.codes_get(gid, "validityDate"))
                clock = int(ec.codes_get(gid, "validityTime"))
                valid = epoch(
                    f"{date:08d}"[:4]
                    + "-"
                    + f"{date:08d}"[4:6]
                    + "-"
                    + f"{date:08d}"[6:]
                    + f"T{clock // 100:02d}:{clock % 100:02d}:00Z"
                )
                elapsed = valid - epoch(payload["start"])
                ti = elapsed // 3600
                if elapsed % 3600 or not 0 <= ti < nt or seen[vi, li, ti]:
                    raise PermanentFailure("Duplicate or unexpected GRIB valid time")
                ni, nj = int(ec.codes_get(gid, "Ni")), int(ec.codes_get(gid, "Nj"))
                if (nj, ni) != (65, 89):
                    raise PermanentFailure("Unexpected GRIB spatial shape")
                lats = ec.codes_get_array(gid, "latitudes").reshape(nj, ni)
                lons = (ec.codes_get_array(gid, "longitudes").reshape(nj, ni) + 180) % 360 - 180
                iy = np.argsort(lats[:, 0])
                ix = np.argsort(lons[0, :])
                if not np.allclose(lats[iy, :], expected_lat[:, None]) or not np.allclose(
                    lons[:, ix], expected_lon[None, :]
                ):
                    raise PermanentFailure("Unexpected GRIB coordinates")
                values = ec.codes_get_values(gid).reshape(nj, ni)
                missing = ec.codes_get(gid, "missingValue")
                values[values == missing] = np.nan
                if np.isinf(values).any():
                    raise PermanentFailure("Infinite GRIB value")
                data[vi, li, ti] = values[iy][:, ix].astype("f4")
                seen[vi, li, ti] = True
                versions[vi, li, ti] = int(ec.codes_get(gid, "expver"))
                rd = int(ec.codes_get(gid, "dataDate"))
                rt = int(ec.codes_get(gid, "dataTime"))
                refs[vi, li, ti] = int(
                    datetime.strptime(f"{rd:08d}{rt:04d}", "%Y%m%d%H%M")
                    .replace(tzinfo=timezone.utc)
                    .timestamp()
                )
                if int(ec.codes_get(gid, "stepUnits")) != 1:
                    raise PermanentFailure("Unexpected GRIB step time unit")
                starts[vi, li, ti] = int(ec.codes_get(gid, "startStep"))
                ends[vi, li, ti] = int(ec.codes_get(gid, "endStep"))
                messages += 1
            finally:
                ec.codes_release(gid)
    if not seen.all():
        raise PermanentFailure(
            f"Incomplete GRIB response: {messages} messages; expected {int(seen.size)}"
        )
    data.flush()
    return data, dict(
        expver=versions, forecast_reference_time=refs, start_step_hours=starts, end_step_hours=ends
    )


def ingest_grib(task, path, guard, config, manifest):
    kind = task["payload"]["product"]
    store = guard.path(f"standardised/era5/gb-surroundings/{kind}-levels.icechunk")
    repo = repository(store)
    existing = already_committed(repo, task) if repo.lookup_branch("main") else None
    if existing:
        return existing[0]
    data, provenance = decode_grib(path, task, guard, config)
    session = repo.writable_session("main")
    group = zarr.open_group(session.store, mode="a", use_consolidated=False)
    ensure_weather(group, kind, config)
    t0 = (epoch(task["payload"]["start"]) - epoch(config["era5"]["start"])) // 3600
    nt = data.shape[2]
    t1 = t0 + nt
    for local, name in enumerate(task["payload"]["variables"]):
        index = list(SPECS[kind]).index(name)
        for level in range(data.shape[1]):
            for a in range(0, nt, 168):
                guard.check()
                selection = (slice(t0 + a, t0 + min(a + 168, nt)),)
                if kind == "pressure":
                    selection += (level,)
                group[name][selection] = data[local, level, a : a + 168]
            prefix = (index, level) if kind == "pressure" else (index,)
            group["_coverage/present"][prefix + (slice(t0, t1), slice(None), slice(None))] = 1
            for key, values in provenance.items():
                group[f"_provenance/{key}"][prefix + (slice(t0, t1),)] = values[local, level]
            for ti in sorted({0, nt // 2, nt - 1}):
                selection = (t0 + ti, level) if kind == "pressure" else (t0 + ti,)
                if not np.array_equal(
                    group[name][selection], data[local, level, ti], equal_nan=True
                ):
                    raise PermanentFailure("Icechunk GRIB read-back mismatch")
    snapshot = finish_commit(
        repo,
        session,
        group,
        task,
        guard,
        manifest,
        dict(
            source="Copernicus CDS",
            variables=task["payload"]["variables"],
            time_indices=[t0, t1],
            expver_values=np.unique(provenance["expver"]).tolist(),
        ),
    )
    del data
    return snapshot


def ingest_static(task, path, guard, config, manifest):
    repo = repository(guard.path("standardised/era5/gb-surroundings/static.icechunk"))
    existing = already_committed(repo, task)
    if existing:
        return existing[0]
    session = repo.writable_session("main")
    group = zarr.open_group(session.store, mode="a", use_consolidated=False)
    group.attrs.update(
        dict(
            grid2100_layout_version=1,
            title="ERA5 static geographical fields",
            Conventions="CF-1.10",
            licence="CC-BY-4.0",
            source="Copernicus CDS",
            reference_time=task["payload"]["start"],
        )
    )
    for name, values, unit in [
        ("latitude", np.arange(47, 63.001, 0.25), "degrees_north"),
        ("longitude", np.arange(-16, 6.001, 0.25), "degrees_east"),
    ]:
        if name not in group:
            create_array(
                group,
                name,
                values.shape,
                "f8",
                values.shape,
                (name,),
                data=values,
                attrs=dict(units=unit, standard_name=name),
            )
    if "_ingest" not in group:
        group.create_group("_ingest")
    expected = {"z", "lsm", "slt", "tvh", "tvl", "cvh", "cvl", "sdor"}
    seen = set()
    with Path(path).open("rb") as stream:
        while (gid := ec.codes_grib_new_from_file(stream)) is not None:
            try:
                guard.check()
                name = ec.codes_get(gid, "shortName")
                if name not in expected or name in seen:
                    raise PermanentFailure("Unexpected static GRIB field")
                nj, ni = int(ec.codes_get(gid, "Nj")), int(ec.codes_get(gid, "Ni"))
                if (nj, ni) != (65, 89):
                    raise PermanentFailure("Unexpected static grid")
                lat = ec.codes_get_array(gid, "latitudes").reshape(nj, ni)
                lon = (ec.codes_get_array(gid, "longitudes").reshape(nj, ni) + 180) % 360 - 180
                iy, ix = np.argsort(lat[:, 0]), np.argsort(lon[0, :])
                if not np.allclose(lat[iy, :], group["latitude"][:][:, None]) or not np.allclose(
                    lon[:, ix], group["longitude"][:][None, :]
                ):
                    raise PermanentFailure("Unexpected static coordinates")
                values = ec.codes_get_values(gid).reshape(nj, ni)
                values[values == ec.codes_get(gid, "missingValue")] = np.nan
                values = values[iy][:, ix].astype("f4")
                attrs = dict(
                    units=units(ec.codes_get(gid, "units")),
                    long_name=ec.codes_get(gid, "name"),
                    grib_parameter_id=int(ec.codes_get(gid, "paramId")),
                )
                create_array(
                    group,
                    name,
                    values.shape,
                    "f4",
                    (32, 32),
                    ("latitude", "longitude"),
                    data=values,
                    fill_value=float("nan"),
                    attrs=attrs,
                )
                if not np.array_equal(group[name][:], values, equal_nan=True):
                    raise PermanentFailure("Static read-back mismatch")
                seen.add(name)
            finally:
                ec.codes_release(gid)
    if seen != expected:
        raise PermanentFailure("Incomplete static fields")
    return finish_commit(
        repo,
        session,
        group,
        task,
        guard,
        manifest,
        dict(source="Copernicus CDS", variables=sorted(seen)),
    )
