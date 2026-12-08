from dataclasses import dataclass

import numpy as np
from astropy import constants
from astropy import units as u

__all__ = [
    "Apex",
    "APEXES",
    "heliocentric_cz_to_z",
    "heliocentric_z_to_cz",
    "velocity_wrt_apex",
]


@dataclass(frozen=True)
class Apex:
    lon: u.Quantity
    lat: u.Quantity
    vel: u.Quantity
    e_lon: u.Quantity
    e_lat: u.Quantity
    e_vel: u.Quantity


_DEG = u.Unit("deg")
_KMS = u.Unit("km/s")

APEXES: dict[str, Apex] = {
    "heliocentric": Apex(
        lon=0.0 * _DEG,
        e_lon=0.0 * _DEG,
        lat=0.0 * _DEG,
        e_lat=0.0 * _DEG,
        vel=0.0 * _KMS,
        e_vel=0.0 * _KMS,
    ),
    # https://ui.adsabs.harvard.edu/abs/2025A%26A...698A.178M/abstract
    "local_group": Apex(
        lon=94.0 * _DEG,
        e_lon=0.7 * _DEG,
        lat=-2.7 * _DEG,
        e_lat=0.3 * _DEG,
        vel=301.0 * _KMS,
        e_vel=3.0 * _KMS,
    ),
    # https://ui.adsabs.harvard.edu/abs/2016A%26A...594A...8P/abstract
    "cmb": Apex(
        lon=263.99 * _DEG,
        e_lon=0.14 * _DEG,
        lat=48.26 * _DEG,
        e_lat=0.03 * _DEG,
        vel=370.06 * _KMS,
        e_vel=0.09 * _KMS,
    ),
}


def _radian_measure(angle: u.Quantity) -> u.Quantity:
    return angle.to(u.rad) / u.rad


@u.quantity_input(cz="km/s")
def heliocentric_cz_to_z(cz: u.Quantity) -> u.Quantity:
    r"""Convert heliocentric recession velocity to redshift.

    .. math::

        z = \frac{cz}{c}

    with :math:`c` the speed of light. This is the low-:math:`z` definition used
    throughout HyperLEDA (``v`` / ``z``).
    """
    return (cz / constants.c).to(u.dimensionless_unscaled)


@u.quantity_input(z=u.dimensionless_unscaled)
def heliocentric_z_to_cz(z: u.Quantity) -> u.Quantity:
    r"""Convert redshift to heliocentric recession velocity.

    .. math::

        cz = z\,c
    """
    return (z * constants.c).to(_KMS)


@u.quantity_input(cz="km/s", lon="angle", lat="angle")
def velocity_wrt_apex(
    cz: u.Quantity,
    lon: u.Quantity,
    lat: u.Quantity,
    apex: Apex,
    e_cz: u.Quantity | None = None,
    e_lon: u.Quantity | None = None,
    e_lat: u.Quantity | None = None,
) -> tuple[u.Quantity, u.Quantity]:
    r"""Recession velocity in an apex rest frame with first-order error propagation.

    Implements the HyperLEDA / NED additive projection

    .. math::

        v = cz + V_{\mathrm{apex}}\cos\theta

    where :math:`\cos\theta` is the cosine of the angular separation between the
    object and the apex on the sphere defined by :math:`(\ell, b)`. Measurement,
    sky-position, and apex-parameter uncertainties are combined in quadrature
    from the analytic derivatives of the projection.

    See also Karachentsev & Makarov (1996) for the Local Group apex historically
    used by HyperLEDA ``vlg``, and Planck 2015/2016 for the CMB apex used by
    ``v3k``.
    """
    cz = cz.to(_KMS)
    lon = lon.to(u.rad)
    lat = lat.to(u.rad)
    zero_vel = 0 * cz
    zero_angle = 0 * lon
    e_cz = zero_vel if e_cz is None else e_cz.to(_KMS)
    e_lon = zero_angle if e_lon is None else e_lon.to(u.rad)
    e_lat = zero_angle if e_lat is None else e_lat.to(u.rad)

    vel_apex = apex.vel.to(_KMS)
    lon_apex = apex.lon.to(u.rad)
    lat_apex = apex.lat.to(u.rad)
    e_vel_apex = apex.e_vel.to(_KMS)
    e_lon_apex = apex.e_lon.to(u.rad)
    e_lat_apex = apex.e_lat.to(u.rad)

    separation = lon - lon_apex
    sin_lat = np.sin(lat)
    cos_lat = np.cos(lat)
    sin_lat_apex = np.sin(lat_apex)
    cos_lat_apex = np.cos(lat_apex)
    cos_separation = np.cos(separation)
    sin_separation = np.sin(separation)
    projection = sin_lat * sin_lat_apex + cos_lat * cos_lat_apex * cos_separation
    velocity = cz + vel_apex * projection

    # Derivatives are w.r.t. radian measure, so angle errors enter as dimensionless.
    e_lon_m = _radian_measure(e_lon)
    e_lat_m = _radian_measure(e_lat)
    e_lon_apex_m = _radian_measure(e_lon_apex)
    e_lat_apex_m = _radian_measure(e_lat_apex)
    d_lat = vel_apex * (cos_lat * sin_lat_apex - sin_lat * cos_lat_apex * cos_separation)
    d_lon = vel_apex * (-cos_lat * cos_lat_apex * sin_separation)
    d_lat_apex = vel_apex * (sin_lat * cos_lat_apex - cos_lat * sin_lat_apex * cos_separation)
    d_lon_apex = vel_apex * (cos_lat * cos_lat_apex * sin_separation)
    variance = (
        e_cz**2
        + (projection * e_vel_apex) ** 2
        + (d_lat * e_lat_m) ** 2
        + (d_lon * e_lon_m) ** 2
        + (d_lat_apex * e_lat_apex_m) ** 2
        + (d_lon_apex * e_lon_apex_m) ** 2
    )
    return velocity, np.sqrt(variance)
