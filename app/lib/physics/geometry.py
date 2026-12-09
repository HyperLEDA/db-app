import numpy as np
from astropy import units as u

__all__ = [
    "circular_mean_pa",
]


@u.quantity_input(pa="deg", e_pa="deg")
def circular_mean_pa(pa: u.Quantity, e_pa: u.Quantity) -> u.Quantity:
    r"""Inverse-variance circular mean of position angles on a :math:`180^\circ` period.

    .. math::

        \overline{\mathrm{PA}}
        = \tfrac{1}{2}
          \operatorname{atan2}\!\bigl(
            \sum_i w_i\sin 2\theta_i,\,
            \sum_i w_i\cos 2\theta_i
          \bigr)
        \bmod 180^\circ,
        \qquad w_i = 1/\sigma_i^2.
    """
    weight = 1.0 / e_pa**2
    angle = np.atan2(np.sum(weight * np.sin(2.0 * pa)), np.sum(weight * np.cos(2.0 * pa)))
    return np.mod(angle / 2, 180.0 * u.Unit("deg")).to(u.Unit("deg"))
