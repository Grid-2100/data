"""Offline layout 1 -> 2 migration. Checkpoint the large CAMS store by variable."""

import asyncio
import math

import numpy as np
import zarr

from . import cams, precision
from .http import PermanentFailure
from .state import utcnow
from .storage import sync_archive
from .weather import SPECS, codec, units


def _check(ok):
    if not ok:
        raise PermanentFailure("Unexpected weather layout or migration checkpoint")


async def _times(session, array):
    return sorted({c[0] async for c in session.chunk_coordinates("/" + array.path)})


async def _verify_chunks(original, ready, fields):
    """Catch dropped chunks, even when a whole time slab went missing."""
    for name in fields:
        path = "/" + name
        expected = {c async for c in original.chunk_coordinates(path)}
        async for coord in ready.chunk_coordinates(path):
            _check(coord in expected)
            expected.remove(coord)
        _check(not expected)


def _windows(times, array):
    """Skip uninitialised time chunks. Group contiguous full spatial slabs."""
    step = array.chunks[0]
    batch = max(1, (64 << 20) // (step * math.prod(array.shape[1:]) * 4))
    i = 0
    while i < len(times):
        j = i + 1
        while j < min(i + batch, len(times)) and times[j] == times[j - 1] + 1:
            j += 1
        yield slice(times[i] * step, min(array.shape[0], (times[j - 1] + 1) * step))
        i = j


def _convert(source, target, name, kind):
    old = source[name]
    solar = kind == "cams"
    _check(old.dtype == np.float32 and np.isnan(old.fill_value))
    attrs = dict(old.attrs)
    _check("scale_factor" not in attrs and "add_offset" not in attrs)
    if solar:
        _check(attrs["units"] == "Wh m-2" and attrs["source_variable"] == cams.FIELDS[name])
        attrs.update(precision.CAMS_ATTRS)
        # Only the new private session drops the v1 array. The pinned source
        # remains readable by its original snapshot throughout and afterwards.
        del target[name]
        new = target.create_array(
            name,
            shape=old.shape,
            dtype="u1",
            chunks=old.chunks,
            dimension_names=old.metadata.dimension_names,
            compressors=codec(),
            fill_value=255,
            attributes=attrs,
        )
    else:
        _check(attrs["units"] == units(SPECS[kind][name]["units"]))
        new = target[name]
        new.attrs["precision"] = precision.ERA_PRECISION[name]
    return old, new


def migrate(repo, guard, kind):
    base = repo.lookup_branch("main")
    original = repo.readonly_session(snapshot_id=base)
    source = zarr.open_group(original.store, mode="r", use_consolidated=False)
    fields = list(cams.FIELDS if kind == "cams" else SPECS[kind])
    _check(source.attrs["variables"] == fields and "_coverage/present" in source)
    if kind == "cams":
        _check(source.attrs["version"] == cams.VERSION)
    if source.attrs["grid2100_layout_version"] == precision.VERSION:
        for name in fields:
            if kind == "cams":
                precision.check_cams_array(source[name])
                _check(
                    source[name].attrs["units"] == "Wh m-2"
                    and source[name].attrs["source_variable"] == cams.FIELDS[name]
                )
            else:
                _check(source[name].attrs["precision"] == precision.ERA_PRECISION[name])
                _check(
                    "scale_factor" not in source[name].attrs
                    and "add_offset" not in source[name].attrs
                )
        sync_archive(guard)
        return base
    _check(source.attrs["grid2100_layout_version"] == 1)
    guard.check()
    branch = f"precision-v2-{base}"
    if branch not in repo.list_branches():
        repo.create_branch(branch, base)
    session = repo.writable_session(branch)
    target = zarr.open_group(session.store, mode="r+", use_consolidated=False)
    report = target.attrs.get("precision_upgrade", dict(source_snapshot=base, fields={}))
    _check(report["source_snapshot"] == base)
    for name in fields:
        if name in report["fields"]:
            continue
        guard.check()
        old, new = _convert(source, target, name, kind)
        times = asyncio.run(_times(original, old))
        errors = {}
        count = 0
        for window in _windows(times, old):
            guard.check()
            before = old[window]
            if kind == "cams":
                after = precision.pack_cams(before)
            else:
                after = precision.round_era(name, before, errors)
                if np.array_equal(before, after, equal_nan=True):
                    count += before.size
                    continue
            new[window] = after
            if not np.array_equal(new[window], after, equal_nan=True):
                raise PermanentFailure(f"Migration read-back failed for {name}")
            count += before.size
        report["fields"][name] = dict(
            checked_values=count, **errors.get(name, {"max_abs_error": 0.0})
        )
        target.attrs.update(dict(precision_upgrade=report, grid2100_layout_version="migrating"))
        if kind == "cams":
            guard.check()
            session.commit(f"Verify packed {name} from {base}")
            sync_archive(guard)
            session = repo.writable_session(branch)
            target = zarr.open_group(session.store, mode="r+", use_consolidated=False)
        print(name, report["fields"][name], flush=True)
    if target.attrs["grid2100_layout_version"] == "migrating":
        report["completed_at"] = utcnow()
        target.attrs.update(
            dict(
                grid2100_layout_version=precision.VERSION,
                processing=precision.CAMS_PROCESSING
                if kind == "cams"
                else precision.ERA_PROCESSING,
                precision_upgrade=report,
            )
        )
        guard.check()
        session.commit("Upgrade weather precision to layout 2", metadata={"source_snapshot": base})
    sync_archive(guard)
    ready = repo.lookup_branch(branch)
    candidate = repo.readonly_session(snapshot_id=ready)
    checked = zarr.open_group(candidate.store, mode="r", use_consolidated=False)
    _check(
        checked.attrs["precision_upgrade"] == report
        and checked.attrs["grid2100_layout_version"] == precision.VERSION
    )
    for name in fields:
        if kind == "cams":
            precision.check_cams_array(checked[name])
            _check(
                checked[name].attrs["units"] == "Wh m-2"
                and checked[name].attrs["source_variable"] == cams.FIELDS[name]
            )
        else:
            _check(checked[name].attrs["precision"] == precision.ERA_PRECISION[name])
            _check(
                "scale_factor" not in checked[name].attrs
                and "add_offset" not in checked[name].attrs
            )
    asyncio.run(_verify_chunks(original, candidate, fields))
    guard.check()
    repo.reset_branch("main", ready, from_snapshot_id=base)
    sync_archive(guard)
    return ready
