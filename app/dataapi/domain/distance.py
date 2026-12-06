from typing import final

from app.specs import dataapi as spec
from app.specs import fieldapi as fieldapi_spec


@final
class Distance:
    def __init__(self, fieldapi_client: fieldapi_spec.FieldAPIClient) -> None:
        self._fieldapi_client = fieldapi_client

    def calculate(self, targets: list[spec.DistanceQueryTarget]) -> list[spec.DistanceAtTarget]:
        if not targets:
            return []

        key_to_index: dict[tuple[float, float, float, float], int] = {}
        unique: list[fieldapi_spec.DistanceTarget] = []
        query_indexes: list[int] = []
        for target in targets:
            key = (target.coordinate.ra, target.coordinate.dec, target.z, target.e_z)
            if key not in key_to_index:
                key_to_index[key] = len(unique)
                unique.append(
                    fieldapi_spec.DistanceTarget(
                        ra_deg=target.coordinate.ra,
                        dec_deg=target.coordinate.dec,
                        z=target.z,
                        e_z=target.e_z,
                    )
                )
            query_indexes.append(key_to_index[key])

        distances = self._fieldapi_client.calculate_cf4pp_distance(unique)
        return [
            spec.DistanceAtTarget(
                solutions=[
                    spec.CalculatedDistanceSolution(
                        distance_mpc=solution.distance_mpc,
                        e_distance_mpc=solution.e_distance_mpc,
                    )
                    for solution in distances[index]
                ]
            )
            for index in query_indexes
        ]
