import math


def chi_squared_term(residual: float, error1: float, error2: float) -> float | None:
    if not (0 < error1 < math.inf and 0 < error2 < math.inf):
        return None
    normalized = residual / math.hypot(error1, error2)
    value = normalized * normalized
    return value if math.isfinite(value) else None


def coordinates_chi_squared(
    ra1: float,
    dec1: float,
    e_ra1: float,
    e_dec1: float,
    ra2: float,
    dec2: float,
    e_ra2: float,
    e_dec2: float,
) -> float | None:
    delta_ra = ra2 - ra1
    if not math.isfinite(delta_ra) or not (-90 <= dec1 <= 90 and -90 <= dec2 <= 90):
        return None

    # RA uncertainties are projected onto the sky, so compare them with the east-west offset.
    mean_dec = math.radians((dec1 + dec2) / 2)
    east = math.remainder(delta_ra, 360) * math.cos(mean_dec)
    north = dec2 - dec1
    ra_term = chi_squared_term(east, e_ra1, e_ra2)
    dec_term = chi_squared_term(north, e_dec1, e_dec2)
    if ra_term is None or dec_term is None:
        return None
    total = ra_term + dec_term
    return total if math.isfinite(total) else None


def chi_squared_sf(total: float, dof: float) -> float | None:
    if math.isnan(total) or total < 0 or dof not in (1, 2, 3):
        return None
    if total == math.inf:
        return 0.0
    half_chi_squared = total / 2
    if dof == 1:
        return math.erfc(math.sqrt(half_chi_squared))
    if dof == 2:
        return math.exp(-half_chi_squared)
    return math.erfc(math.sqrt(half_chi_squared)) + 2 * math.exp(-half_chi_squared) * math.sqrt(
        half_chi_squared / math.pi
    )
