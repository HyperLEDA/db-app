import numpy as np
import pytest
from astropy import units as u

from app.lib.physics import velocity as phys


def _q(value: float, unit: str | u.Unit) -> u.Quantity:
    return u.Quantity(np.asarray([value], dtype=float), u.Unit(unit) if isinstance(unit, str) else unit)


def _kms(quantity: u.Quantity) -> float:
    return float(np.asarray(quantity.to_value(u.Unit("km/s")), dtype=float).reshape(-1)[0])


def _z(quantity: u.Quantity) -> float:
    return float(np.asarray(quantity.to_value(u.dimensionless_unscaled), dtype=float).reshape(-1)[0])


# HyperLEDA Karachentsev & Makarov (1996) Local Group apex used for published vlg.
_HL_LG = phys.Apex(
    lon=93.0 * u.Unit("deg"),
    e_lon=0.0 * u.Unit("deg"),
    lat=-4.0 * u.Unit("deg"),
    e_lat=0.0 * u.Unit("deg"),
    vel=316.0 * u.Unit("km/s"),
    e_vel=0.0 * u.Unit("km/s"),
)

# HyperLEDA Planck-2015 CMB apex used for published v3k.
_HL_CMB = phys.Apex(
    lon=263.914 * u.Unit("deg"),
    e_lon=0.0 * u.Unit("deg"),
    lat=48.2646 * u.Unit("deg"),
    e_lat=0.0 * u.Unit("deg"),
    vel=370.06 * u.Unit("km/s"),
    e_vel=0.0 * u.Unit("km/s"),
)


# HyperLEDA object pages (galactic l2/b2, heliocentric v, vlg, v3k), e.g.
# http://leda.univ-lyon1.fr/ledacat.cgi?o=ngc+891
@pytest.mark.parametrize(
    ("name", "glon", "glat", "v", "vlg"),
    [
        ("NGC 891", 140.38427, -17.41523, 528.0, 738.0),
        ("NGC 5457", 102.03729, 59.77122, 237.0, 375.0),
        ("NGC 221", 121.14989, -21.97634, -200.0, 66.0),
        ("NGC 224", 121.17433, -21.57308, -290.0, -24.0),
        ("NGC 4559", 198.41845, 86.47031, 814.0, 786.0),
        ("NGC 2538", 218.96647, 19.41967, 4069.0, 3887.0),
    ],
)
def test_velocity_wrt_apex_matches_hyperleda_vlg(
    name: str,
    glon: float,
    glat: float,
    v: float,
    vlg: float,
) -> None:
    got, _ = phys.velocity_wrt_apex(
        _q(v, "km/s"),
        _q(glon, "deg"),
        _q(glat, "deg"),
        _HL_LG,
    )
    assert got.unit.is_equivalent(u.Unit("km/s"))
    assert _kms(got) == pytest.approx(vlg, abs=1.0), name


@pytest.mark.parametrize(
    ("name", "glon", "glat", "v", "v3k"),
    [
        ("NGC 891", 140.38427, -17.41523, 528.0, 315.0),
        ("NGC 5457", 102.03729, 59.77122, 237.0, 358.0),
        ("NGC 221", 121.14989, -21.97634, -200.0, -485.0),
        ("NGC 224", 121.17433, -21.57308, -290.0, -574.0),
        ("NGC 4559", 198.41845, 86.47031, 814.0, 1096.0),
        ("NGC 2538", 218.96647, 19.41967, 4069.0, 4326.0),
    ],
)
def test_velocity_wrt_apex_matches_hyperleda_v3k(
    name: str,
    glon: float,
    glat: float,
    v: float,
    v3k: float,
) -> None:
    got, _ = phys.velocity_wrt_apex(
        _q(v, "km/s"),
        _q(glon, "deg"),
        _q(glat, "deg"),
        _HL_CMB,
    )
    assert _kms(got) == pytest.approx(v3k, abs=1.0), name


@pytest.mark.parametrize(
    ("name", "glon", "glat", "v", "v3k"),
    [
        ("NGC 891", 140.38427, -17.41523, 528.0, 315.0),
        ("NGC 5457", 102.03729, 59.77122, 237.0, 358.0),
        ("NGC 4559", 198.41845, 86.47031, 814.0, 1096.0),
    ],
)
def test_pipeline_cmb_apex_matches_hyperleda_v3k(
    name: str,
    glon: float,
    glat: float,
    v: float,
    v3k: float,
) -> None:
    got, _ = phys.velocity_wrt_apex(
        _q(v, "km/s"),
        _q(glon, "deg"),
        _q(glat, "deg"),
        phys.APEXES["cmb"],
    )
    assert _kms(got) == pytest.approx(v3k, abs=1.0), name


# NED heliocentric cz with published z = cz/c (rounded). Sources:
# NGC 891 / SIMBAD 2009MNRAS.398..722T; NGC 4559 / NED; NGC 253 / NED.
@pytest.mark.parametrize(
    ("name", "cz", "z"),
    [
        ("NGC 891", 528.0, 0.001761),
        ("NGC 4559", 814.0, 0.002715),
        ("NGC 253", 242.0, 0.000807),
    ],
)
def test_heliocentric_cz_to_z_matches_published(name: str, cz: float, z: float) -> None:
    got = phys.heliocentric_cz_to_z(_q(cz, "km/s"))
    assert got.unit.is_equivalent(u.dimensionless_unscaled)
    assert _z(got) == pytest.approx(z, abs=5e-7), name


