from dataclasses import dataclass
from typing import Literal

import numpy as np
from astropy import constants
from astropy import coordinates as coords
from astropy import units as u
from astropy.time import Time

CoordinateFrame = Literal["galactic", "supergalactic"]


@dataclass(frozen=True)
class Apex:
    lon: float
    e_lon: float
    lat: float
    e_lat: float
    vel: float
    e_vel: float


APEXES: dict[str, Apex] = {
    "heliocentric": Apex(lon=0.0, e_lon=0.0, lat=0.0, e_lat=0.0, vel=0.0, e_vel=0.0),
    # https://ui.adsabs.harvard.edu/abs/2025A%26A...698A.178M/abstract
    "local_group": Apex(lon=94.0, e_lon=0.7, lat=-2.7, e_lat=0.3, vel=301.0, e_vel=3.0),
    # https://ui.adsabs.harvard.edu/abs/2016A%26A...594A...8P/abstract
    "cmb": Apex(lon=263.99, e_lon=0.14, lat=48.26, e_lat=0.03, vel=370.06, e_vel=0.09),
}


def const(const_name: str) -> u.Quantity:
    return getattr(constants, const_name)


def parse_coordinate_epoch(epoch: str) -> Time:
    try:
        return Time(epoch)
    except (ValueError, TypeError, OSError) as exc:
        raise ValueError(f"Invalid coordinate epoch {epoch!r}; expected an equinox like J2000 or B1950") from exc


def to(value: u.Quantity, unit: str | None = None) -> float:
    if unit is None:
        if value.unit.is_equivalent(u.one):
            return float(value.decompose().value)
        return value.value

    return float(value.to(u.Unit(unit)).value)


def heliocentric_cz_to_z(cz: u.Quantity[u.Unit("km/s")]) -> float:
    return to(cz / const("c"))


def equatorial_to_lonlat(
    ra: float,
    dec: float,
    e_ra: float,
    e_dec: float,
    frame: CoordinateFrame,
) -> tuple[float, float, float, float]:
    lon, lat = equatorial_to_lonlat_deg(np.asarray([ra], dtype=float), np.asarray([dec], dtype=float), frame)
    # for simplicity this approach assumes errors in the transformed coordinates to be the
    # same, which might not necessarily be true for larger errors.
    e_lon = to(e_ra * u.Unit("deg"), "arcsec")
    e_lat = to(e_dec * u.Unit("deg"), "arcsec")
    return float(lon[0]), float(lat[0]), e_lon, e_lat


def equatorial_to_lonlat_deg(
    ra: np.ndarray,
    dec: np.ndarray,
    frame: CoordinateFrame,
) -> tuple[np.ndarray, np.ndarray]:
    if len(ra) == 0:
        return np.asarray([], dtype=float), np.asarray([], dtype=float)
    transformed = coords.SkyCoord(ra=ra * u.Unit("deg"), dec=dec * u.Unit("deg")).transform_to(frame)
    return _quantity_values(transformed.spherical.lon, "deg"), _quantity_values(transformed.spherical.lat, "deg")


def equatorial_to_galactic_radians(ra: np.ndarray, dec: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    if len(ra) == 0:
        empty = np.asarray([], dtype=float)
        return empty, empty
    transformed = coords.SkyCoord(ra=ra * u.Unit("deg"), dec=dec * u.Unit("deg")).transform_to("galactic")
    return _quantity_values(transformed.spherical.lon, "rad"), _quantity_values(transformed.spherical.lat, "rad")


def icrs_to_supergalactic_unit_vectors(ra_deg: np.ndarray, dec_deg: np.ndarray) -> np.ndarray:
    if len(ra_deg) == 0:
        return np.zeros((0, 3), dtype=float)
    transformed = coords.SkyCoord(ra=ra_deg * u.Unit("deg"), dec=dec_deg * u.Unit("deg")).transform_to("supergalactic")
    lon = np.deg2rad(_quantity_values(transformed.spherical.lon, "deg"))
    lat = np.deg2rad(_quantity_values(transformed.spherical.lat, "deg"))
    xyz = np.column_stack(
        [
            np.cos(lat) * np.cos(lon),
            np.cos(lat) * np.sin(lon),
            np.sin(lat),
        ]
    )
    norms = np.linalg.norm(xyz, axis=1, keepdims=True)
    return xyz / norms


def heliocentric_z_to_cmb_velocity_kms(ra_deg: np.ndarray, dec_deg: np.ndarray, z: np.ndarray) -> np.ndarray:
    velocity, _ = heliocentric_z_to_cmb_velocity_with_error_kms(
        ra_deg,
        dec_deg,
        z,
        np.zeros(np.shape(z), dtype=float),
    )
    return velocity


def heliocentric_z_to_cmb_velocity_with_error_kms(
    ra_deg: np.ndarray,
    dec_deg: np.ndarray,
    z: np.ndarray,
    e_z: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    redshift = np.asarray(z, dtype=float)
    redshift_error = np.asarray(e_z, dtype=float)
    if len(redshift) == 0:
        empty = np.asarray([], dtype=float)
        return empty, empty
    c_kms = to(const("c"), "km/s")
    lon, lat = equatorial_to_galactic_radians(np.asarray(ra_deg, dtype=float), np.asarray(dec_deg, dtype=float))
    apex = APEXES["cmb"]
    zeros = np.zeros(redshift.shape, dtype=float)
    return velocity_wr_apex(
        redshift * c_kms,
        lon,
        lat,
        apex.vel,
        float(np.deg2rad(apex.lon)),
        float(np.deg2rad(apex.lat)),
        redshift_error * c_kms,
        zeros,
        zeros,
        0.0,
        0.0,
        0.0,
    )


def _quantity_values(value: u.Quantity, unit: str) -> np.ndarray:
    return np.asarray(value.to(u.Unit(unit)).value, dtype=float)


def velocity_wr_apex(
    vel: np.ndarray,
    lon: np.ndarray,
    lat: np.ndarray,
    vel_apex: float,
    lon_apex: float,
    lat_apex: float,
    vel_err: np.ndarray,
    lon_err: np.ndarray,
    lat_err: np.ndarray,
    vel_apex_err: float,
    lon_apex_err: float,
    lat_apex_err: float,
) -> tuple[np.ndarray, np.ndarray]:
    separation = lon - lon_apex
    sin_lat = np.sin(lat)
    cos_lat = np.cos(lat)
    sin_lat_apex = np.sin(lat_apex)
    cos_lat_apex = np.cos(lat_apex)
    cos_separation = np.cos(separation)
    sin_separation = np.sin(separation)
    projection = sin_lat * sin_lat_apex + cos_lat * cos_lat_apex * cos_separation
    velocity = vel + vel_apex * projection
    d_lat = vel_apex * (cos_lat * sin_lat_apex - sin_lat * cos_lat_apex * cos_separation)
    d_lon = vel_apex * (-cos_lat * cos_lat_apex * sin_separation)
    d_lat_apex = vel_apex * (sin_lat * cos_lat_apex - cos_lat * sin_lat_apex * cos_separation)
    d_lon_apex = vel_apex * (cos_lat * cos_lat_apex * sin_separation)
    variance = (
        np.square(vel_err)
        + np.square(projection * vel_apex_err)
        + np.square(d_lat * lat_err)
        + np.square(d_lon * lon_err)
        + np.square(d_lat_apex * lat_apex_err)
        + np.square(d_lon_apex * lon_apex_err)
    )
    return velocity, np.sqrt(variance)
