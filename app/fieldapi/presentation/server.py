import http

import structlog

from app.fieldapi.presentation import interface
from app.lib.web import server
from app.specs import fieldapi as spec

logger = structlog.stdlib.get_logger()


class API:
    def __init__(self, actions: interface.Actions) -> None:
        self.actions = actions

    def list_datasets(self) -> server.APIOkResponse[spec.ListDatasetsResponse]:
        return server.APIOkResponse(data=self.actions.list_datasets())

    def sample(self, request: spec.SampleRequest) -> server.APIOkResponse[spec.SampleResponse]:
        return server.APIOkResponse(data=self.actions.sample(request))

    def calculate_distance(self, request: spec.DistanceRequest) -> server.APIOkResponse[spec.DistanceResponse]:
        return server.APIOkResponse(data=self.actions.calculate_distance(request))


class Server(server.WebServer):
    def __init__(
        self,
        actions: interface.Actions,
        config: server.ServerConfig,
        logger: structlog.stdlib.BoundLogger,
        auth_enabled: bool = True,
    ) -> None:
        api = API(actions)

        routes: list[server.Route] = [
            server.Route(
                "/v1/datasets",
                http.HTTPMethod.GET,
                api.list_datasets,
                "List configured spatial datasets.",
            ),
            server.Route(
                "/v1/sample",
                http.HTTPMethod.POST,
                api.sample,
                "Sample a spatial dataset at the given coordinates.",
                "Returns one value per coordinate in the same order as the request.",
            ),
            server.Route(
                "/v1/distance",
                http.HTTPMethod.POST,
                api.calculate_distance,
                "Invert a peculiar-velocity field for distance.",
                "Takes ICRS coordinates and heliocentric redshift. "
                "Returns every distance solution along the line of sight, in Mpc.",
            ),
        ]

        super().__init__(routes, config, logger, auth_enabled=auth_enabled)
