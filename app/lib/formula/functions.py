import functools
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import final

import numpy as np
from astropy import coordinates, time
from astropy import units as u

from app.lib import designation_normalization, statistics
from app.lib.formula import values
from app.lib.physics import velocity

_CHI_SQUARED_TERM = np.vectorize(statistics.chi_squared_term, otypes=[np.float64])
_COORDINATES_CHI_SQUARED = np.vectorize(statistics.coordinates_chi_squared, otypes=[np.float64])
_CHI_SQUARED_SF = np.vectorize(statistics.chi_squared_sf, otypes=[np.float64])


@final
@dataclass(frozen=True)
class FunctionDef:
    name: str
    detail: str
    impl: object | None = None
    placeholder: str = "${1:x}"

    @property
    def signature(self) -> str:
        args = re.sub(r"\$\{\d+:([^}]+)\}", r"\1", self.placeholder)
        return f"{self.name}({args})"


def _formula_str(value: values.Value) -> str | np.ndarray:
    if isinstance(value, values.TextValue):
        return value.data
    if isinstance(value, str):
        return value
    if isinstance(value, u.Quantity):
        scalar = value.value
        if isinstance(scalar, np.ndarray):
            return np.asarray([values.scalar_to_str(item) for item in scalar])
        return values.scalar_to_str(scalar)
    if value.dtype.kind in "US":
        return value
    return np.asarray([values.scalar_to_str(item) for item in value])


def _to_deg(value: object) -> u.Quantity:
    if isinstance(value, values.TextValue):
        angle = coordinates.Angle(value.data, unit=u.Unit(value.unit)) if value.unit else coordinates.Angle(value.data)
        return angle.to(u.Unit("deg"))
    if isinstance(value, str):
        return coordinates.Angle(value).to(u.Unit("deg"))
    if isinstance(value, u.Quantity):
        return value.to(u.Unit("deg"))
    if isinstance(value, np.ndarray):
        return u.Quantity([_to_deg(item).value for item in value], unit=u.Unit("deg"))
    raise TypeError(f"to_deg() expected angle or coordinate string, got {type(value).__name__}")


def _unit(name: object) -> u.Quantity:
    if not isinstance(name, str):
        raise TypeError(f"unit() expected a unit name string, got {type(name).__name__}")
    return 1 * u.Unit(name)


def _to_quantity(value: object) -> u.Quantity:
    if isinstance(value, u.Quantity):
        return value
    return np.asarray(value, dtype=float) * u.Unit("")


def _math(fn: Callable[..., u.Quantity]) -> Callable[..., u.Quantity]:
    def impl(*args: object) -> u.Quantity:
        return fn(*(_to_quantity(arg) for arg in args))

    return impl


def _as_angle(value: object, default_unit: u.UnitBase) -> u.Quantity:
    if isinstance(value, u.Quantity):
        if value.unit.is_equivalent(u.Unit("rad")):
            return value
        if value.unit.is_equivalent(u.Unit("")):
            return value.to_value(u.Unit("")) * default_unit
        raise TypeError(f"expected an angle or dimensionless value, got unit {value.unit}")
    return np.asarray(value, dtype=float) * default_unit


def _deg2rad(value: object) -> u.Quantity:
    return _as_angle(value, u.Unit("deg")).to(u.Unit("rad"))


def _rad2deg(value: object) -> u.Quantity:
    return _as_angle(value, u.Unit("rad")).to(u.Unit("deg"))


def _wrap360(value: object) -> u.Quantity:
    return _as_angle(value, u.Unit("deg")).to(u.Unit("deg")) % (360 * u.Unit("deg"))


def _extremum(fn: Callable[..., u.Quantity]) -> Callable[[object, object], u.Quantity]:
    def impl(left: object, right: object) -> u.Quantity:
        left_q = left if isinstance(left, u.Quantity) else _to_quantity(left)
        right_q = right if isinstance(right, u.Quantity) else _to_quantity(right)
        aligned = right_q.to(left_q.unit)
        return fn(left_q, aligned)

    return impl


