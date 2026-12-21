"""Read pinned ERA5 and CAMS snapshots without silently treating unacquired data as NaN."""

from datetime import datetime, timezone
from pathlib import Path

import icechunk
import numpy as np
import zarr

from . import precision
from .regions import era5_tile_shape


class IncompleteCoverage(ValueError):
    pass


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    if parsed.microsecond:
        raise ValueError("Fractional seconds cannot identify a whole grid interval")
    return int(parsed.timestamp())


class _SnapshotReader:
    """The snapshot is fixed on opening, even while acquisition continues."""

    def __init__(self, path, *, snapshot_id=None):
        self.repository = icechunk.Repository.open(
            icechunk.local_filesystem_storage(str(Path(path)))
        )
        self.session = (
            self.repository.readonly_session(snapshot_id=snapshot_id)
            if snapshot_id
            else self.repository.readonly_session("main")
        )
        self.snapshot_id = self.session.snapshot_id
        self.group = zarr.open_group(self.session.store, mode="r", use_consolidated=False)
        self.layout = self.group.attrs["grid2100_layout_version"]
        if self.layout not in (1, precision.VERSION):
            raise ValueError("Unsupported or incomplete weather layout")


class Era5Reader(_SnapshotReader):
    def read_window(
        self, variable, start, end_exclusive, *, pressure_level=None, max_bytes=512 * 1024**2
    ):
        """Return one variable's complete hourly window, in native units.

        Missing provider values remain NaN. Unacquired time/spatial tiles cause
        an error. Request one pressure level or omit it to include all eight.
        """
        group = self.group
        fields = group.attrs["variables"]
        if variable not in fields:
            raise KeyError(variable)
        beginning = int(group["time"][0])
        first, last = timestamp(start), timestamp(end_exclusive)
        if first % 3600 or last % 3600 or last <= first:
            raise ValueError("Use increasing, whole-hour UTC interval bounds")
        t0, t1 = (first - beginning) // 3600, (last - beginning) // 3600
        if t0 < 0 or t1 > group["time"].shape[0]:
            raise IncompleteCoverage("Requested times are outside this store")
        time_slice = slice(t0, t1)
        coverage_prefix = (fields.index(variable),)
        data_selection = (time_slice,)
        coordinate = None
        if "pressure_level" in group:
            levels = group["pressure_level"][:]
            if pressure_level is None:
                level_index = slice(None)
                coordinate = levels
            else:
                matches = np.flatnonzero(levels == pressure_level)
                if len(matches) != 1:
                    raise ValueError("Pressure level not present")
                level_index = int(matches[0])
                coordinate = int(levels[level_index])
            coverage_prefix += (level_index,)
            data_selection += (level_index,)
        elif pressure_level is not None:
            raise ValueError("This is a single-level store")
        present = group["_coverage/present"][
            coverage_prefix + (time_slice, slice(None), slice(None))
        ]
        nlat, nlon = group["latitude"].shape[0], group["longitude"].shape[0]
        expected = (t1 - t0, *era5_tile_shape(nlat, nlon))
        if isinstance(coordinate, np.ndarray):
            expected = (len(coordinate), *expected)
        times = group["time"][time_slice]
        if (
            present.shape != expected
            or not np.all(present == 1)
            or not np.array_equal(times, np.arange(first, last, 3600))
        ):
            raise IncompleteCoverage("Some requested hours or spatial tiles have not been ingested")
        count = (t1 - t0) * nlat * nlon
        if isinstance(coordinate, np.ndarray):
            count *= len(coordinate)
        if count * np.dtype("f4").itemsize > max_bytes:
            raise ValueError("Requested window exceeds the reader's memory bound")
        interval = (
            variable == "fg10" or "Accumulated" in group[variable].attrs["temporal_semantics"]
        )
        return dict(
            values=group[variable][data_selection],
            precision=group[variable].attrs.get("precision"),
            time=times,
            interval_start=times - 3600 if interval else None,
            interval_end=times if interval else None,
            latitude=group["latitude"][:],
            longitude=group["longitude"][:],
            pressure_level=coordinate,
            units=group[variable].attrs["units"],
            snapshot_id=self.snapshot_id,
            temporal_semantics=group[variable].attrs["temporal_semantics"],
        )


class CamsReader(_SnapshotReader):
    def read_window(self, variable, start, end_exclusive, *, max_bytes=512 * 1024**2):
        """Return intervals starting in [start, end_exclusive), with explicit UTC bounds."""
        group = self.group
        if variable not in group.attrs["variables"]:
            raise KeyError(variable)
        step = group[variable].attrs["interval_duration_seconds"]
        first, last = timestamp(start), timestamp(end_exclusive)
        if (
            step != 900
            or not group["time"].attrs["interval_end"]
            or first % step
            or last % step
            or last <= first
        ):
            raise ValueError("Use increasing UTC bounds on 15-minute boundaries")
        origin = int(group["time"][0]) - step
        lo, hi = (first - origin) // step, (last - origin) // step
        if (
            lo < 0
            or hi > group["time"].shape[0]
            or group["_coverage/present"].shape != group["time"].shape
            or not np.all(group["_coverage/present"][lo:hi] == 1)
        ):
            raise IncompleteCoverage("CAMS intervals have not been acquired for this entire window")
        size = (
            (hi - lo)
            * group["latitude"].shape[0]
            * group["longitude"].shape[0]
            * np.dtype("f4").itemsize
        )
        if size > max_bytes:
            raise ValueError("Requested window exceeds the reader's memory bound")
        ends = group["time"][lo:hi]
        if not np.array_equal(ends, np.arange(first + step, last + step, step)):
            raise IncompleteCoverage("Unexpected CAMS time axis")
        array = group[variable]
        if self.layout == precision.VERSION:
            precision.check_cams_array(array)
            values = precision.unpack_cams(array[lo:hi])
        elif array.dtype == np.float32:
            values = array[lo:hi]
        else:
            raise ValueError("Unexpected CAMS layout 1 dtype")
        return dict(
            values=values,
            interval_start=ends - step,
            interval_end=ends,
            latitude=group["latitude"][:],
            longitude=group["longitude"][:],
            units=group[variable].attrs["units"],
            snapshot_id=self.snapshot_id,
        )
