"""CF-described regional ERA5 Icechunk stores; one writer per store."""

import json
from datetime import datetime, timezone
from pathlib import Path

import eccodes as ec
import icechunk
import numpy as np
import zarr
from zarr.codecs import BloscCodec

from . import RESOURCES, precision
from .http import PermanentFailure, TaskFailure
from .provenance import verify_manifest
from .regions import ERA5_TILE, era5_tile_shape, era5_tiles, region
from .state import utcnow
from .storage import sync_archive

CATALOGUE = json.loads((RESOURCES / "catalogue/datasets.json").read_text())["records"]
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
CHUNK_HOURS = 168
LEVELS = [1000, 975, 950, 925, 900, 850, 700, 500]
SHORT_NAMES = dict(t2m="2t", d2m="2d", u10="10u", v10="10v", u100="100u", v100="100v", fg10="10fg")
SPECS = {}
for kind, dataset, aliases in [
    ("single", "era5-single-levels-region", SL_ALIASES),
    ("pressure", "era5-pressure-levels-region", PL_ALIASES),
]:
    variables = next(r["variables"] for r in CATALOGUE if r["id"] == dataset)
    by_short_name = {v["grib_short_name"]: v for v in variables}
    if len(variables) != len(aliases) or len(by_short_name) != len(aliases):
        raise ValueError(f"Unexpected {kind} ERA5 catalogue fields")
    SPECS[kind] = {
        alias: dict(by_short_name[SHORT_NAMES.get(alias, alias)], alias=alias) for alias in aliases
    }


def provenance(dataset):
    record = next(r for r in CATALOGUE if r["id"] == dataset)
    return dict(
        catalogue_id=dataset,
        version=record["version"],
        licence=record["licence"],
        sources=record["sources"],
        source_cooperative="review_required_before_publication",
    )


