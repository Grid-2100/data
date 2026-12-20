"""Read pinned ERA5 snapshots without silently treating unacquired data as NaN."""

from datetime import datetime, timezone
from pathlib import Path

import icechunk
import numpy as np
import zarr


class IncompleteCoverage(ValueError):
    pass


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


class Era5Reader:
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
        if not np.all(present == 1):
            raise IncompleteCoverage("Some requested hours or spatial tiles have not been ingested")
        count = (t1 - t0) * group["latitude"].shape[0] * group["longitude"].shape[0]
        if isinstance(coordinate, np.ndarray):
            count *= len(coordinate)
        if count * np.dtype("f4").itemsize > max_bytes:
            raise ValueError("Requested window exceeds the reader's memory bound")
        return dict(
            values=group[variable][data_selection],
            time=group["time"][time_slice],
            latitude=group["latitude"][:],
            longitude=group["longitude"][:],
            pressure_level=coordinate,
            units=group[variable].attrs["units"],
            snapshot_id=self.snapshot_id,
            temporal_semantics=group[variable].attrs["temporal_semantics"],
        )
