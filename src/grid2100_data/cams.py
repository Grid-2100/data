"""CAMS GB radiation. One ADS ZIP and one atomic Icechunk commit per UTC month."""

import calendar
import hashlib
import json
import zipfile
from contextlib import ExitStack
from datetime import datetime, timezone

import netCDF4
import numpy as np
import zarr

from . import precision
from .http import PermanentFailure, TaskFailure, download
from .providers import retrieve
from .regions import DEFAULT, Region, region
from .state import canonical, utcnow
from .storage import atomic_json
from .weather import already_committed, create_array, finish_commit, provenance, repository

DATASET = "cams-gridded-solar-radiation"
VERSION = "4.6_rev2"
FIRST = 2005
STOP = 2026
VARIABLES = [
    "global_horizontal_irradiation",
    "direct_horizontal_irradiation",
    "diffuse_horizontal_irradiation",
    "direct_normal_irradiation",
]
SKIES = {"clear": "clear_sky", "observed_cloud": "all_sky"}
COMPONENTS = {
    "GHI": ("ghi", "global_horizontal"),
    "BHI": ("bhi", "beam_horizontal"),
    "DHI": ("dhi", "diffuse_horizontal"),
    "BNI": ("dni", "beam_normal"),
}
FIELDS = {
    f"{alias}_{sky}": f"{stem}{'_clear_sky' if sky == 'clear_sky' else ''}_irradiation"
    for alias, stem in COMPONENTS.values()
    for sky in SKIES.values()
}
STEP = 900
CHUNKS = (192, 32, 32)


def month_start(year, month):
    return int(datetime(year, month, 1, tzinfo=timezone.utc).timestamp())


def store(crop):
    return f"standardised/cams/{VERSION}/{crop.name}.icechunk"


def selection(year, month, crop=DEFAULT):
    return dict(
        variable=VARIABLES,
        sky_type=list(SKIES),
        version=[VERSION],
        year=[str(year)],
        month=[f"{month:02d}"],
        area=crop.area("cams"),
    )


def seed_cams(state, config=None):
    crop = region(config or {})
    months = [(year, month) for year in range(FIRST, STOP) for month in range(1, 13)]
    # Compare against the Shetland pilot, then exercise the earliest and leap-year data.
    order = list(dict.fromkeys([(2025, 6), (2005, 1), (2024, 2), *reversed(months)]))
    for index, (year, month) in enumerate(order):
        state.add(
            "cams", "ads", index, dict(selection(year, month, crop), region=crop.descriptor())
        )
    return state.counts("cams")


def raw_path(request, crop, tile=None):
    folder = crop.name if tile is None else f"{crop.name}/tiles/{tile}"
    return f"raw/cams/solar-radiation/{VERSION}/{folder}/{request['year'][0]}/{request['month'][0]}.zip"


def require(condition, message):
    if not condition:
        raise PermanentFailure(message)


def interval_ends(year, month):
    start = month_start(year, month)
    count = calendar.monthrange(year, month)[1] * 96
    return start + np.arange(1, count + 1, dtype="i8") * STEP


