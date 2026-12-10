from dataclasses import dataclass
from typing import final

from app.dataapi import repository
from app.lib.physics import photometry as phys
from app.specs import dataapi as spec
from app.specs import fieldapi as fieldapi_spec


@dataclass(frozen=True)
class ReddeningQuery:
    photsys: str
    coordinate: spec.J2000Coordinate


@dataclass(frozen=True)
class _FilterCoefficient:
    filter: str
    lambda_eff: float
    a_ebv: float


def _coefficients_for_system(photsys: str, r_v: str) -> list[_FilterCoefficient]:
    return sorted(
        [
            _FilterCoefficient(filter=filt, lambda_eff=lambda_eff, a_ebv=values[r_v])
            for system, filt, lambda_eff, values in phys.F99_REDDENING_COEFFICIENTS
            if system == photsys and r_v in values
        ],
        key=lambda item: item.lambda_eff,
    )


@final
class Reddening:
    def __init__(
        self,
        repo: repository.Repository,
        fieldapi_client: fieldapi_spec.FieldAPIClient,
        r_v: str = phys.DEFAULT_R_V,
    ) -> None:
        self._repo = repo
        self._fieldapi_client = fieldapi_client
        self._r_v = r_v

    def a_ebv_by_filter(self, photsys: str) -> dict[str, float]:
        return {coefficient.filter: coefficient.a_ebv for coefficient in _coefficients_for_system(photsys, self._r_v)}

    def calculate(self, queries: list[ReddeningQuery]) -> list[spec.ReddeningAtPosition]:
        if not queries:
            return []

        coord_key_to_index: dict[tuple[float, float], int] = {}
        unique_coords: list[fieldapi_spec.SkyCoordinate] = []
        query_coord_indices: list[int] = []
        for query in queries:
            key = (query.coordinate.ra, query.coordinate.dec)
            if key not in coord_key_to_index:
                coord_key_to_index[key] = len(unique_coords)
                unique_coords.append(
                    fieldapi_spec.SkyCoordinate(ra_deg=query.coordinate.ra, dec_deg=query.coordinate.dec)
                )
            query_coord_indices.append(coord_key_to_index[key])

        ebv_values = self._fieldapi_client.sample_sfd_ebv(unique_coords)

        photsys_coefficients: dict[str, list[_FilterCoefficient]] = {}
        for query in queries:
            if query.photsys not in photsys_coefficients:
                photsys_coefficients[query.photsys] = _coefficients_for_system(query.photsys, self._r_v)

        results: list[spec.ReddeningAtPosition] = []
        for query, coord_index in zip(queries, query_coord_indices, strict=True):
            ebv = ebv_values[coord_index]
            coefficients = photsys_coefficients[query.photsys]
            results.append(
                spec.ReddeningAtPosition(
                    ebv=ebv,
                    filters=[
                        spec.ReddeningFilterValue(
                            filter=coefficient.filter,
                            wavelength=coefficient.lambda_eff,
                            a=coefficient.a_ebv * ebv,
                        )
                        for coefficient in coefficients
                    ],
                )
            )
        return results

    def list_references(self) -> spec.ListReddeningReferencesResponse:
        system_ids = sorted(
            {photsys for photsys, _filt, _lambda_eff, values in phys.F99_REDDENING_COEFFICIENTS if self._r_v in values}
        )
        systems = self._repo.list_photometric_systems(system_ids)
        return spec.ListReddeningReferencesResponse(
            systems=[
                spec.ReddeningPhotometricSystem(id=system.id, description=system.description) for system in systems
            ]
        )