def _mask(cond: object) -> np.ndarray:
    if isinstance(cond, u.Quantity):
        return np.asarray(cond.value)
    return np.asarray(cond)


def _where(cond: object, then: object, otherwise: object) -> object:
    mask = _mask(cond)
    if mask.shape == ():
        return then if bool(mask) else otherwise
    if isinstance(then, u.Quantity) or isinstance(otherwise, u.Quantity):
        then_q = then if isinstance(then, u.Quantity) else _to_quantity(then)
        else_q = otherwise if isinstance(otherwise, u.Quantity) else _to_quantity(otherwise)
        aligned = else_q.to(then_q.unit)
        return np.where(mask, np.asarray(then_q.value), np.asarray(aligned.value)) * then_q.unit
    then_v = then.data if isinstance(then, values.TextValue) else then
    else_v = otherwise.data if isinstance(otherwise, values.TextValue) else otherwise
    return np.where(mask, np.asarray(then_v), np.asarray(else_v))


def _raw(value: object) -> object:
    if isinstance(value, values.TextValue):
        return value.data
    if isinstance(value, u.Quantity):
        return value.value
    return value


def _int(value: object) -> np.ndarray:
    return np.asarray(_to_quantity(value).to_value(u.Unit("")), dtype=int)


def _count(value: object) -> u.Quantity:
    return np.asarray(value, dtype=float) * u.Unit("")


def _logical(fn: Callable[[object, object], np.ndarray]) -> Callable[..., np.ndarray]:
    def impl(first: object, *rest: object) -> np.ndarray:
        return functools.reduce(fn, (_mask(arg) for arg in rest), _mask(first))

    return impl


def _not(cond: object) -> np.ndarray:
    return np.logical_not(_mask(cond))


def _select(*args: object) -> object:
    if len(args) < 3 or len(args) % 2 == 0:
        raise TypeError("select() takes condition/value pairs followed by a default value")
    conds = [_mask(cond) for cond in args[:-1:2]]
    choices = list(args[1:-1:2]) + [args[-1]]
    raw = [np.asarray(_raw(choice)) for choice in choices]
    if any(item.dtype.kind in "US" for item in raw):
        return np.select(conds, raw[:-1], default=raw[-1])
    quantities = [_to_quantity(choice) for choice in choices]
    unit = next((choice.unit for choice in choices if isinstance(choice, u.Quantity)), u.Unit(""))
    aligned = [np.asarray(quantity.to_value(unit)) for quantity in quantities]
    return np.select(conds, aligned[:-1], default=aligned[-1]) * unit


def _isin(x: object, *options: object) -> np.ndarray:
    if isinstance(x, u.Quantity):
        pool = [np.ravel(_to_quantity(option).to_value(x.unit)) for option in options]
    else:
        pool = [np.ravel(np.asarray(_raw(option))) for option in options]
    return np.isin(_raw(x), np.concatenate(pool))


def _string(fn: Callable[..., object], *, numeric_args: tuple[int, ...] = ()) -> Callable[..., object]:
    def impl(text: object, *args: object) -> object:
        converted = [_int(arg) if i in numeric_args else _formula_str(arg) for i, arg in enumerate(args)]
        return fn(_formula_str(text), *converted)

    return impl


def _string_count(fn: Callable[..., object], *, numeric_args: tuple[int, ...] = ()) -> Callable[..., u.Quantity]:
    inner = _string(fn, numeric_args=numeric_args)

    def impl(text: object, *args: object) -> u.Quantity:
        return _count(inner(text, *args))

    return impl


def _contains(text: str | np.ndarray, sub: str | np.ndarray) -> np.ndarray:
    return np.strings.find(text, sub) >= 0


def _num(text: object) -> u.Quantity:
    return np.asarray(_formula_str(text), dtype=float) * u.Unit("")