def check_field(source, name, expected, axes):
    """Validate identity, packing and every coordinate before reading data."""
    lat, lon = axes
    field = FIELDS[name]
    require(
        set(source.variables) == {field, "latitude", "longitude", "time"},
        "Unexpected CAMS variable or sky",
    )
    v = source[field]
    require(
        v.dimensions == ("time", "latitude", "longitude")
        and v.shape == (len(expected), len(lat), len(lon)),
        "Unexpected CAMS dimensions",
    )
    require(
        v.dtype == np.dtype("u1")
        and v.units == "W h m-2"
        and int(v._FillValue) == precision.CAMS_FILL
        and np.isclose(float(v.scale_factor), precision.CAMS_SCALE)
        and getattr(v, "add_offset", 0) == 0
        and np.array_equal(v.valid_range, precision.CAMS_RANGE),
        "Unexpected CAMS units or packing",
    )
    time = source["time"]
    require(
        time.units in ("seconds since 1970-01-01 00:00:0.0", "seconds since 1970-01-01 00:00:00")
        and time.calendar in ("gregorian", "standard", "proleptic_gregorian")
        and time.timezone == "UTC"
        and time.dimensions == ("time",)
        and np.array_equal(time[:].filled(np.nan), expected),
        "Unexpected CAMS UTC interval ends",
    )

    def orientation(axis, units, coords):
        coord = source[axis]
        require(coord.dimensions == (axis,) and coord.units == units, "Unexpected CAMS axis")
        values = coord[:].filled(np.nan)
        for stride in (1, -1):
            if np.allclose(values[::stride], coords, rtol=0, atol=5e-6):
                return slice(None, None, stride)
        raise PermanentFailure("Unexpected CAMS field coordinates")

    iy = orientation("latitude", "degrees_north", lat)
    ix = orientation("longitude", "degrees_east", lon)
    return v, iy, ix


def checked_members(archive):
    members = archive.infolist()
    require(
        len(members) == len(set(archive.namelist())) == len(FIELDS)
        and sum(m.file_size for m in members) <= 512 * 1024**2,
        "Invalid CAMS ZIP member count or size",
    )
    for item in members:
        require(
            0 < item.file_size <= 96 * 1024**2
            and "/" not in item.filename
            and "\\" not in item.filename,
            "Invalid CAMS ZIP member",
        )
    return members


def check_zip(path):
    with zipfile.ZipFile(path) as archive:
        checked_members(archive)
        require(archive.testzip() is None, "Corrupt CAMS ZIP member")


def open_month(stack, path, year, month, expected, axes):
    archive = stack.enter_context(zipfile.ZipFile(path))
    fields = {}
    metadata = {}
    for item in checked_members(archive):
        matches = [
            f"{alias}_{sky}"
            for code, (alias, _) in COMPONENTS.items()
            for kind, sky in SKIES.items()
            if item.filename.startswith(f"v{VERSION}_{code}_{kind}_{year}_{month:02d}.")
            and item.filename.endswith(".nc")
        ]
        require(len(matches) == 1 and matches[0] not in fields, "Wrong or duplicate CAMS component")
        name = matches[0]
        # ZipFile.read checks CRC. Never extract provider-selected paths.
        source = stack.enter_context(netCDF4.Dataset(item.filename, memory=archive.read(item)))
        fields[name] = check_field(source, name, expected, axes)
        metadata[name] = dict(
            file=item.filename,
            source=getattr(source, "source", None),
            creation_date=getattr(source, "creation_date", None),
            source_variable=FIELDS[name],
            scale_factor=float(fields[name][0].scale_factor),
            fill=precision.CAMS_FILL,
            valid_range=precision.CAMS_RANGE,
        )
    return fields, metadata


def check_stored_field(array, name):
    precision.check_cams_array(array)
    require(
        array.attrs.get("units") == "Wh m-2" and array.attrs.get("source_variable") == FIELDS[name],
        "Existing CAMS field definition differs",
    )


