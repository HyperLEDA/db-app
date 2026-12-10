import numpy as np
from astropy import units as u

from app.lib.physics.photometry import internal_extinction

__all__ = [
    "galactic_extinction",
    "correct_photometry",
]


@u.quantity_input(ebv="mag")
def galactic_extinction(ebv: u.Quantity, a_ebv: u.Quantity) -> u.Quantity:
    r"""Galactic extinction in a passband from SFD :math:`E(B-V)` and :math:`A/E(B-V)`.

    .. math::

        A_\lambda = \left(\frac{A_\lambda}{E(B-V)}\right)\,E(B-V)

    Coefficients follow Fitzpatrick (1999) with :math:`R_V = 3.1` as tabulated
    in :mod:`app.lib.physics.photometry.internal_extinction`. See also
    Schlegel, Finkbeiner & Davis (1998).

    See also: https://ui.adsabs.harvard.edu/abs/1999PASP..111...63F
    """
    ebv_val = np.asarray(ebv.to_value(u.Unit("mag")), dtype=float)
    coeff = np.asarray(a_ebv.to_value(u.dimensionless_unscaled), dtype=float)
    return u.Quantity(coeff * ebv_val, u.Unit("mag"), copy=False)


@u.quantity_input(mag="mag", ebv="mag", a25="arcsec", b25="arcsec")
def correct_photometry(
    mag: u.Quantity,
    ebv: u.Quantity,
    a_ebv: u.Quantity,
    t: u.Quantity,
    a25: u.Quantity,
    b25: u.Quantity,
) -> u.Quantity:
    r"""Total magnitude corrected for Galactic and Bottinelli internal extinction.

    .. math::

        m' = m - A_{\mathrm{gal}} - A_{\mathrm{int}}

    with :math:`A_{\mathrm{gal}} = (A/E(B-V))\,E(B-V)` and
    :math:`A_{\mathrm{int}} = A_{i,B}\,(A/E(B-V)) / 3.626`, where :math:`A_{i,B}`
    is :func:`~app.lib.physics.photometry.internal_extinction.bottinelli_ai`.
    Invalid morphology or geometry inputs propagate as NaN via
    :func:`~app.lib.physics.photometry.internal_extinction.bottinelli_ai`.

    Matches the HyperLEDA ``btc`` definition when the K-correction is negligible
    (Paturel et al. 1997; Bottinelli et al. 1995).

    Note: this does not include K-correction.
    """
    return (
        mag
        - galactic_extinction(ebv, a_ebv)
        - internal_extinction.internal_extinction_in_band(
            internal_extinction.bottinelli_ai(t, a25, b25),
            a_ebv,
        )
    )
