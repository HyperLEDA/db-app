import pathlib

import numpy as np
import requests

from app.fieldapi import config as fieldapi_config
from app.fieldapi.providers import interface as provider_interface
from app.lib import astronomy
from app.specs import fieldapi as spec

DOWNLOAD_HEADERS = {
    "User-Agent": "HyperLEDA-fieldapi",
    "Referer": "https://projets.ip2i.in2p3.fr/cosmicflows/",
}


def download_grid(url: str, dest: pathlib.Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".part")
    try:
        with requests.get(url, stream=True, timeout=120, headers=DOWNLOAD_HEADERS) as response:
            response.raise_for_status()
            with partial.open("wb") as file:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        file.write(chunk)
        partial.replace(dest)
    except Exception:
        partial.unlink(missing_ok=True)
        raise


def load_velocity(path: pathlib.Path) -> np.ndarray:
    return _load_velocity_component(path, "v_mean")


def load_velocity_std(path: pathlib.Path) -> np.ndarray:
    return _load_velocity_component(path, "v_std")


def _load_velocity_component(path: pathlib.Path, name: str) -> np.ndarray:
    with np.load(path) as grid:
        if name not in grid.files:
            raise ValueError(f"{path} is missing {name}")
        velocity = np.asarray(grid[name], dtype=np.float64)
    if velocity.ndim != 4 or velocity.shape[0] != 3 or len(set(velocity.shape[1:])) != 1:
        raise ValueError(f"{path} {name} has shape {velocity.shape}, expected (3, n, n, n)")
    return velocity


def distance_roots_mph(distances_mph: np.ndarray, residual: np.ndarray) -> list[list[tuple[float, float]]]:
    earlier = residual[:, :-1]
    later = residual[:, 1:]
    crossing = (earlier == 0.0) | (later == 0.0) | ((earlier * later) < 0.0)
    d_max = float(distances_mph[-1])
    roots: list[list[tuple[float, float]]] = []
    for row in range(residual.shape[0]):
        found: list[tuple[float, float]] = []
        for index in np.flatnonzero(crossing[row]):
            start = float(earlier[row, index])
            end = float(later[row, index])
            near = float(distances_mph[index])
            far = float(distances_mph[index + 1])
            span = far - near
            if span == 0.0 or (start == end and start != 0.0):
                continue
            slope = (end - start) / span
            if start == 0.0:
                distance = near
            else:
                distance = near - start * span / (end - start)
            if distance <= 0.0 or distance > d_max:
                continue
            if found and abs(found[-1][0] - distance) <= 1e-6:
                continue
            found.append((distance, slope))
        roots.append(found)
    return roots


def sample_cartesian(velocity: np.ndarray, positions_mph: np.ndarray, *, box: float) -> np.ndarray:
    n = velocity.shape[1]
    delta = box / n
    origin = -0.5 * box + 0.5 * delta
    index = np.clip((positions_mph - origin) / delta, 0.0, n - 1.000001)
    lower = np.floor(index).astype(np.intp)
    fraction = index - lower
    x0, y0, z0 = lower[:, 0], lower[:, 1], lower[:, 2]
    x1, y1, z1 = x0 + 1, y0 + 1, z0 + 1
    fx, fy, fz = fraction[:, 0], fraction[:, 1], fraction[:, 2]
    c000 = velocity[:, x0, y0, z0]
    c100 = velocity[:, x1, y0, z0]
    c010 = velocity[:, x0, y1, z0]
    c110 = velocity[:, x1, y1, z0]
    c001 = velocity[:, x0, y0, z1]
    c101 = velocity[:, x1, y0, z1]
    c011 = velocity[:, x0, y1, z1]
    c111 = velocity[:, x1, y1, z1]
    c00 = c000 * (1.0 - fx) + c100 * fx
    c10 = c010 * (1.0 - fx) + c110 * fx
    c01 = c001 * (1.0 - fx) + c101 * fx
    c11 = c011 * (1.0 - fx) + c111 * fx
    c0 = c00 * (1.0 - fy) + c10 * fy
    c1 = c01 * (1.0 - fy) + c11 * fy
    return (c0 * (1.0 - fz) + c1 * fz).T


_MIN_SLOPE_KMS_PER_MPC = 1e-3