def layout(group, crop):
    lat, lon = crop.axes("cams")
    times = np.arange(month_start(FIRST, 1) + STEP, month_start(STOP, 1) + STEP, STEP, dtype="i8")
    shape = (len(times), len(lat), len(lon))
    if "grid2100_layout_version" in group.attrs:
        require(
            group.attrs["grid2100_layout_version"] == precision.VERSION
            and group.attrs["version"] == VERSION
            and set(group.attrs["variables"]) == set(FIELDS)
            and np.array_equal(group["time"][:], times)
            and np.array_equal(group["latitude"][:], lat)
            and np.array_equal(group["longitude"][:], lon)
            and group["_coverage/present"].shape == times.shape,
            "Existing CAMS coordinates or version differ",
        )
        for name in FIELDS:
            v = group[name]
            check_stored_field(v, name)
            require(
                v.shape == shape and v.chunks == CHUNKS,
                "Existing CAMS field layout differs",
            )
        return
    group.attrs.update(
        dict(
            grid2100_layout_version=precision.VERSION,
            Conventions="CF-1.10",
            title=f"CAMS {crop.name} gridded solar radiation",
            region=crop.descriptor(),
            provenance=provenance("cams-gridded-solar-gb"),
            version=VERSION,
            variables=list(FIELDS),
            source="Copernicus Atmosphere Monitoring Service via ADS",
            doi="10.24381/9ab61afa",
            licence="CC-BY-4.0",
            processing=precision.CAMS_PROCESSING,
            time_semantics="UTC end of 900-second interval. Multiply Wh m-2 by 4 for interval mean W m-2.",
            coverage_notice="Read _coverage/present before analysis. Provider gaps and masked points decode to NaN.",
        )
    )
    for name, values, unit in [
        ("time", times, "seconds since 1970-01-01 00:00:00"),
        ("latitude", lat, "degrees_north"),
        ("longitude", lon, "degrees_east"),
    ]:
        attrs = dict(units=unit, standard_name=name)
        if name == "time":
            attrs.update(
                calendar="proleptic_gregorian", interval_end=True, interval_duration_seconds=STEP
            )
        create_array(
            group,
            name,
            values.shape,
            values.dtype,
            (min(len(values), 35040),),
            (name,),
            data=values,
            attrs=attrs,
        )
    for name, field in FIELDS.items():
        create_array(
            group,
            name,
            shape,
            "u1",
            CHUNKS,
            ("time", "latitude", "longitude"),
            fill_value=precision.CAMS_FILL,
            attrs=dict(
                **precision.CAMS_ATTRS,
                units="Wh m-2",
                source_variable=field,
                cell_methods="time: sum (interval: 15 minutes)",
                interval_duration_seconds=STEP,
                sky_condition=name.split("_", 1)[1],
            ),
        )
    group.create_group("_ingest")
    create_array(
        group.create_group("_coverage"),
        "present",
        times.shape,
        "u1",
        (2976,),
        ("time",),
        fill_value=0,
        attrs=dict(description="1 when all eight components have been ingested"),
    )


def mosaic(stack, parts, year, month, expected, lat, lon):
    """Validate a native-grid partition before exposing any of its data."""
    used = np.zeros((len(lat), len(lon)), bool)
    tiles = []
    metadata = {n: dict(sources=[]) for n in FIELDS}
    for path, area in parts:
        axes = Region("tile", tuple(area)).axes("cams")
        spans = []
        for target, axis in zip((lat, lon), axes, strict=True):
            start = int(np.searchsorted(target, axis[0]))
            span = slice(start, start + len(axis))
            require(np.array_equal(target[span], axis), "CAMS source outside target")
            spans.append(span)
        ys, xs = spans
        require(not used[ys, xs].any(), "Overlapping CAMS sources")
        used[ys, xs] = True
        fields, meta = open_month(stack, path, year, month, expected, axes)
        tiles.append((ys, xs, fields))
        for name in FIELDS:
            metadata[name]["sources"].append(dict(area=area, **meta[name]))
    require(used.all(), "Incomplete CAMS spatial coverage")
    return tiles, metadata


