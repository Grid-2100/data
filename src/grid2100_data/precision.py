"""Layout 2 weather encodings. Apply rounding before standard Zarr compression."""

import numpy as np
from numcodecs import BitRound

from .http import PermanentFailure

VERSION = 2
ERA_PROCESSING = "Native units and grid, ascending latitude. Float32 rounded as described by each variable's precision attribute. Original source objects retained."
CAMS_FILL = 255
CAMS_SCALE = 1.2
CAMS_RANGE = [0, 253]
CAMS_PROCESSING = f"CF packed uint8 in ascending pixel order. Mask {CAMS_FILL} before scaling by {CAMS_SCALE}. Provider missing and invalid codes share one mask."
CAMS_ATTRS = {"scale_factor": CAMS_SCALE, "_FillValue": CAMS_FILL, "valid_range": CAMS_RANGE}
# Reproduce netCDF4's float64 multiplication followed by the original float32 cast.
_CAMS_VALUES = (np.arange(256, dtype="f8") * CAMS_SCALE).astype("f4")
_CAMS_VALUES[CAMS_RANGE[1] + 1 :] = np.nan


def unpack_cams(codes):
    if codes.dtype != np.uint8 or np.any((codes > CAMS_RANGE[1]) & (codes != CAMS_FILL)):
        raise PermanentFailure("Invalid stored CAMS code")
    return _CAMS_VALUES[codes]


def pack_cams(values):
    """Require exact reversibility, including the missing mask, before writing."""
    if values.dtype != np.float32:
        raise PermanentFailure("Expected decoded float32 CAMS values")
    with np.errstate(invalid="ignore"):
        codes = np.rint(values / np.float32(CAMS_SCALE)).astype("u1")
    codes[np.isnan(values)] = CAMS_FILL
    if not np.array_equal(unpack_cams(codes), values, equal_nan=True):
        raise PermanentFailure("CAMS values are not exactly representable in source packing")
    return codes


def check_decoded(array):
    if (
        array.dtype != np.float32
        or not np.isnan(array.fill_value)
        or "scale_factor" in array.attrs
        or "add_offset" in array.attrs
    ):
        raise PermanentFailure("Expected decoded float32 variable with NaN fill and no CF scaling")


def check_cams_array(array):
    if (
        "add_offset" in array.attrs
        or array.dtype != np.uint8
        or array.fill_value != CAMS_FILL
        or any(array.attrs.get(key) != value for key, value in CAMS_ATTRS.items())
    ):
        raise PermanentFailure("Unexpected CAMS encoding")


# Explicit fraction bits (excludes the hidden leading bit) and maximum absolute
# change in the variable's native units. Preserve hydrological totals exactly.
ERA_PRECISION = {
    name: dict(
        fraction_bits=bits,
        max_abs_error=limit,
        method="round_to_nearest_even" if bits < 23 else "unchanged",
    )
    for names, bits, limit in [
        ("t2m d2m skt stl1 stl2 stl3 stl4 sst t", 12, 0.03125),
        ("sp msl", 12, 8.0),
        ("u10 v10 u100 v100 fg10 u v", 12, 0.02),
        ("tcc lcc mcc hcc swvl1 swvl2 swvl3 swvl4", 12, 0.0001),
        ("blh", 13, 0.5),
        ("tp sf sd", 23, 0.0),
        ("sshf slhf ssrd fdir ssrdc cdir", 14, 128.0),
        ("r", 13, 0.01),
        ("z", 15, 1.0),
        ("w", 14, 0.001),
    ]
    for name in names.split()
}


def round_era(name, values, errors):
    """Leave exceptional values outside the error budget at source precision."""
    if values.dtype != np.float32 or np.isinf(values).any():
        raise PermanentFailure("Expected finite or missing ERA5 float32 values")
    policy = ERA_PRECISION[name]
    stats = errors.setdefault(name, dict(max_abs_error=0.0, retained_at_full_precision=0))
    bits = policy["fraction_bits"]
    if bits == 23:
        return values
    codec = BitRound(keepbits=bits)
    rounded = codec.decode(codec.encode(values))
    missing = np.isnan(values)
    rounded[missing] = np.nan
    delta = np.abs(rounded - values)
    fallback = (delta > policy["max_abs_error"]) | (~np.isfinite(rounded) & ~missing)
    rounded[fallback] = values[fallback]
    delta[fallback] = 0
    stats["retained_at_full_precision"] += int(fallback.sum())
    stats["max_abs_error"] = max(
        stats["max_abs_error"], float(np.fmax.reduce(delta, axis=None, initial=0))
    )
    return rounded