def era5_provenance(kind):
    return provenance("era5-static-region" if kind == "static" else f"era5-{kind}-levels-region")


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
    start = epoch(config["era5"]["start"])
    end = epoch(config["era5"]["allocated_end_exclusive"])
    if start % 3600 or end % 3600 or end <= start:
        raise PermanentFailure("Invalid ERA5 time bounds")
    n = (end - start) // 3600
    lat, lon = region(config).axes("era5")
    fields = list(SPECS[kind])
    prefix = (len(fields), len(LEVELS)) if kind == "pressure" else (len(fields),)
    coverage_shape = (*prefix, n, *era5_tile_shape(len(lat), len(lon)))
    if "grid2100_layout_version" in group.attrs:
        # The integer offsets used for both values and coverage must refer to
        # the exact same axes on every restart, including after config changes.
        if (
            group.attrs["grid2100_layout_version"] != precision.VERSION
            or group.attrs["variables"] != fields
            or group["_coverage"].attrs["variable_names"] != fields
            or group["_coverage"].attrs.get("latitude_tile_width") != ERA5_TILE
            or group["_coverage"].attrs.get("longitude_tile_width") != ERA5_TILE
            or group["_coverage/present"].shape != coverage_shape
            or group["_provenance"].attrs["variable_names"] != fields
            or group["time"].shape != (n,)
            or not np.array_equal(group["time"][:], np.arange(start, end, 3600))
            or not np.array_equal(group["latitude"][:], lat)
            or not np.array_equal(group["longitude"][:], lon)
            or ("pressure_level" in group) != (kind == "pressure")
            or (kind == "pressure" and not np.array_equal(group["pressure_level"][:], LEVELS))
        ):
            raise PermanentFailure(
                "ERA5 store layout, axes or field order differ from configuration"
            )
        return
    group.attrs.update(
        dict(
            grid2100_layout_version=precision.VERSION,
            region=region(config).descriptor(),
            Conventions="CF-1.10",
            provenance=era5_provenance(kind),
            title=f"Grid 2100 ERA5 {kind} levels",
            source="ECMWF ERA5 via CDS and official ARCO; see each ingestion manifest",
            licence="CC-BY-4.0",
            attribution="Generated using Copernicus Climate Change Service information (ERA5).",
            processing=precision.ERA_PROCESSING,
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
    chunks = (CHUNK_HOURS, ERA5_TILE, ERA5_TILE)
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
        chunks = (CHUNK_HOURS, 1, ERA5_TILE, ERA5_TILE)
        pdims += ("pressure_level",)
    for name, spec in SPECS[kind].items():
        attrs = dict(
            long_name=spec["name"].replace("_", " "),
            units=units(spec["units"]),
            cds_variable=spec["name"],
            precision=precision.ERA_PRECISION[name],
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
            latitude_tile_width=ERA5_TILE,
            longitude_tile_width=ERA5_TILE,
        )
    )
    create_array(
        cover,
        "present",
        coverage_shape,
        "u1",
        (1,) * len(prefix) + (CHUNK_HOURS, 1, 1),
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
        (1,) * len(prefix) + (CHUNK_HOURS,),
        pdims + ("time",),
        fill_value=0,
    )
    create_array(
        provenance,
        "forecast_reference_time",
        prefix + (n,),
        "i8",
        (1,) * len(prefix) + (CHUNK_HOURS,),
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
            (1,) * len(prefix) + (CHUNK_HOURS,),
            pdims + ("time",),
            fill_value=-32768,
            attrs=dict(units="h"),
        )
    group.create_group("_ingest")


def finish_commit(session, group, task, guard, manifest, metadata):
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
    sync_archive(guard)
    return snapshot


def already_committed(repo, task, guard):
    session = repo.readonly_session("main")
    try:
        group = zarr.open_group(session.store, mode="r", use_consolidated=False)
    except zarr.errors.GroupNotFoundError:
        return None
    if "_ingest" in group and task["id"] in group["_ingest"]:
        marker = dict(group["_ingest"][task["id"]].attrs)
        # A retry of an older task must not relabel a later snapshot as its own.
        for snapshot in repo.ancestry(snapshot_id=session.snapshot_id):
            if snapshot.metadata.get("task_id") == task["id"]:
                # The writer may have stopped between commit and syncfs.
                sync_archive(guard)
                return snapshot.id, marker
        raise PermanentFailure("Icechunk ingestion marker has no matching commit")
    return None


def verify_ingest(repo, task, guard, manifest):
    existing = already_committed(repo, task, guard)
    snapshot, marker = existing or (None, None)
    return snapshot, verify_manifest(guard, manifest, task, marker)


def check_window(group, start, count):
    t0 = (start - int(group["time"][0])) // 3600
    if start % 3600 or count < 1 or t0 < 0 or t0 + count > group["time"].shape[0]:
        raise PermanentFailure("Ingestion outside ERA5 store time axis")
    return t0, t0 + count


def check_era_field(array, name, kind):
    precision.check_decoded(array)
    spec = SPECS[kind][name]
    attrs = array.attrs
    if (
        attrs.get("precision") != precision.ERA_PRECISION[name]
        or attrs["grib_parameter_id"] != spec["grib_parameter_id"]
        or attrs["units"] != units(spec["units"])
        or attrs["cds_variable"] != spec["name"]
    ):
        raise PermanentFailure("ERA5 variable definition changed")


def check_unwritten(group, name, kind, selection):
    check_era_field(group[name], name, kind)
    if np.any(group["_coverage/present"][selection]):
        raise PermanentFailure("Refusing to overwrite previously ingested ERA5 values")


def time_blocks(start, length):
    """Each output chunk is written at most once for the incoming time window."""
    offset = 0
    while offset < length:
        stop = min(length, offset + CHUNK_HOURS - (start + offset) % CHUNK_HOURS)
        yield offset, stop
        offset = stop


def write_era(array, selection, name, values, errors):
    rounded = precision.round_era(name, values, errors)
    array[selection] = rounded
    if not np.array_equal(array[selection], rounded, equal_nan=True):
        raise PermanentFailure("Icechunk ERA5 read-back mismatch")


def ingest_arco(task, buffer, start_time, latitude_slice, longitude_slice, guard, config, manifest):
    path = guard.path(f"standardised/era5/{region(config).name}/single-levels.icechunk")
    repo = repository(path)
    snapshot, digest = verify_ingest(repo, task, guard, manifest)
    if snapshot:
        return snapshot
    session = repo.writable_session("main")
    group = zarr.open_group(session.store, mode="a", use_consolidated=False)
    ensure_weather(group, "single", config)
    name = task["payload"]["variable"]
    i = list(SPECS["single"]).index(name)
    t0, t1 = check_window(group, start_time, len(buffer))
    for axis, span, size in (
        (1, latitude_slice, group["latitude"].shape[0]),
        (2, longitude_slice, group["longitude"].shape[0]),
    ):
        if (
            [span.start, span.stop] not in era5_tiles(size)
            or span.step not in (None, 1)
            or buffer.shape[axis] != span.stop - span.start
        ):
            raise PermanentFailure("Incomplete or misaligned ARCO spatial tile")
    yt, xt = latitude_slice.start // ERA5_TILE, longitude_slice.start // ERA5_TILE
    check_unwritten(group, name, "single", (i, slice(t0, t1), yt, xt))
    errors = {}
    array = group[name]
    for a, b in time_blocks(t0, len(buffer)):
        guard.check()
        selection = (slice(t0 + a, t0 + b), latitude_slice, longitude_slice)
        write_era(array, selection, name, buffer[a:b], errors)
    group["_coverage/present"][i, t0:t1, yt, xt] = 1
    return finish_commit(
        session,
        group,
        task,
        guard,
        manifest,
        dict(
            source_digest=digest,
            source="ECMWF ARCO",
            precision_errors=errors,
            variable=name,
            time_indices=[t0, t1],
            latitude_indices=[latitude_slice.start, latitude_slice.stop],
            longitude_indices=[longitude_slice.start, longitude_slice.stop],
            provider_expver="not_reported",
        ),
    )


def grib_values(gid, nj, ni):
    """ecCodes' numeric missingValue can also be a real value (e.g. z=9999)."""
    values = ec.codes_get_values(gid).reshape(nj, ni)
    if ec.codes_get(gid, "bitmapPresent"):
        present = ec.codes_get_array(gid, "bitmap").reshape(nj, ni)
        values[present == 0] = np.nan
    if np.isinf(values).any() or np.isnan(values).sum() != ec.codes_get(gid, "numberOfMissing"):
        raise PermanentFailure("Invalid GRIB values or inconsistent missing bitmap")
    return values


def grib_selection(gid, latitude, longitude):
    """Accept an exact grid or a validated superset when reusing native GRIB."""
    nj, ni = int(ec.codes_get(gid, "Nj")), int(ec.codes_get(gid, "Ni"))
    lat = ec.codes_get_array(gid, "latitudes").reshape(nj, ni)
    lon = (ec.codes_get_array(gid, "longitudes").reshape(nj, ni) + 180) % 360 - 180
    if not np.all(lat == lat[:, :1]) or not np.all(lon == lon[:1, :]):
        raise PermanentFailure("Expected rectangular GRIB coordinates")

    def select(axis, expected):
        indices = np.flatnonzero((axis >= expected[0]) & (axis <= expected[-1]))
        indices = indices[np.argsort(axis[indices])]
        if not np.array_equal(axis[indices], expected):
            raise PermanentFailure("GRIB does not contain the expected grid")
        return indices

    return nj, ni, select(lat[:, 0], latitude), select(lon[0], longitude)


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
    expected_lat, expected_lon = region(config).axes("era5")
    shape = (len(names), len(levels), nt, len(expected_lat), len(expected_lon))
    data = np.memmap(stage / "decoded.float32", dtype="f4", mode="w+", shape=shape)
    seen = np.zeros(shape[:3], dtype=bool)
    versions = np.zeros(shape[:3], dtype="u1")
    refs = np.full(shape[:3], np.iinfo(np.int64).min, dtype="i8")
    starts = np.full(shape[:3], -32768, dtype="i2")
    ends = starts.copy()
    param_map = {specs[name]["grib_parameter_id"]: name for name in names}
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
                level_type = ec.codes_get(gid, "typeOfLevel")
                raw_level = int(ec.codes_get(gid, "level"))
                if kind == "pressure":
                    valid_level = level_type == "isobaricInhPa"
                elif name.startswith(("stl", "swvl")):
                    valid_level = (
                        level_type == "depthBelowLandLayer"
                        and raw_level == (0, 7, 28, 100)[int(name[-1]) - 1]
                    )
                else:
                    valid_level = level_type == "surface" and raw_level == 0
                if not valid_level or level not in levels:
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
                nj, ni, iy, ix = grib_selection(gid, expected_lat, expected_lon)
                values = grib_values(gid, nj, ni)
                data[vi, li, ti] = values[np.ix_(iy, ix)].astype("f4")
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
                step = "accum" if "Accumulated" in specs[name]["temporal_semantics"] else "instant"
                if name == "fg10":
                    step = "max"
                if (
                    ec.codes_get(gid, "stepType") != step
                    or ends[vi, li, ti] - starts[vi, li, ti] != int(step != "instant")
                    or int(refs[vi, li, ti]) + int(ends[vi, li, ti]) * 3600 != valid
                ):
                    raise PermanentFailure("Unexpected GRIB interval or reference time")
                messages += 1
            finally:
                ec.codes_release(gid)
    if not seen.all():
        raise TaskFailure(
            f"Incomplete GRIB response: {messages} messages; expected {int(seen.size)}"
        )
    data.flush()
    return data, dict(
        expver=versions, forecast_reference_time=refs, start_step_hours=starts, end_step_hours=ends
    )


def ingest_grib(task, path, guard, config, manifest):
    kind = task["payload"]["product"]
    store = guard.path(f"standardised/era5/{region(config).name}/{kind}-levels.icechunk")
    repo = repository(store)
    snapshot, digest = verify_ingest(repo, task, guard, manifest)
    if snapshot:
        return snapshot
    data, provenance = decode_grib(path, task, guard, config)
    session = repo.writable_session("main")
    group = zarr.open_group(session.store, mode="a", use_consolidated=False)
    ensure_weather(group, kind, config)
    nt = data.shape[2]
    t0, t1 = check_window(group, epoch(task["payload"]["start"]), nt)
    errors = {}
    for local, name in enumerate(task["payload"]["variables"]):
        array = group[name]
        index = list(SPECS[kind]).index(name)
        levels = (slice(None),) if kind == "pressure" else ()
        check_unwritten(group, name, kind, (index,) + levels + (slice(t0, t1),))
        for level in range(data.shape[1]):
            for a, b in time_blocks(t0, nt):
                guard.check()
                selection = (slice(t0 + a, t0 + b),)
                if kind == "pressure":
                    selection += (level,)
                write_era(array, selection, name, data[local, level, a:b], errors)
            prefix = (index, level) if kind == "pressure" else (index,)
            group["_coverage/present"][prefix + (slice(t0, t1), slice(None), slice(None))] = 1
            for key, values in provenance.items():
                group[f"_provenance/{key}"][prefix + (slice(t0, t1),)] = values[local, level]
    snapshot = finish_commit(
        session,
        group,
        task,
        guard,
        manifest,
        dict(
            source_digest=digest,
            source="Copernicus CDS",
            precision_errors=errors,
            variables=task["payload"]["variables"],
            time_indices=[t0, t1],
            expver_values=np.unique(provenance["expver"]).tolist(),
        ),
    )
    del data
    return snapshot


def ingest_static(task, path, guard, config, manifest):
    repo = repository(guard.path(f"standardised/era5/{region(config).name}/static.icechunk"))
    snapshot, digest = verify_ingest(repo, task, guard, manifest)
    if snapshot:
        return snapshot
    session = repo.writable_session("main")
    group = zarr.open_group(session.store, mode="a", use_consolidated=False)
    if "grid2100_layout_version" in group.attrs:
        raise PermanentFailure("Refusing to overwrite an existing static store")
    group.attrs.update(
        dict(
            grid2100_layout_version=1,
            region=region(config).descriptor(),
            provenance=era5_provenance("static"),
            title="ERA5 static geographical fields",
            Conventions="CF-1.10",
            licence="CC-BY-4.0",
            source="Copernicus CDS",
            reference_time=task["payload"]["start"],
        )
    )
    expected_lat, expected_lon = region(config).axes("era5")
    for name, values, unit in [
        ("latitude", expected_lat, "degrees_north"),
        ("longitude", expected_lon, "degrees_east"),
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
    expected = {
        "z": (129, "m**2 s**-2"),
        "lsm": (172, "(0 - 1)"),
        "slt": (43, "(Code table 4.213)"),
        "tvh": (30, "(Code table 4.234)"),
        "tvl": (29, "(Code table 4.234)"),
        "cvh": (28, "(0 - 1)"),
        "cvl": (27, "(0 - 1)"),
        "sdor": (160, "m"),
    }
    valid = datetime.fromtimestamp(epoch(task["payload"]["start"]), timezone.utc)
    seen = set()
    with Path(path).open("rb") as stream:
        while (gid := ec.codes_grib_new_from_file(stream)) is not None:
            try:
                guard.check()
                name = ec.codes_get(gid, "shortName")
                if (
                    name not in expected
                    or name in seen
                    or (ec.codes_get(gid, "paramId"), ec.codes_get(gid, "units")) != expected[name]
                    or ec.codes_get(gid, "typeOfLevel") != "surface"
                    or ec.codes_get(gid, "level") != 0
                    or ec.codes_get(gid, "validityDate") != int(valid.strftime("%Y%m%d"))
                    or ec.codes_get(gid, "validityTime") != int(valid.strftime("%H%M"))
                    or ec.codes_get(gid, "stepType") != "instant"
                ):
                    raise PermanentFailure("Unexpected static GRIB field")
                nj, ni, iy, ix = grib_selection(gid, expected_lat, expected_lon)
                values = grib_values(gid, nj, ni)
                values = values[np.ix_(iy, ix)].astype("f4")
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
                    (ERA5_TILE, ERA5_TILE),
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
    if seen != set(expected):
        raise PermanentFailure("Incomplete static fields")
    return finish_commit(
        session,
        group,
        task,
        guard,
        manifest,
        dict(source_digest=digest, source="Copernicus CDS", variables=sorted(seen)),
    )