@pytest.mark.parametrize(("name", "cz"), [("NGC 891", 528.0), ("NGC 4559", 814.0)])
def test_heliocentric_z_to_cz_roundtrip(name: str, cz: float) -> None:
    got = phys.heliocentric_z_to_cz(phys.heliocentric_cz_to_z(_q(cz, "km/s")))
    assert _kms(got) == pytest.approx(cz, rel=1e-9), name


@pytest.mark.parametrize(
    ("lon", "lat", "vel_apex", "lon_apex", "lat_apex", "expected"),
    [
        pytest.param(147.0, 50.0, 40.0, 147.0, 50.0, 140.0, id="same spot"),
        pytest.param(147.0, 0.0, 40.0, 147.0, 90.0, 100.0, id="perpendicular"),
        pytest.param(147.0, 45.0, 40.0, 147.0, 90.0, 100.0 + 40.0 / np.sqrt(2), id="angled"),
        pytest.param(147.0, 45.0, 40.0, 147.0, -90.0, 100.0 - 40.0 / np.sqrt(2), id="angled opposite"),
        pytest.param(147.0, 45.0, 0.0, 147.0, -90.0, 100.0, id="zero apex"),
    ],
)
def test_velocity_wrt_apex_geometry(
    lon: float,
    lat: float,
    vel_apex: float,
    lon_apex: float,
    lat_apex: float,
    expected: float,
) -> None:
    got, err = phys.velocity_wrt_apex(
        _q(100.0, "km/s"),
        _q(lon, "deg"),
        _q(lat, "deg"),
        phys.Apex(
            lon=lon_apex * u.Unit("deg"),
            e_lon=0.0 * u.Unit("deg"),
            lat=lat_apex * u.Unit("deg"),
            e_lat=0.0 * u.Unit("deg"),
            vel=vel_apex * u.Unit("km/s"),
            e_vel=0.0 * u.Unit("km/s"),
        ),
    )
    assert _kms(got) == pytest.approx(expected, abs=1e-5)
    assert _kms(err) == pytest.approx(0.0)


def test_velocity_wrt_apex_all_uncertainties() -> None:
    got, err = phys.velocity_wrt_apex(
        _q(100.0, "km/s"),
        _q(147.0, "deg"),
        _q(50.0, "deg"),
        phys.Apex(
            lon=147.0 * u.Unit("deg"),
            e_lon=1.0 * u.Unit("deg"),
            lat=50.0 * u.Unit("deg"),
            e_lat=1.0 * u.Unit("deg"),
            vel=40.0 * u.Unit("km/s"),
            e_vel=3.0 * u.Unit("km/s"),
        ),
        e_cz=_q(5.0, "km/s"),
        e_lon=_q(1.0, "deg"),
        e_lat=_q(1.0, "deg"),
    )
    assert _kms(got) == pytest.approx(140.0, abs=1e-5)
    assert _kms(err) == pytest.approx(5.8309518, abs=1e-5)


def test_heliocentric_frame_is_identity() -> None:
    got, err = phys.velocity_wrt_apex(
        _q(1000.0, "km/s"),
        _q(120.0, "deg"),
        _q(-30.0, "deg"),
        phys.APEXES["heliocentric"],
        e_cz=_q(15.0, "km/s"),
    )
    assert _kms(got) == pytest.approx(1000.0)
    assert _kms(err) == pytest.approx(15.0)


def test_velocity_wrt_apex_propagates_velocity_uncertainty() -> None:
    got, err = phys.velocity_wrt_apex(
        _q(100.0, "km/s"),
        _q(147.0, "deg"),
        _q(50.0, "deg"),
        phys.Apex(
            lon=147.0 * u.Unit("deg"),
            e_lon=0.0 * u.Unit("deg"),
            lat=50.0 * u.Unit("deg"),
            e_lat=0.0 * u.Unit("deg"),
            vel=40.0 * u.Unit("km/s"),
            e_vel=0.0 * u.Unit("km/s"),
        ),
        e_cz=_q(5.0, "km/s"),
    )
    assert _kms(got) == pytest.approx(140.0)
    assert _kms(err) == pytest.approx(5.0)


def test_apex_constants() -> None:
    lg = phys.APEXES["local_group"]
    cmb = phys.APEXES["cmb"]
    assert float(lg.vel.to_value(u.Unit("km/s"))) == pytest.approx(301.0)
    assert float(lg.lon.to_value(u.Unit("deg"))) == pytest.approx(94.0)
    assert float(lg.lat.to_value(u.Unit("deg"))) == pytest.approx(-2.7)
    assert float(cmb.vel.to_value(u.Unit("km/s"))) == pytest.approx(370.06)
    assert float(cmb.lon.to_value(u.Unit("deg"))) == pytest.approx(263.99)
    assert float(cmb.lat.to_value(u.Unit("deg"))) == pytest.approx(48.26)