def _normalize_name(text: str | np.ndarray) -> str | np.ndarray:
    if isinstance(text, np.ndarray):
        if text.shape == ():
            return designation_normalization.normalize_designation(str(text.item()))
        return np.asarray([designation_normalization.normalize_designation(str(item)) for item in text])
    return designation_normalization.normalize_designation(str(text))


def _round(x: object, ndigits: object) -> u.Quantity:
    return np.round(_to_quantity(x), int(_int(ndigits)))


def _chi_squared_term(residual: object, error1: object, error2: object) -> np.ndarray:
    delta = _to_quantity(residual)
    return _CHI_SQUARED_TERM(
        delta.value,
        _to_quantity(error1).to_value(delta.unit),
        _to_quantity(error2).to_value(delta.unit),
    )


def _chi_squared_sf(total: object, dof: object) -> np.ndarray:
    dimensionless = u.Unit("")
    return _CHI_SQUARED_SF(_to_quantity(total).to_value(dimensionless), _to_quantity(dof).to_value(dimensionless))


def _coord_angle(value: object, name: str, *, hours_as_hourangle: bool) -> u.Quantity:
    text = value.data if isinstance(value, values.TextValue) else value
    if isinstance(text, str) or (isinstance(text, np.ndarray) and text.dtype.kind in "US"):
        raise TypeError(f"{name} expected an angle, got text; parse with to_deg() first")
    if hours_as_hourangle and isinstance(value, u.Quantity) and value.unit.is_equivalent(u.Unit("h")):
        return value.to_value(u.Unit("h")) * u.Unit("hourangle")
    return _as_angle(value, u.Unit("deg"))


def _separation(ra1: object, dec1: object, ra2: object, dec2: object) -> u.Quantity:
    return coordinates.angular_separation(
        _coord_angle(ra1, "ra1", hours_as_hourangle=True),
        _coord_angle(dec1, "dec1", hours_as_hourangle=False),
        _coord_angle(ra2, "ra2", hours_as_hourangle=True),
        _coord_angle(dec2, "dec2", hours_as_hourangle=False),
    )


def _coordinates_chi_squared(
    ra1: object,
    dec1: object,
    e_ra1: object,
    e_dec1: object,
    ra2: object,
    dec2: object,
    e_ra2: object,
    e_dec2: object,
) -> np.ndarray:
    degree = u.Unit("deg")
    return _COORDINATES_CHI_SQUARED(
        _coord_angle(ra1, "ra1", hours_as_hourangle=True).to_value(degree),
        _coord_angle(dec1, "dec1", hours_as_hourangle=False).to_value(degree),
        _coord_angle(e_ra1, "e_ra1", hours_as_hourangle=False).to_value(degree),
        _coord_angle(e_dec1, "e_dec1", hours_as_hourangle=False).to_value(degree),
        _coord_angle(ra2, "ra2", hours_as_hourangle=True).to_value(degree),
        _coord_angle(dec2, "dec2", hours_as_hourangle=False).to_value(degree),
        _coord_angle(e_ra2, "e_ra2", hours_as_hourangle=False).to_value(degree),
        _coord_angle(e_dec2, "e_dec2", hours_as_hourangle=False).to_value(degree),
    )


def _parse_coord_frame(frame: object) -> str | coordinates.BaseCoordinateFrame:
    if not isinstance(frame, str):
        raise TypeError(f"frame expected a string, got {type(frame).__name__}")
    key = frame.strip().lower()
    if key in {"icrs", "fk5", "galactic", "supergalactic"}:
        return key
    if key == "fk4":
        return coordinates.FK4(equinox="B1950")
    try:
        equinox = time.Time(frame.strip())
    except (ValueError, TypeError, OSError) as e:
        raise ValueError(
            f"unknown coordinate frame {frame!r}; expected icrs, fk4, fk5, galactic, "
            "supergalactic, or an equinox like B1950 or J2000"
        ) from e
    if key.startswith("b"):
        return coordinates.FK4(equinox=equinox)
    if key.startswith("j"):
        return coordinates.FK5(equinox=equinox)
    raise ValueError(f"equinox {frame!r} must start with B or J")


