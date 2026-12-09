import numpy as np
from astropy import units as u

LANDOLT_B_A_EBV = 3.626
_C = 0.04
_MAG_MIN = -5.0
_MAG_MAX = 40.0

__all__ = [
    "LANDOLT_B_A_EBV",
    "bottinelli_ai",
    "galactic_extinction",
    "internal_extinction_in_band",
    "correct_photometry",
]


@u.quantity_input(a25="arcsec", b25="arcsec")
def bottinelli_ai(
    t: u.Quantity,
    a25: u.Quantity,
    b25: u.Quantity,
) -> u.Quantity:
    r"""B-band internal extinction from morphological type and axis ratio.

    Implements Bottinelli et al. (1995, A&A 296, 64), as used by HyperLEDA
    (`calai6` in the legacy homogenisation pipeline):

    .. math::

        A_i = -2.5\log_{10}\!\left[
            k + (1-k)\,R^{\,2C\left(\frac{1}{5K}+1\right)-1}
        \right]

    with bulge-to-disk ratio :math:`k = \min(1, 0.754\cdot 10^{-0.2\,t})`
    (Simien & de Vaucouleurs),
    :math:`K = 0.12 - 0.007\,t` for :math:`t < 0` else :math:`0.094`,
    :math:`C = 0.04`, and axis ratio :math:`R = a_{25}/b_{25}`.
    Early types with :math:`t < -5` return zero. Invalid inputs return NaN.

    See also: https://ui.adsabs.harvard.edu/abs/1995A%26A...296...64B
    """
    t_val = np.asarray(t.to_value(u.dimensionless_unscaled), dtype=float)
    a_val = np.asarray(a25.to_value(u.Unit("arcsec")), dtype=float)
    b_val = np.asarray(b25.to_value(u.Unit("arcsec")), dtype=float)
    t_val, a_val, b_val = np.broadcast_arrays(t_val, a_val, b_val)

    out = np.full(t_val.shape, np.nan, dtype=float)
    valid = np.isfinite(t_val) & np.isfinite(a_val) & np.isfinite(b_val) & (a_val > 0.0) & (b_val > 0.0)
    early = valid & (t_val < -5.0)
    out[early] = 0.0

    compute = valid & ~early
    if np.any(compute):
        tt = t_val[compute]
        ak1 = np.minimum(1.0, 0.754 * 10.0 ** (-0.2 * tt))
        ak2 = np.where(tt < 0.0, 0.12 - 0.007 * tt, 0.094)
        ratio = a_val[compute] / b_val[compute]
        exponent = 2.0 * _C * ((1.0 / (5.0 * ak2)) + 1.0) - 1.0
        argument = ak1 + (1.0 - ak1) * ratio**exponent
        ai = np.where(argument <= 0.0, 0.0, np.maximum(0.0, -2.5 * np.log10(argument)))
        out[compute] = ai

    return u.Quantity(out, u.Unit("mag"), copy=False)


@u.quantity_input(ebv="mag")
def galactic_extinction(ebv: u.Quantity, a_ebv: u.Quantity) -> u.Quantity:
    r"""Galactic extinction in a passband from SFD :math:`E(B-V)` and :math:`A/E(B-V)`.

    .. math::

        A_\lambda = \left(\frac{A_\lambda}{E(B-V)}\right)\,E(B-V)

    Coefficients follow Fitzpatrick (1999) with :math:`R_V = 3.1` as tabulated
    in `photometry.reddening`. See also Schlegel, Finkbeiner & Davis (1998).

    See also: https://ui.adsabs.harvard.edu/abs/1999PASP..111...63F
    """
    ebv_val = np.asarray(ebv.to_value(u.Unit("mag")), dtype=float)
    coeff = np.asarray(a_ebv.to_value(u.dimensionless_unscaled), dtype=float)
    return u.Quantity(coeff * ebv_val, u.Unit("mag"), copy=False)


@u.quantity_input(ai_b="mag")
def internal_extinction_in_band(ai_b: u.Quantity, a_ebv: u.Quantity) -> u.Quantity:
    r"""Scale Bottinelli B-band internal extinction into another passband.

    .. math::

        A_{i,\lambda} = A_{i,B}\,\frac{A_\lambda/E(B-V)}{A_B/E(B-V)}

    with :math:`A_B/E(B-V) = 3.626` (Landolt B, Fitzpatrick 1999, :math:`R_V=3.1`).
    """
    ai_val = np.asarray(ai_b.to_value(u.Unit("mag")), dtype=float)
    coeff = np.asarray(a_ebv.to_value(u.dimensionless_unscaled), dtype=float)
    return u.Quantity(ai_val * coeff / LANDOLT_B_A_EBV, u.Unit("mag"), copy=False)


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
    is :func:`bottinelli_ai`. Returns NaN for invalid inputs or unphysical
    corrected magnitudes outside :math:`(-5, 40)`.

    Matches the HyperLEDA ``btc`` definition when the K-correction is negligible
    (Paturel et al. 1997; Bottinelli et al. 1995).

    Note: this does not include K-correction.
    """
    mag_unit = u.Unit("mag")
    values = (
        np.asarray(mag.to_value(mag_unit), dtype=float)
        - np.asarray(galactic_extinction(ebv, a_ebv).to_value(mag_unit), dtype=float)
        - np.asarray(
            internal_extinction_in_band(bottinelli_ai(t, a25, b25), a_ebv).to_value(mag_unit),
            dtype=float,
        )
    )
    values = np.where((values > _MAG_MIN) & (values < _MAG_MAX), values, np.nan)
    return u.Quantity(values, mag_unit, copy=False)
