import math

import numpy as np
from astropy import units as u

__all__ = [
    "modulus_sigma",
    "modulus_to_distance",
]

_MAG = u.Unit("mag")
_MPC = u.Unit("Mpc")
_LN10_OVER_5 = math.log(10.0) / 5.0


@u.quantity_input(em="mag", ep="mag")
def modulus_sigma(em: u.Quantity, ep: u.Quantity) -> u.Quantity:
    r"""Modulus uncertainty from asymmetric measurement errors.

    .. math::

        \sigma_\mu = \frac{e_- + e_+}{2}
    """
    return (em + ep) / 2


@u.quantity_input(modulus="mag", e_modulus="mag")
def modulus_to_distance(
    modulus: u.Quantity,
    e_modulus: u.Quantity,
) -> tuple[u.Quantity, u.Quantity]:
    r"""Convert distance modulus to luminosity distance in megaparsecs.

    .. math::

        d = 10^{(\mu - 25)/5}\,\mathrm{Mpc},
        \qquad
        \sigma_d = d\,\sinh\!\left(\frac{\ln 10}{5}\,\sigma_\mu\right).

    :math:`\sigma_\mu` enters as a dimensionless magnitude, so the ``sinh``
    argument is not an angle.

    See also: https://ned.ipac.caltech.edu/help/ned1d_help.html
    """
    mu = (modulus - 25.0 * _MAG) / _MAG
    sigma = e_modulus / _MAG
    distance = 10.0 ** (mu / 5.0) * _MPC
    return distance, distance * np.sinh(_LN10_OVER_5 * sigma.value)