class CF4PPProvider(provider_interface.DistanceProvider):
    def __init__(
        self,
        dataset: fieldapi_config.DatasetConfig,
        velocity: np.ndarray | None = None,
        velocity_std: np.ndarray | None = None,
    ) -> None:
        self.dataset = dataset
        self._velocity = velocity
        self._velocity_std = velocity_std
        solver = dataset.solver or fieldapi_config.DistanceSolverConfig()
        self._box = solver.box_mph
        self._d_max = solver.d_max_mph
        self._h = solver.h
        self._n_steps = solver.n_steps
        self._sigma_v_nl = solver.sigma_v_nl_kms

    def prepare(self, data_dir: pathlib.Path) -> None:
        if self.dataset.storage.base_url is None:
            raise ValueError(f"dataset {self.dataset.id} is missing storage.base_url")
        if len(self.dataset.storage.files) != 1:
            raise ValueError(f"dataset {self.dataset.id} must configure exactly one grid file")

        grid_dir = data_dir / self.dataset.storage.dir
        grid_dir.mkdir(parents=True, exist_ok=True)
        dest = grid_dir / self.dataset.storage.files[0]
        url = f"{self.dataset.storage.base_url.rstrip('/')}/{self.dataset.storage.files[0]}"
        if not dest.is_file():
            download_grid(url, dest)
        try:
            self._load_grids(dest)
        except (OSError, ValueError):
            download_grid(url, dest)
            self._load_grids(dest)

    def _load_grids(self, dest: pathlib.Path) -> None:
        velocity = load_velocity(dest)
        velocity_std = load_velocity_std(dest)
        if velocity.shape != velocity_std.shape:
            raise ValueError(f"{dest} v_mean shape {velocity.shape} does not match v_std shape {velocity_std.shape}")
        self._velocity = velocity
        self._velocity_std = velocity_std

    def calculate_distance(self, targets: list[spec.DistanceTarget]) -> list[list[spec.DistanceSolution]]:
        ra_deg = np.array([target.ra_deg for target in targets], dtype=np.float64)
        dec_deg = np.array([target.dec_deg for target in targets], dtype=np.float64)
        redshift = np.array([target.z for target in targets], dtype=np.float64)
        redshift_error = np.array([target.e_z for target in targets], dtype=np.float64)
        velocity_kms, sigma_v_obs = astronomy.heliocentric_z_to_cmb_velocity_with_error_kms(
            ra_deg,
            dec_deg,
            redshift,
            redshift_error,
        )
        return self.distances_for_cmb_velocity(ra_deg, dec_deg, velocity_kms, sigma_v_obs)

    def distances_for_cmb_velocity(
        self,
        ra_deg: np.ndarray,
        dec_deg: np.ndarray,
        velocity_kms: np.ndarray,
        sigma_v_obs_kms: np.ndarray | None = None,
    ) -> list[list[spec.DistanceSolution]]:
        if self._velocity is None:
            raise RuntimeError("CF4++ provider is not prepared")
        if len(ra_deg) == 0:
            return []
        if sigma_v_obs_kms is None:
            sigma_v_obs_kms = np.zeros(len(ra_deg), dtype=np.float64)

        nhat = astronomy.icrs_to_supergalactic_unit_vectors(ra_deg, dec_deg)
        distances_mph = np.linspace(0.0, self._d_max, self._n_steps, dtype=np.float64)
        residual = _model_velocity(distances_mph, nhat, self._velocity, box=self._box) - velocity_kms[:, None]
        roots = distance_roots_mph(distances_mph, residual)
        counts = [len(found) for found in roots]
        total = sum(counts)
        if total == 0:
            return [[] for _ in roots]

        positions = np.empty((total, 3), dtype=np.float64)
        directions = np.empty((total, 3), dtype=np.float64)
        distance_mph = np.empty(total, dtype=np.float64)
        slopes = np.empty(total, dtype=np.float64)
        sigma_obs = np.empty(total, dtype=np.float64)
        cursor = 0
        for index, found in enumerate(roots):
            count = len(found)
            if count == 0:
                continue
            directions[cursor : cursor + count] = nhat[index]
            sigma_obs[cursor : cursor + count] = sigma_v_obs_kms[index]
            for offset, (distance, slope) in enumerate(found):
                distance_mph[cursor + offset] = distance
                slopes[cursor + offset] = slope
                positions[cursor + offset] = distance * nhat[index]
            cursor += count

        velocity_std = self._velocity_std if self._velocity_std is not None else np.zeros_like(self._velocity)
        sampled = sample_cartesian(velocity_std, positions, box=self._box)
        sigma_grid = np.sqrt(np.sum((directions * sampled) ** 2, axis=1))
        sigma_tot = np.sqrt(sigma_obs**2 + sigma_grid**2 + self._sigma_v_nl**2)
        slope_per_mpc = np.maximum(np.abs(slopes) * self._h, _MIN_SLOPE_KMS_PER_MPC)
        e_distance = sigma_tot / slope_per_mpc
        distance_mpc = distance_mph / self._h

        solutions: list[list[spec.DistanceSolution]] = []
        cursor = 0
        for count in counts:
            solutions.append(
                [
                    spec.DistanceSolution(
                        distance_mpc=float(distance_mpc[cursor + offset]),
                        e_distance_mpc=float(e_distance[cursor + offset]),
                    )
                    for offset in range(count)
                ]
            )
            cursor += count
        return solutions


def _model_velocity(
    distances_mph: np.ndarray,
    nhat: np.ndarray,
    velocity: np.ndarray,
    *,
    box: float,
) -> np.ndarray:
    n_obj = nhat.shape[0]
    n_d = distances_mph.shape[0]
    positions = (distances_mph[None, :, None] * nhat[:, None, :]).reshape(n_obj * n_d, 3)
    sampled = sample_cartesian(velocity, positions, box=box)
    radial = np.einsum("ij,ij->i", sampled, np.repeat(nhat, n_d, axis=0))
    return 100.0 * distances_mph[None, :] + radial.reshape(n_obj, n_d)
