"""Pure geographic helpers (no I/O)."""

from __future__ import annotations

import math

EARTH_MEAN_RADIUS_M = 6_371_008.8  # IUGG mean Earth radius


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres between two WGS84 points (spherical approximation).

    Used only for the straight-line distance between two serving-tower SITES; it is not a
    travelled route or a device-to-device distance.
    """
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_MEAN_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


# ---------------------------------------------------------------- D3-07 user-drawn polygons
# Technical limits of the search area (not investigative thresholds): the largest polygon is
# the area of the largest circle search (radius 50 km), so a polygon never widens the existing
# D3-07 search limit; vertex count and longitude span keep the geometry simple and planar.
MAX_CIRCLE_RADIUS_M = 50_000
MAX_POLYGON_AREA_M2 = math.pi * MAX_CIRCLE_RADIUS_M**2
MIN_POLYGON_VERTICES = 3
MAX_POLYGON_VERTICES = 100


def _ring(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Vertices (lat, lon) without a repeated closing vertex."""
    ring = list(points)
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring.pop()
    return ring


def _orientation(a, b, c) -> int:
    value = (b[1] - a[1]) * (c[0] - b[0]) - (b[0] - a[0]) * (c[1] - b[1])
    return 0 if abs(value) < 1e-15 else (1 if value > 0 else 2)


def _on_segment(a, b, c) -> bool:
    return min(a[0], c[0]) <= b[0] <= max(a[0], c[0]) and min(a[1], c[1]) <= b[1] <= max(a[1], c[1])


def _segments_intersect(p1, q1, p2, q2) -> bool:
    o1, o2 = _orientation(p1, q1, p2), _orientation(p1, q1, q2)
    o3, o4 = _orientation(p2, q2, p1), _orientation(p2, q2, q1)
    if o1 != o2 and o3 != o4:
        return True
    return (
        (o1 == 0 and _on_segment(p1, p2, q1))
        or (o2 == 0 and _on_segment(p1, q2, q1))
        or (o3 == 0 and _on_segment(p2, p1, q2))
        or (o4 == 0 and _on_segment(p2, q1, q2))
    )


def polygon_area_m2(points: list[tuple[float, float]]) -> float:
    """Approximate area of a small (lat, lon) polygon: equirectangular projection at the mean
    latitude, then the shoelace formula. Adequate for limit checks of areas <= ~10 000 km2."""
    ring = _ring(points)
    if len(ring) < 3:
        return 0.0
    mean_lat = math.radians(sum(p[0] for p in ring) / len(ring))
    xy = [
        (
            math.radians(lon) * EARTH_MEAN_RADIUS_M * math.cos(mean_lat),
            math.radians(lat) * EARTH_MEAN_RADIUS_M,
        )
        for lat, lon in ring
    ]
    total = 0.0
    for (x1, y1), (x2, y2) in zip(xy, xy[1:] + xy[:1], strict=True):
        total += x1 * y2 - x2 * y1
    return abs(total) / 2


def polygon_problem(points: list[tuple[float, float]]) -> str | None:
    """Fixed issue code if the (lat, lon) polygon is not a valid simple search area, else None."""
    ring = _ring(points)
    if not MIN_POLYGON_VERTICES <= len(ring) <= MAX_POLYGON_VERTICES:
        return "polygon_vertex_count"
    if any(not (-90 <= lat <= 90 and -180 <= lon <= 180) for lat, lon in ring):
        return "polygon_coordinates"
    if len(set(ring)) != len(ring):
        return "polygon_repeated_vertex"
    lons = [lon for _, lon in ring]
    if max(lons) - min(lons) >= 180:
        return "polygon_too_wide"
    n = len(ring)
    edges = [(ring[i], ring[(i + 1) % n]) for i in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue  # adjacent edges share a vertex
            if _segments_intersect(*edges[i], *edges[j]):
                return "polygon_self_intersecting"
    area = polygon_area_m2(ring)
    if area < 1.0:  # collinear or numerically empty (less than 1 m2)
        return "polygon_degenerate"
    if area > MAX_POLYGON_AREA_M2:
        return "polygon_too_large"
    return None


def polygon_wkt(points: list[tuple[float, float]]) -> str:
    """Closed WKT POLYGON (lon lat order) from validated (lat, lon) vertices."""
    ring = _ring(points)
    coords = ", ".join(f"{float(lon)!r} {float(lat)!r}" for lat, lon in ring + ring[:1])
    return f"POLYGON(({coords}))"
