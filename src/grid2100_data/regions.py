"""One requested extent, different native cell centres. All boxes are N,W,S,E."""

import math
import re
from dataclasses import dataclass

import numpy as np

# Layouts 1 and 2 use the same tile boundaries in the queue and coverage mask.
ERA5_TILE = 32


def era5_tiles(size):
    """Half-open index pairs, including a possibly shorter edge tile."""
    return [[i, min(i + ERA5_TILE, size)] for i in range(0, size, ERA5_TILE)]


def era5_tile_shape(nlat, nlon):
    return len(era5_tiles(nlat)), len(era5_tiles(nlon))


@dataclass(frozen=True)
class Region:
    name: str
    bounds: tuple[float, float, float, float]

    def __post_init__(self):
        if not re.fullmatch("[a-z][a-z0-9_-]{0,47}", self.name):
            raise ValueError("Invalid region name")
        n, w, s, e = self.bounds
        if not (-90 <= s < n <= 90 and -180 <= w < e <= 180):
            raise ValueError("Expected north, west, south, east without antimeridian crossing")

    def descriptor(self):
        return dict(name=self.name, bounds_nwse=list(self.bounds))

    def axes(self, product):
        # ERA5 centres lie on quarters. CAMS centres are offset half a pixel.
        n, w, s, e = self.bounds
        if product == "era5":
            step, offset = 25, 0
        elif product == "cams":
            step, offset = 10, 5
        else:
            raise ValueError(product)

        def centres(lo, hi):
            first = math.ceil((lo * 100 - offset) / step - 1e-9)
            last = math.floor((hi * 100 - offset) / step + 1e-9)
            if first > last:
                raise ValueError("Region contains no native centres")
            return (np.arange(first, last + 1) * step + offset) / 100

        lat, lon = centres(s, n), centres(w, e)
        if product == "era5" and lon[-1] == 180:
            lon = lon[:-1]
        if not len(lon):
            raise ValueError("Region contains no ERA5 longitude")
        return lat, lon

    def area(self, product):
        lat, lon = self.axes(product)
        pad = 0.05 if product == "cams" else 0
        return [
            round(float(x), 2) for x in (lat[-1] + pad, lon[0] - pad, lat[0] - pad, lon[-1] + pad)
        ]


DEFAULT = Region("gb_large", (61.5, -10.0, 49.0, 3.5))


def region(config):
    name = config.get("region", DEFAULT.name)
    if name == DEFAULT.name:
        return DEFAULT
    if name not in config.get("regions", {}):
        raise ValueError(f"Define {name!r} under [regions] in the runtime TOML")
    return Region(name, tuple(map(float, config["regions"][name])))