def ingest_month(parts, guard, task, manifest, receipt, heartbeat, crop, expected_snapshot=None):
    lat, lon = crop.axes("cams")
    req = task["payload"]
    year, month = int(req["year"][0]), int(req["month"][0])
    expected = interval_ends(year, month)
    start = (month_start(year, month) - month_start(FIRST, 1)) // STEP
    window = slice(start, start + len(expected))
    repo = repository(guard.path(store(crop)))
    previous = already_committed(repo, task, guard)
    if expected_snapshot:
        require(
            previous and previous[0] == expected_snapshot, "CAMS manifest has no matching snapshot"
        )
    if previous:
        snapshot, marker = previous
        require(marker["source_sha256"] == receipt["sha256"], "Committed CAMS source has changed")
        pinned = zarr.open_group(
            repo.readonly_session(snapshot_id=snapshot).store, mode="r", use_consolidated=False
        )
        require(
            marker["manifest"] == manifest and marker == dict(pinned["_ingest"][task["id"]].attrs),
            "CAMS ingestion marker differs from pinned snapshot",
        )
        require(
            pinned.attrs["grid2100_layout_version"]
            == marker["validation"].get("layout_version", 1),
            "CAMS validation differs from pinned layout",
        )
        return snapshot, marker["validation"]
    session = repo.writable_session("main")
    group = zarr.open_group(session.store, mode="a", use_consolidated=False)
    layout(group, crop)
    present = group["_coverage/present"]
    require(not np.any(present[window]), "CAMS month already ingested by another task")
    counts = {n: np.zeros((len(lat), len(lon)), dtype="i4") for n in FIELDS}
    missing_intervals = {n: 0 for n in FIELDS}
    closure = {s: dict(max_abs_wh_m2=0.0, count=0) for s in SKIES.values()}
    with ExitStack() as stack:
        tiles, meta = mosaic(stack, parts, year, month, expected, lat, lon)
        i = 0
        while i < len(expected):
            guard.check()
            end = min(len(expected), i + CHUNKS[0] - (start + i) % CHUNKS[0])
            target = slice(start + i, start + end)
            slabs = {}
            for name in FIELDS:
                values = np.empty((end - i, len(lat), len(lon)), dtype="f4")
                for ys, xs, fields in tiles:
                    v, iy, ix = fields[name]
                    values[:, ys, xs] = np.ma.filled(v[i:end], np.nan)[:, iy, ix]
                counts[name] += np.isfinite(values).sum(axis=0, dtype="i4")
                missing_intervals[name] += int((~np.isfinite(values).any(axis=(1, 2))).sum())
                slabs[name] = values
                group[name][target] = precision.pack_cams(values)
                require(
                    np.array_equal(
                        precision.unpack_cams(group[name][target]), values, equal_nan=True
                    ),
                    "CAMS read-back mismatch",
                )
            for sky, result in closure.items():
                diff = np.abs(slabs["ghi_" + sky] - slabs["bhi_" + sky] - slabs["dhi_" + sky])
                valid = np.isfinite(diff)
                if valid.any():
                    result["count"] += int(valid.sum())
                    result["max_abs_wh_m2"] = max(result["max_abs_wh_m2"], float(diff[valid].max()))
            i = end
            heartbeat({"intervals_checked": end, "month": f"{year}-{month:02d}"})
    for name, count in counts.items():
        if not count.any():
            raise TaskFailure("Entire CAMS field is missing")
        meta[name].update(
            valid_values=int(count.sum()),
            pixels_missing_entire_month=int((count == 0).sum()),
            intermittent_missing_values=int((len(expected) - count[count > 0]).sum()),
            intervals_with_no_data=missing_intervals[name],
        )
    for result in closure.values():
        require(
            result["count"] > 0 and result["max_abs_wh_m2"] <= 2.401,
            "CAMS horizontal component closure failed",
        )
    validation = dict(
        fields=meta,
        closure=closure,
        interval_count=len(expected),
        first_interval_end_epoch=int(expected[0]),
        last_interval_end_epoch=int(expected[-1]),
        readback="Exact float32 values and masks after unpacking all eight fields",
        layout_version=precision.VERSION,
    )
    present[window] = 1
    snapshot = finish_commit(
        session,
        group,
        task,
        guard,
        manifest,
        dict(
            time_indices=[window.start, window.stop],
            validation=validation,
            source_sha256=receipt["sha256"],
        ),
    )
    return snapshot, validation


