import pathlib
import tempfile
from unittest import mock

import numpy as np
import pytest

from app.fieldapi import config as fieldapi_config
from app.fieldapi.providers import cf4pp
from app.specs import fieldapi as spec


def _dataset() -> fieldapi_config.DatasetConfig:
    return fieldapi_config.DatasetConfig(
        id="cf4pp",
        provider="cf4pp",
        name="CF4++",
        version="2026",
        dimensions=3,
        quantity="peculiar_velocity",
        unit="km/s",
        description="CF4++ peculiar velocity field",
        bibcode="2025A&A...701A.187C",
        storage=fieldapi_config.DatasetStorageConfig(
            dir="cf4pp",
            files=["grid.npz"],
            base_url="https://example.test/grids",
        ),
        solver=fieldapi_config.DistanceSolverConfig(box_mph=32.0, d_max_mph=20.0, h=0.75, n_steps=401),
    )


def _write_grid(path: pathlib.Path, velocity: np.ndarray | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mean = np.zeros((3, 4, 4, 4)) if velocity is None else velocity
    np.savez(path, v_mean=mean, v_std=np.zeros_like(mean))


def _prepared_zero_provider() -> cf4pp.CF4PPProvider:
    return cf4pp.CF4PPProvider(_dataset(), velocity=np.zeros((3, 8, 8, 8), dtype=np.float64))


def test_prepare_skips_download_when_grid_is_cached() -> None:
    with mock.patch("app.fieldapi.providers.cf4pp.download_grid") as download_grid:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = pathlib.Path(tmpdir)
            _write_grid(data_dir / "cf4pp" / "grid.npz")
            provider = cf4pp.CF4PPProvider(_dataset())
            provider.prepare(data_dir)
            download_grid.assert_not_called()
            loaded = cf4pp.load_velocity(data_dir / "cf4pp" / "grid.npz")
            assert loaded.shape == (3, 4, 4, 4)
            assert provider.distances_for_cmb_velocity(np.array([10.0]), np.array([20.0]), np.array([1000.0]))[0]


def test_prepare_downloads_when_grid_is_missing() -> None:
    def write_download(_url: str, dest: pathlib.Path) -> None:
        _write_grid(dest)

    with mock.patch("app.fieldapi.providers.cf4pp.download_grid", side_effect=write_download) as download_grid:
        with tempfile.TemporaryDirectory() as tmpdir:
            provider = cf4pp.CF4PPProvider(_dataset())
            provider.prepare(pathlib.Path(tmpdir))
            download_grid.assert_called_once()
            assert (pathlib.Path(tmpdir) / "cf4pp" / "grid.npz").is_file()
            assert not (pathlib.Path(tmpdir) / "cf4pp" / "grid.npz.part").exists()


def test_prepare_replaces_corrupt_grid() -> None:
    def write_download(_url: str, dest: pathlib.Path) -> None:
        _write_grid(dest)

    with mock.patch("app.fieldapi.providers.cf4pp.download_grid", side_effect=write_download) as download_grid:
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = pathlib.Path(tmpdir) / "cf4pp" / "grid.npz"
            dest.parent.mkdir(parents=True)
            dest.write_bytes(b"not a numpy archive")
            provider = cf4pp.CF4PPProvider(_dataset())
            provider.prepare(pathlib.Path(tmpdir))
            download_grid.assert_called_once()
            assert cf4pp.load_velocity(dest).shape == (3, 4, 4, 4)


def test_hubble_flow_root_includes_sub_cell_distances() -> None:
    provider = _prepared_zero_provider()
    solutions = provider.distances_for_cmb_velocity(
        np.array([171.14]),
        np.array([12.67]),
        np.array([50.0]),
    )
    assert solutions[0][0].distance_mpc == pytest.approx(50.0 / 100.0 / 0.75)
    assert solutions[0][0].e_distance_mpc == pytest.approx(190.0 / (100.0 * 0.75))


def test_velocity_beyond_trusted_sphere_has_no_root() -> None:
    provider = _prepared_zero_provider()
    solutions = provider.distances_for_cmb_velocity(
        np.array([171.14]),
        np.array([12.67]),
        np.array([100.0 * 20.0 + 500.0]),
    )
    assert solutions == [[]]


def test_distance_roots_returns_every_crossing() -> None:
    distances = np.linspace(0.0, 30.0, 301)
    residual = np.array([(distance - 5.0) * (distance - 10.0) * (distance - 15.0) for distance in distances])
    roots = cf4pp.distance_roots_mph(distances, residual[None, :])
    assert [distance for distance, _slope in roots[0]] == [
        pytest.approx(5.0, abs=0.02),
        pytest.approx(10.0, abs=0.02),
        pytest.approx(15.0, abs=0.02),
    ]


def test_grid_dispersion_increases_distance_uncertainty() -> None:
    dataset = _dataset()
    velocity = np.zeros((3, 8, 8, 8), dtype=np.float64)
    velocity_std = np.full((3, 8, 8, 8), 10.0)
    provider = cf4pp.CF4PPProvider(dataset, velocity=velocity, velocity_std=velocity_std)
    solution = provider.distances_for_cmb_velocity(
        np.array([171.14]),
        np.array([12.67]),
        np.array([50.0]),
    )[0][0]
    sigma = float(np.sqrt(10.0**2 + 190.0**2))
    assert solution.e_distance_mpc == pytest.approx(sigma / (100.0 * 0.75))


def test_redshift_error_increases_distance_uncertainty() -> None:
    provider = _prepared_zero_provider()
    base = provider.calculate_distance([spec.DistanceTarget(ra_deg=171.14, dec_deg=12.67, z=0.003)])[0][0]
    wider = provider.calculate_distance([spec.DistanceTarget(ra_deg=171.14, dec_deg=12.67, z=0.003, e_z=0.001)])[0][0]
    assert wider.distance_mpc == pytest.approx(base.distance_mpc)
    assert wider.e_distance_mpc > base.e_distance_mpc