def _coord_to_icrs(lon: object, lat: object, frame: object) -> coordinates.SkyCoord:
    parsed = _parse_coord_frame(frame)
    if parsed == "galactic":
        return coordinates.SkyCoord(
            l=_coord_angle(lon, "lon", hours_as_hourangle=False),
            b=_coord_angle(lat, "lat", hours_as_hourangle=False),
            frame="galactic",
        ).icrs
    if parsed == "supergalactic":
        return coordinates.SkyCoord(
            sgl=_coord_angle(lon, "lon", hours_as_hourangle=False),
            sgb=_coord_angle(lat, "lat", hours_as_hourangle=False),
            frame="supergalactic",
        ).icrs
    return coordinates.SkyCoord(
        ra=_coord_angle(lon, "lon", hours_as_hourangle=True),
        dec=_coord_angle(lat, "lat", hours_as_hourangle=False),
        frame=parsed,
    ).icrs


def _to_icrs_ra(lon: object, lat: object, frame: object) -> u.Quantity:
    converted: u.Quantity = _coord_to_icrs(lon, lat, frame).ra
    return converted.to(u.Unit("deg"))


def _to_icrs_dec(lon: object, lat: object, frame: object) -> u.Quantity:
    converted: u.Quantity = _coord_to_icrs(lon, lat, frame).dec
    return converted.to(u.Unit("deg"))


def _as_kms(value: object) -> u.Quantity:
    quantity = _to_quantity(value)
    if quantity.unit.is_equivalent(u.Unit("")):
        return quantity.to_value(u.Unit("")) * u.Unit("km/s")
    return quantity.to(u.Unit("km/s"))


def _parse_velocity_frame(frame: object) -> velocity.VelocityFrame:
    if not isinstance(frame, str):
        raise TypeError(f"frame expected a string, got {type(frame).__name__}")
    key = frame.strip().lower()
    try:
        return velocity.VELOCITY_FRAMES[key]
    except KeyError as e:
        known = ", ".join(sorted(velocity.VELOCITY_FRAMES))
        raise ValueError(f"unknown velocity frame {frame!r}; expected one of {known}") from e


def _to_heliocentric_cz(cz: object, ra: object, dec: object, frame: object) -> u.Quantity:
    source = _parse_velocity_frame(frame)
    ra_q = _coord_angle(ra, "ra", hours_as_hourangle=True)
    dec_q = _coord_angle(dec, "dec", hours_as_hourangle=False)
    galactic = coordinates.SkyCoord(ra=ra_q, dec=dec_q, frame="icrs").galactic
    lon: u.Quantity = galactic.l
    lat: u.Quantity = galactic.b
    inverted = velocity.VelocityFrame(
        lon=source.lon,
        lat=source.lat,
        vel=-source.vel,
        e_lon=source.e_lon,
        e_lat=source.e_lat,
        e_vel=source.e_vel,
    )
    helio, _ = velocity.velocity_wrt_frame(
        _as_kms(cz),
        lon.to(u.Unit("deg")),
        lat.to(u.Unit("deg")),
        inverted,
    )
    return helio


