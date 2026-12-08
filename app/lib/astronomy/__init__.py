from typing import Literal

import numpy as np
from astropy import constants
from astropy import coordinates as coords
from astropy import units as u
from astropy.time import Time

from app.lib.physics import velocity as phys

CoordinateFrame = Literal["galactic", "supergalactic"]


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
    return float(phys.heliocentric_cz_to_z(cz).to_value(u.dimensionless_unscaled))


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
    lon, lat = equatorial_to_galactic_radians(np.asarray(ra_deg, dtype=float), np.asarray(dec_deg, dtype=float))
    zeros = np.zeros(redshift.shape, dtype=float)
    cmb = phys.APEXES["cmb"]
    # CF4++ propagates redshift measurement error only; apex-parameter errors are zeroed.
    apex = phys.Apex(
        lon=cmb.lon,
        lat=cmb.lat,
        vel=cmb.vel,
        e_lon=0.0 * u.Unit("deg"),
        e_lat=0.0 * u.Unit("deg"),
        e_vel=0.0 * u.Unit("km/s"),
    )
    velocity, error = phys.velocity_wrt_apex(
        phys.heliocentric_z_to_cz(u.Quantity(redshift, u.dimensionless_unscaled)),
        u.Quantity(lon, u.Unit("rad")),
        u.Quantity(lat, u.Unit("rad")),
        apex,
        e_cz=phys.heliocentric_z_to_cz(u.Quantity(redshift_error, u.dimensionless_unscaled)),
        e_lon=u.Quantity(zeros, u.Unit("rad")),
        e_lat=u.Quantity(zeros, u.Unit("rad")),
    )
    return (
        np.asarray(velocity.to_value(u.Unit("km/s")), dtype=float),
        np.asarray(error.to_value(u.Unit("km/s")), dtype=float),
    )


def _quantity_values(value: u.Quantity, unit: str) -> np.ndarray:
    return np.asarray(value.to(u.Unit(unit)).value, dtype=float)