def source_parts(inputs, req, guard):
    """Read only complete, checksum-verified ZIPs for the same product and month."""
    parts = []
    sources = []
    for src in inputs:
        record = json.loads(guard.path(src["result"]["manifest"]).read_text())
        original = record["request"]
        require(
            src["kind"] in ("ads", "ads_tile")
            and record["task_id"] == src["id"]
            and record["dataset"] == DATASET
            and dict(original, area=req["area"]) == req
            and original == {k: v for k, v in src["payload"].items() if k != "region"},
            "CAMS source selection mismatch",
        )
        path = guard.path(record["source_path"])
        receipt = download(
            None,
            path,
            guard=guard,
            source_id=src["kind"] + ":" + src["id"],
            max_bytes=512 * 1024**2,
            sha256=record["receipt"]["sha256"],
        )
        require(receipt == record["receipt"], "CAMS source receipt mismatch")
        sources.append(
            dict(
                task_id=src["id"],
                manifest=src["result"]["manifest"],
                source_path=record["source_path"],
                request=original,
                receipt=receipt,
                request_id=record["request_id"],
            )
        )
        parts.append((path, original["area"]))
    return parts, sources


def acquire_cams(task, state, guard, config, heartbeat):
    crop = region(config)
    req = {k: v for k, v in task["payload"].items() if k != "region"}
    year, month = int(req["year"][0]), int(req["month"][0])
    tile = task["kind"] == "ads_tile"
    target = Region("tile", tuple(req["area"])) if tile else crop
    require(
        FIRST <= year < STOP and 1 <= month <= 12 and req == selection(year, month, target),
        "Unexpected ADS selection",
    )
    if tile:
        n, w, s, e = crop.area("cams")
        tn, tw, ts, te = req["area"]
        require(s <= ts < tn <= n and w <= tw < te <= e, "CAMS tile outside selected crop")
    manifest = f"manifests/cams/{crop.name}/{task['id']}.json"
    output = guard.path(manifest)
    prior = None
    if output.exists():
        prior = json.loads(output.read_text())
        require(
            isinstance(prior, dict) and prior.get("task_id") == task["id"],
            "Invalid prior CAMS manifest",
        )
        if not tile:
            require(
                prior.get("icechunk_snapshot") and prior.get("icechunk_path") == store(crop),
                "Invalid prior CAMS snapshot",
            )
    record = dict(
        task_id=task["id"],
        provider="CAMS / Copernicus ADS",
        dataset=DATASET,
        region=crop.descriptor(),
        version=VERSION,
        provenance=provenance("cams-gridded-solar-gb"),
        provider_publication_time=None,
        forecast_reference_time=None,
        licence="CC-BY-4.0",
        doi="10.24381/9ab61afa",
    )
    inputs = state.inputs(task["id"])
    if inputs:
        require(not tile, "Nested CAMS tile dependencies")
        parts, sources = source_parts(inputs, req, guard)
        record.update(selection=req, sources=sources)
        receipt = dict(sha256=hashlib.sha256(canonical(sources).encode()).hexdigest(), bytes=0)
    else:
        relative = raw_path(req, crop, task["id"] if tile else None)
        path = guard.path(relative)
        receipt, job = retrieve(
            task,
            state,
            guard,
            config,
            heartbeat,
            DATASET,
            req,
            path,
            512 * 1024**2,
            validate=check_zip,
        )
        record.update(request=req, request_id=job, source_path=relative, receipt=receipt)
        parts = [(path, req["area"])]
    result = dict(bytes=receipt["bytes"], manifest=manifest)
    if tile:
        record.update(
            layout_version=1,
            validation="ZIP members and CRC checked. Grid and fields validated on assembly.",
        )
    else:
        record.update(icechunk_path=store(crop))
        snapshot, validation = ingest_month(
            parts,
            guard,
            task,
            manifest,
            receipt,
            heartbeat,
            crop,
            prior["icechunk_snapshot"] if prior else None,
        )
        # Layout 1 predates the version field in the ingestion marker.
        record.update(
            icechunk_snapshot=snapshot,
            validation=validation,
            layout_version=validation.get("layout_version", 1),
        )
        result.update(icechunk_snapshot=snapshot)
    if prior is None:
        atomic_json(output, dict(record, completed_at=utcnow()))
    else:
        require(
            all(k in prior and prior[k] == v for k, v in record.items()),
            "Prior CAMS manifest differs",
        )
    return result