FUNCTIONS: tuple[FunctionDef, ...] = (
    FunctionDef("sin", "Sine (argument must be an angle)", np.sin),
    FunctionDef("cos", "Cosine (argument must be an angle)", np.cos),
    FunctionDef("tan", "Tangent (argument must be an angle)", np.tan),
    FunctionDef("asin", "Arcsine (returns radians)", _math(np.arcsin)),
    FunctionDef("acos", "Arccosine (returns radians)", _math(np.arccos)),
    FunctionDef("atan", "Arctangent (returns radians)", _math(np.arctan)),
    FunctionDef(
        "atan2",
        "Two-argument arctangent (returns radians)",
        _math(np.arctan2),
        placeholder="${1:y}, ${2:x}",
    ),
    FunctionDef("deg2rad", "Convert degrees to radians", _deg2rad, placeholder="${1:deg}"),
    FunctionDef("rad2deg", "Convert radians to degrees", _rad2deg, placeholder="${1:rad}"),
    FunctionDef("wrap360", "Wrap angle to [0, 360) degrees", _wrap360, placeholder="${1:deg}"),
    FunctionDef("sqrt", "Square root", _math(np.sqrt)),
    FunctionDef("exp", "Exponential", _math(np.exp)),
    FunctionDef("log10", "Base-10 logarithm", _math(np.log10)),
    FunctionDef("ln", "Natural logarithm", _math(np.log)),
    FunctionDef(
        "chi_squared_term",
        "Squared residual divided by the combined variance. Invalid inputs yield NaN",
        _chi_squared_term,
        placeholder="${1:residual}, ${2:error1}, ${3:error2}",
    ),
    FunctionDef(
        "chi_squared_sf",
        "Chi-squared upper-tail probability for 1, 2, or 3 degrees of freedom. Invalid inputs yield NaN",
        _chi_squared_sf,
        placeholder="${1:total}, ${2:dof}",
    ),
    FunctionDef("pow", "Raise x to the power y", _math(np.power), placeholder="${1:x}, ${2:y}"),
    FunctionDef("max", "Larger of two values", _extremum(np.maximum), placeholder="${1:x}, ${2:y}"),
    FunctionDef("min", "Smaller of two values", _extremum(np.minimum), placeholder="${1:x}, ${2:y}"),
    FunctionDef(
        "str",
        "Convert to text; slow, converts each value separately. Prefer text literals or text columns directly",
        _formula_str,
    ),
    FunctionDef(
        "where",
        "Pick then if cond is true, otherwise the third argument; nest for extra branches",
        _where,
        placeholder="${1:cond}, ${2:then}, ${3:else}",
    ),
    FunctionDef("abs", "Absolute value", _math(np.abs)),
    FunctionDef("isfinite", "True where the value is finite", np.isfinite),
    FunctionDef("floor", "Round down to an integer, keeping units", _math(np.floor)),
    FunctionDef("ceil", "Round up to an integer, keeping units", _math(np.ceil)),
    FunctionDef(
        "round",
        "Round to ndigits decimal places, keeping units",
        _round,
        placeholder="${1:x}, ${2:ndigits}",
    ),
    FunctionDef(
        "and_",
        "Logical AND of two or more conditions",
        _logical(np.logical_and),
        placeholder="${1:a}, ${2:b}",
    ),
    FunctionDef(
        "or_",
        "Logical OR of two or more conditions",
        _logical(np.logical_or),
        placeholder="${1:a}, ${2:b}",
    ),
    FunctionDef("not_", "Logical NOT of a condition", _not, placeholder="${1:cond}"),
    FunctionDef(
        "select",
        "Multi-way switch: value of the first true condition, otherwise the default; "
        "quantities are converted to the unit of the first quantity value",
        _select,
        placeholder="${1:cond1}, ${2:value1}, ${3:cond2}, ${4:value2}, ${5:default}",
    ),
    FunctionDef(
        "isin",
        "True where x equals any of the listed values (text or numbers)",
        _isin,
        placeholder="${1:x}, ${2:v1}, ${3:v2}",
    ),
    FunctionDef(
        "contains",
        "True where the text contains the substring",
        _string(_contains),
        placeholder="${1:s}, ${2:sub}",
    ),
    FunctionDef(
        "startswith",
        "True where the text starts with the prefix",
        _string(np.strings.startswith),
        placeholder="${1:s}, ${2:prefix}",
    ),
    FunctionDef(
        "endswith",
        "True where the text ends with the suffix",
        _string(np.strings.endswith),
        placeholder="${1:s}, ${2:suffix}",
    ),
    FunctionDef("upper", "Upper-case text", _string(np.strings.upper), placeholder="${1:s}"),
    FunctionDef("lower", "Lower-case text", _string(np.strings.lower), placeholder="${1:s}"),
    FunctionDef("strip", "Remove leading and trailing whitespace", _string(np.strings.strip), placeholder="${1:s}"),
    FunctionDef(
        "replace",
        "Replace all occurrences of old with new in text",
        _string(np.strings.replace),
        placeholder="${1:s}, ${2:old}, ${3:new}",
    ),
    FunctionDef(
        "slice",
        "Substring from start (inclusive) to stop (exclusive); negative indices count from the end",
        _string(np.strings.slice, numeric_args=(0, 1)),
        placeholder="${1:s}, ${2:start}, ${3:stop}",
    ),
    FunctionDef("len", "Text length", _string_count(np.strings.str_len), placeholder="${1:s}"),
    FunctionDef(
        "find",
        "Index of the first occurrence of sub in text, -1 if absent",
        _string_count(np.strings.find),
        placeholder="${1:s}, ${2:sub}",
    ),
    FunctionDef(
        "zfill",
        "Left-pad text with zeros to the given width",
        _string(np.strings.zfill, numeric_args=(0,)),
        placeholder="${1:s}, ${2:width}",
    ),
    FunctionDef(
        "num",
        "Parse text to a dimensionless number; fails on unparseable values",
        _num,
        placeholder="${1:s}",
    ),
    FunctionDef(
        "normalize_name",
        "Normalize an astronomical designation (e.g. ngc905 → NGC 905)",
        _string(_normalize_name),
        placeholder="${1:s}",
    ),
    FunctionDef(
        "to_deg",
        'Convert to degrees; e.g. "00 02 08.4" (hourangle), "+16 35 13" (deg), "00h02m08.4s". '
        "Text is parsed value by value. Prefer numeric angles with units.",
        _to_deg,
    ),
    FunctionDef(
        "separation",
        "Angular separation between two positions in the same frame; dimensionless inputs are degrees",
        _separation,
        placeholder="${1:ra1}, ${2:dec1}, ${3:ra2}, ${4:dec2}",
    ),
    FunctionDef(
        "coordinates_chi_squared",
        "Chi-squared for two sky positions with projected RA and Dec uncertainties. "
        "Bare numbers are degrees. Invalid inputs yield NaN",
        _coordinates_chi_squared,
        placeholder="${1:ra1}, ${2:dec1}, ${3:e_ra1}, ${4:e_dec1}, ${5:ra2}, ${6:dec2}, ${7:e_ra2}, ${8:e_dec2}",
    ),
    FunctionDef(
        "to_icrs_ra",
        "ICRS right ascension in degrees from coordinates in the given frame; "
        'frame is a name such as "B1950", "J2000", "fk4", "fk5", "icrs", "galactic", or "supergalactic". '
        "Dimensionless inputs are degrees, and equatorial hour units are treated as hourangle",
        _to_icrs_ra,
        placeholder='${1:lon}, ${2:lat}, "${3:frame}"',
    ),
    FunctionDef(
        "to_icrs_dec",
        "ICRS declination in degrees from coordinates in the given frame; "
        'frame is a name such as "B1950", "J2000", "fk4", "fk5", "icrs", "galactic", or "supergalactic". '
        "Dimensionless inputs are degrees, and equatorial hour units are treated as hourangle",
        _to_icrs_dec,
        placeholder='${1:lon}, ${2:lat}, "${3:frame}"',
    ),
    FunctionDef(
        "to_heliocentric_cz",
        "Heliocentric cz in km/s from a velocity in the given rest frame; "
        'frame is a name such as "heliocentric", "lsr", "lsrk", "lsrd", '
        '"gsr", "local_group", or "cmb". RA/Dec are ICRS; dimensionless cz is km/s',
        _to_heliocentric_cz,
        placeholder='${1:cz}, ${2:ra}, ${3:dec}, "${4:frame}"',
    ),
    FunctionDef(
        "unit",
        'Astropy unit from a name string; e.g. "Mpc", "km/s", "Jy"',
        _unit,
        placeholder='"${1:name}"',
    ),
)
