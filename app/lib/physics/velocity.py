from dataclasses import dataclass

import numpy as np
from astropy import constants
from astropy import units as u

__all__ = [
    "VelocityFrame",
    "VELOCITY_FRAMES",
    "heliocentric_cz_to_z",
    "heliocentric_z_to_cz",
    "velocity_wrt_frame",
]


@dataclass(frozen=True)
class VelocityFrame:
    lon: u.Quantity
    lat: u.Quantity
    vel: u.Quantity
    e_lon: u.Quantity
    e_lat: u.Quantity
    e_vel: u.Quantity


VELOCITY_FRAMES: dict[str, VelocityFrame] = {
    "heliocentric": VelocityFrame(
        lon=0.0 * u.Unit("deg"),
        e_lon=0.0 * u.Unit("deg"),
        lat=0.0 * u.Unit("deg"),
        e_lat=0.0 * u.Unit("deg"),
        vel=0.0 * u.Unit("km/s"),
        e_vel=0.0 * u.Unit("km/s"),
    ),
    # https://scixplorer.org/abs/1976MExP...12..277G/abstract
    "lsr": VelocityFrame(
        lon=56.15745658851051 * u.Unit("deg"),
        e_lon=0.0 * u.Unit("deg"),
        lat=22.764801824080358 * u.Unit("deg"),
        e_lat=0.0 * u.Unit("deg"),
        vel=20.0 * u.Unit("km/s"),
        e_vel=0.0 * u.Unit("km/s"),
    ),
    "lsrk": VelocityFrame(
        lon=56.15745658851051 * u.Unit("deg"),
        e_lon=0.0 * u.Unit("deg"),
        lat=22.764801824080358 * u.Unit("deg"),
        e_lat=0.0 * u.Unit("deg"),
        vel=20.0 * u.Unit("km/s"),
        e_vel=0.0 * u.Unit("km/s"),
    ),
    # https://scixplorer.org/abs/2010MNRAS.403.1829S/abstract
    "lsrd": VelocityFrame(
        lon=47.79628626384542 * u.Unit("deg"),
        e_lon=0.0 * u.Unit("deg"),
        lat=23.69031810716205 * u.Unit("deg"),
        e_lat=0.0 * u.Unit("deg"),
        vel=18.044115384246467 * u.Unit("km/s"),
        e_vel=0.0 * u.Unit("km/s"),
    ),
    # https://scixplorer.org/abs/1997A%26AS..124..109P/abstract
    "gsr": VelocityFrame(
        lon=87.77843286706396 * u.Unit("deg"),
        e_lon=0.0 * u.Unit("deg"),
        lat=1.7269294941371862 * u.Unit("deg"),
        e_lat=0.0 * u.Unit("deg"),
        vel=232.28000344411913 * u.Unit("km/s"),
        e_vel=0.0 * u.Unit("km/s"),
    ),
    # https://scixplorer.org/abs/2025A%26A...698A.178M/abstract
    "local_group": VelocityFrame(
        lon=94.0 * u.Unit("deg"),
        e_lon=0.7 * u.Unit("deg"),
        lat=-2.7 * u.Unit("deg"),
        e_lat=0.3 * u.Unit("deg"),
        vel=301.0 * u.Unit("km/s"),
        e_vel=3.0 * u.Unit("km/s"),
    ),
    # https://scixplorer.org/abs/2016A%26A...594A...8P/abstract
    "cmb": VelocityFrame(
        lon=263.914 * u.Unit("deg"),
        e_lon=0.013 * u.Unit("deg"),
        lat=48.2646 * u.Unit("deg"),
        e_lat=0.0019 * u.Unit("deg"),
        vel=370.06 * u.Unit("km/s"),
        e_vel=0.09 * u.Unit("km/s"),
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
    throughout LEDA (``v`` / ``z``).
    """
    return (cz / constants.c).to(u.dimensionless_unscaled)


@u.quantity_input(z=u.dimensionless_unscaled)
def heliocentric_z_to_cz(z: u.Quantity) -> u.Quantity:
    r"""Convert redshift to heliocentric recession velocity.

    .. math::

        cz = z\,c
    """
    return (z * constants.c).to(u.Unit("km/s"))


@u.quantity_input(cz="km/s", lon="angle", lat="angle")
def velocity_wrt_frame(
    cz: u.Quantity,
    lon: u.Quantity,
    lat: u.Quantity,
    frame: VelocityFrame,
    e_cz: u.Quantity | None = None,
    e_lon: u.Quantity | None = None,
    e_lat: u.Quantity | None = None,
) -> tuple[u.Quantity, u.Quantity]:
    r"""Recession velocity in a velocity frame with first-order error propagation.

    Implements the LEDA / NED additive projection

    .. math::

        v = cz + V_{\mathrm{frame}}\cos\theta

    where :math:`\cos\theta` is the cosine of the angular separation between the
    object and the frame direction on the sphere defined by :math:`(\ell, b)`.
    Measurement, sky-position, and frame-parameter uncertainties are combined in
    quadrature from the analytic derivatives of the projection.

    See also Karachentsev & Makarov (1996) for the Local Group frame historically
    used by LEDA ``vlg``, and Planck 2015/2016 for the CMB frame used by
    ``v3k``.
    """
    cz = cz.to(u.Unit("km/s"))
    lon = lon.to(u.rad)
    lat = lat.to(u.rad)
    zero_vel = 0 * cz
    zero_angle = 0 * lon
    e_cz = zero_vel if e_cz is None else e_cz.to(u.Unit("km/s"))
    e_lon = zero_angle if e_lon is None else e_lon.to(u.rad)
    e_lat = zero_angle if e_lat is None else e_lat.to(u.rad)

    vel_frame = frame.vel.to(u.Unit("km/s"))
    lon_frame = frame.lon.to(u.rad)
    lat_frame = frame.lat.to(u.rad)
    e_vel_frame = frame.e_vel.to(u.Unit("km/s"))
    e_lon_frame = frame.e_lon.to(u.rad)
    e_lat_frame = frame.e_lat.to(u.rad)

    separation = lon - lon_frame
    sin_lat = np.sin(lat)
    cos_lat = np.cos(lat)
    sin_lat_frame = np.sin(lat_frame)
    cos_lat_frame = np.cos(lat_frame)
    cos_separation = np.cos(separation)
    sin_separation = np.sin(separation)
    projection = sin_lat * sin_lat_frame + cos_lat * cos_lat_frame * cos_separation
    velocity = cz + vel_frame * projection

    # Derivatives are w.r.t. radian measure, so angle errors enter as dimensionless.
    e_lon_m = _radian_measure(e_lon)
    e_lat_m = _radian_measure(e_lat)
    e_lon_frame_m = _radian_measure(e_lon_frame)
    e_lat_frame_m = _radian_measure(e_lat_frame)
    d_lat = vel_frame * (cos_lat * sin_lat_frame - sin_lat * cos_lat_frame * cos_separation)
    d_lon = vel_frame * (-cos_lat * cos_lat_frame * sin_separation)
    d_lat_frame = vel_frame * (sin_lat * cos_lat_frame - cos_lat * sin_lat_frame * cos_separation)
    d_lon_frame = vel_frame * (cos_lat * cos_lat_frame * sin_separation)
    variance = (
        e_cz**2
        + (projection * e_vel_frame) ** 2
        + (d_lat * e_lat_m) ** 2
        + (d_lon * e_lon_m) ** 2
        + (d_lat_frame * e_lat_frame_m) ** 2
        + (d_lon_frame * e_lon_frame_m) ** 2
    )
    return velocity, np.sqrt(variance)
