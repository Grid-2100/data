"""Validate and archive only the already-downloaded CAMS Shetland pilot."""

import json
import os
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from grid2100.storage import (
        ArchiveGuard,
        atomic_json,
        file_lock,
        fsync_directory,
        load_config,
        reserve_space,
        restrict_writes,
    )

    config = load_config()
    guard = ArchiveGuard(config)
    restrict_writes([guard.fd, Path(config["state_root"])])
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["RAYON_NUM_THREADS"] = "4"
    import netCDF4
    import numpy as np
    import zarr

    from grid2100.http import digest_file
    from grid2100.state import State, utcnow
    from grid2100.weather import already_committed, create_array, finish_commit, repository

    state = State(config["state_root"])
    with file_lock(state.root / "locks/cams-pilot.lock"):
        reserve_space(state, guard, "cams-pilot", 256 * 1024**2)
        try:
            pilot = json.loads((ROOT / "docs/diagnostics/cams-pilot-2026-12-20.json").read_text())
            raw = guard.path(
                "raw/cams/solar-radiation/4.6_rev2/pilot-shetland-2025-06/provider-response.zip"
            )
            raw.parent.mkdir(parents=True, exist_ok=True)
            original = ROOT / "scratch/cams-pilot/provider-response.bin"
            evidence = json.loads(
                (ROOT / "docs/diagnostics/cams-pilot-validation-2026-12-20.json").read_text()
            )
            if not raw.exists():
                if digest_file(original) != evidence["raw_sha256"]:
                    raise ValueError("Not the pinned pilot archive")
                partial = raw.with_suffix(".part")
                shutil.copyfile(original, partial)
                with partial.open("rb") as stream:
                    os.fsync(stream.fileno())
                os.replace(partial, raw)
                fsync_directory(raw.parent)
            if digest_file(raw) != evidence["raw_sha256"]:
                raise ValueError("Native CAMS archive checksum mismatch")
            path = guard.path("standardised/cams/4.6_rev2/pilot-shetland-2025-06.icechunk")
            repo = repository(path)
            task = dict(id="cams-shetland-2025-06-v4-6-rev2", kind="cams-pilot")
            existing = already_committed(repo, task)
            if existing:
                evidence["icechunk_snapshot"] = existing[0]
                evidence["archived_at"] = existing[1]["completed_at"]
                output = guard.path("manifests/cams/pilot-shetland-2025-06.json")
                if not output.exists():
                    # A crash after commit may have preceded the original read-back.
                    reader = zarr.open_group(
                        repo.readonly_session(snapshot_id=existing[0]).store,
                        mode="r",
                        use_consolidated=False,
                    )
                    with zipfile.ZipFile(raw) as archive:
                        for name in evidence["fields"]:
                            item = reader[name]
                            with netCDF4.Dataset(
                                "pilot.nc", memory=archive.read(item.attrs["source_file"])
                            ) as source:
                                values = np.ma.filled(
                                    source[item.attrs["source_variable"]][:], np.nan
                                ).astype("f4")
                                ordered = values[:, np.argsort(source["latitude"][:])][
                                    :, :, np.argsort(source["longitude"][:])
                                ]
                                if not np.array_equal(item[:], ordered, equal_nan=True):
                                    raise ValueError(
                                        "Recovered pilot snapshot differs from pinned ZIP"
                                    )
                    atomic_json(output, evidence)
                print("CAMS pilot already committed:", existing[0])
                return
            session = repo.writable_session("main")
            group = zarr.open_group(session.store, mode="a", use_consolidated=False)
            group.attrs.update(
                dict(
                    Conventions="CF-1.10",
                    title="CAMS gridded solar radiation: Shetland June 2025 pilot",
                    version="4.6_rev2",
                    licence="CC-BY-4.0",
                    doi="10.24381/9ab61afa",
                    coverage_notice="Small validation pilot only; not the full GB archive.",
                    time_semantics="UTC end of each 15-minute integrated-energy interval",
                    power_conversion="Mean W m-2 = stored Wh m-2 * 4; no additional scale_factor is needed.",
                )
            )
            fields = {}
            details = {}
            lat = lon = times = None
            aliases = {
                "global_horizontal_irradiation": "ghi",
                "global_horizontal_clear_sky_irradiation": "ghi",
                "beam_horizontal_irradiation": "bhi",
                "beam_horizontal_clear_sky_irradiation": "bhi",
                "diffuse_horizontal_irradiation": "dhi",
                "diffuse_horizontal_clear_sky_irradiation": "dhi",
                "beam_normal_irradiation": "dni",
                "beam_normal_clear_sky_irradiation": "dni",
            }
            with zipfile.ZipFile(raw) as archive:
                files = {Path(name): archive.read(name) for name in pilot["files"]}
            for file, body in files.items():
                with netCDF4.Dataset(file.name, memory=body) as source:
                    field = next(n for n in source.variables if n in aliases)
                    v = source[field]
                    decoded = np.ma.filled(v[:], np.nan).astype("f4")
                    yy = np.asarray(source["latitude"][:], dtype="f8")
                    xx = np.asarray(source["longitude"][:], dtype="f8")
                    tt = np.asarray(source["time"][:], dtype="i8")
                    iy, ix = np.argsort(yy), np.argsort(xx)
                    values = decoded[:, iy][:, :, ix]
                    if lat is None:
                        lat, lon, times = yy[iy], xx[ix], tt
                        if len(times) != 2880 or not np.all(np.diff(times) == 900):
                            raise ValueError("Unexpected CAMS time grid")
                        for n, coord, unit in [
                            ("time", times, "seconds since 1970-01-01 00:00:00"),
                            ("latitude", lat, "degrees_north"),
                            ("longitude", lon, "degrees_east"),
                        ]:
                            attrs = dict(units=unit)
                            if n == "time":
                                attrs.update(calendar="proleptic_gregorian", interval_end=True)
                            create_array(
                                group,
                                n,
                                coord.shape,
                                coord.dtype,
                                (min(len(coord), 2880),),
                                (n,),
                                data=coord,
                                attrs=attrs,
                            )
                    elif not (
                        np.array_equal(lat, yy[iy])
                        and np.array_equal(lon, xx[ix])
                        and np.array_equal(times, tt)
                    ):
                        raise ValueError("CAMS components have different coordinates")
                    sky = "all_sky" if "observed_cloud" in file.name else "clear_sky"
                    name = f"{aliases[field]}_{sky}"
                    if ("_clear_sky_" in field) != (sky == "clear_sky") or not np.isfinite(
                        values
                    ).any():
                        raise ValueError("Unexpected CAMS pilot sky or all-missing field")
                    if (
                        v.units != "W h m-2"
                        or float(v.scale_factor) != 1.2
                        or int(v._FillValue) != 255
                    ):
                        raise ValueError("Unexpected CAMS packing/units")
                    create_array(
                        group,
                        name,
                        values.shape,
                        "f4",
                        (192, 32, 32),
                        ("time", "latitude", "longitude"),
                        data=values,
                        fill_value=float("nan"),
                        attrs=dict(
                            units="Wh m-2",
                            long_name=v.long_name,
                            source_variable=field,
                            sky_condition=sky,
                            cell_methods="time: sum (interval: 15 minutes)",
                            interval_duration_seconds=900,
                            source_dtype=str(v.dtype),
                            source_scale_factor=float(v.scale_factor),
                            source_fill_value=int(v._FillValue),
                            source_file=file.name,
                            source_file_creation_time=getattr(source, "creation_date", None),
                        ),
                    )
                    mask = ~np.isfinite(values)
                    permanent = np.all(mask, axis=0)
                    details[name] = dict(
                        shape=list(values.shape),
                        dtype="float32",
                        source_dtype=str(v.dtype),
                        source_scale_factor=float(v.scale_factor),
                        units="Wh m-2",
                        minimum=float(np.nanmin(values)),
                        maximum=float(np.nanmax(values)),
                        permanently_missing_pixels=int(permanent.sum()),
                        intermittently_missing_values=int(mask[:, ~permanent].sum()),
                    )
                    fields[name] = values
            if len(fields) != 8:
                raise ValueError("Expected all eight CAMS fields")
            closure = {}
            for sky in ["all_sky", "clear_sky"]:
                difference = fields[f"ghi_{sky}"] - fields[f"bhi_{sky}"] - fields[f"dhi_{sky}"]
                maximum = float(np.nanmax(np.abs(difference)))
                closure[sky] = dict(maximum_absolute_Wh_m2=maximum, passed=maximum <= 2.401)
                if not np.isfinite(maximum) or maximum > 2.401:
                    raise ValueError("CAMS component closure exceeded packing tolerance")
            manifest_rel = "manifests/cams/pilot-shetland-2025-06.json"
            group.create_group("_ingest")
            snapshot = finish_commit(
                repo,
                session,
                group,
                task,
                guard,
                manifest_rel,
                dict(source="CAMS ADS", request_id=pilot["request_id"]),
            )
            reader = zarr.open_group(repo.readonly_session(snapshot_id=snapshot).store, mode="r")
            for name, values in fields.items():
                if not np.array_equal(reader[name][:], values, equal_nan=True):
                    raise ValueError("CAMS Icechunk round trip failed")
            report = dict(
                request=pilot["request"],
                request_id=pilot["request_id"],
                received_at=pilot["received_at"],
                archived_at=utcnow(),
                provider_publication_time=None,
                raw_path=str(raw.relative_to(guard.root)),
                raw_sha256=digest_file(raw),
                icechunk_path=str(path.relative_to(guard.root)),
                icechunk_snapshot=snapshot,
                time_first_utc=str(np.datetime64(int(times[0]), "s")),
                time_last_utc=str(np.datetime64(int(times[-1]), "s")),
                latitude_bounds=[float(lat.min()), float(lat.max())],
                longitude_bounds=[float(lon.min()), float(lon.max())],
                fields=details,
                component_closure=closure,
                validation="All eight fields decoded once using CF scaling; complete Icechunk read-back equality passed.",
            )
            atomic_json(guard.path(manifest_rel), report)
            print(json.dumps(report, indent=2))
        finally:
            state.db.execute("DELETE FROM reservations WHERE lane='cams-pilot'")
            state.db.commit()


if __name__ == "__main__":
    main()
