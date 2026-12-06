import atexit
import sys
from collections.abc import Sequence

import psycopg
import structlog
from psycopg import sql
from psycopg.types import enum
from testcontainers import postgres as pgcontainer

from app.lib.storage import postgres
from tests.lib import web

logger: structlog.stdlib.BoundLogger = structlog.get_logger()

_test_storage: "PostgresTestStorage | None" = None


def exit_handler():
    global _test_storage
    if _test_storage is not None:
        logger.info("Stopping postgres container")
        _test_storage.stop()


def debug_enabled() -> bool:
    try:
        if sys.gettrace() is not None:
            return True
    except AttributeError:
        pass

    try:
        if sys.monitoring.get_tool(sys.monitoring.DEBUGGER_ID) is not None:
            return True
    except AttributeError:
        pass

    return False


class PostgresTestStorage:
    def __init__(
        self,
        migrations_dir: str,
        enum_registry: Sequence[tuple[type[enum.Enum], str]] = (),
    ) -> None:
        self.need_new_container = not debug_enabled()

        if self.need_new_container:
            self.config = self._init_new_container()
        else:
            self.config = postgres.PgStorageConfig(
                endpoint="localhost",
                port=6432,
                user="hyperleda",
                password="password",
                dbname="hyperleda",
            )

        self.storage = postgres.PgStorage(self.config, logger, enum_registry)

        self.migrations_dir = migrations_dir

    def _init_new_container(self) -> postgres.PgStorageConfig:
        self.port = web.find_free_port()
        logger.info("Initializing postgres container", port=self.port)
        try:
            self.container = pgcontainer.PostgresContainer(
                "postgis/postgis:17-3.5-alpine@sha256:f63cf3c8acfd305a5b33d34b2667509b53465924999fe2ec276166080c16319b",
                port=5432,
                user="hyperleda",
                password="password",
                dbname="hyperleda",
            ).with_bind_ports(5432, self.port)
        except Exception as e:
            raise RuntimeError("Failed to start postgres container. Did you forget to start Docker daemon?") from e

        return postgres.PgStorageConfig(
            endpoint="localhost",
            port=self.port,
            user="hyperleda",
            password="password",
            dbname="hyperleda",
        )

    @staticmethod
    def get(enum_registry: Sequence[tuple[type[enum.Enum], str]] = ()) -> "PostgresTestStorage":
        """
        Obtains Postgres storage object that may be used for testing.

        It is made efficiently - if the storage was already created (using this function)
        it will not be created again but reused to save time. This requires the caller to clear the
        storage themselves when they need it (by calling `clear()` function of the return value
        of this function).

        Usually caller does not need to stop the containers manually - it will be stopped once the
        process stops (if it happens gracefully, of course).
        """
        global _test_storage
        if _test_storage is None:
            _test_storage = PostgresTestStorage("postgres/migrations", enum_registry)
            logger.info("Starting postgres container")
            _test_storage.start()

            atexit.register(exit_handler)

        return _test_storage

    def clear(self):
        if not self.need_new_container:
            return

        self.storage.exec("TRUNCATE distance.data CASCADE")
        self.storage.exec("TRUNCATE distance.calibrations CASCADE")
        self.storage.exec("TRUNCATE distance.methods CASCADE")
        self.storage.exec(
            """
            INSERT INTO distance.methods (id, indicator, title, description)
            VALUES (
                'CF4++',
                'redshift',
                'CF4++ peculiar velocity reconstruction',
                'Distance derived from redshift and the CF4++ HMC peculiar velocity '
                'field reconstruction (Courtois et al. 2025)'
            )
            ON CONFLICT (id) DO NOTHING
            """
        )
        self.storage.exec("TRUNCATE common.bib CASCADE")
        self.storage.exec("TRUNCATE common.pgc_changes")
        self.storage.exec("TRUNCATE layer0.tables CASCADE")
        tables = self.storage.query("""
            SELECT table_name 
            FROM information_schema.tables 
            WHERE table_schema = 'rawdata'
            """)
        for table in tables:
            self.storage.exec(
                sql.SQL("DROP TABLE {}.{} CASCADE").format(
                    sql.Identifier("rawdata"), sql.Identifier(table["table_name"])
                )
            )

        for table in self.storage.query(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_schema = 'layer2' OR table_schema = 'layer0'"
        ):
            try:
                self.storage.exec(f"TRUNCATE {table['table_schema']}.{table['table_name']} CASCADE")
            except psycopg.Error as e:
                logger.warning(
                    "truncate skipped", schema=table["table_schema"], table=table["table_name"], error=str(e)
                )

        self.storage.exec("INSERT INTO layer2.last_update (dt, catalog) VALUES (to_timestamp(0), 'redshift')")
        self.storage.exec("INSERT INTO layer2.last_update (dt, catalog) VALUES (to_timestamp(0), 'morphology')")
        self.storage.exec("INSERT INTO layer2.last_update (dt, catalog) VALUES (to_timestamp(0), 'objects')")
        self.storage.exec("INSERT INTO layer2.last_update (dt, catalog) VALUES (to_timestamp(0), 'geometry')")
        self.storage.exec("INSERT INTO layer2.last_update (dt, catalog) VALUES (to_timestamp(0), 'photometry')")
        self.storage.exec(
            "INSERT INTO layer2.last_update (dt, catalog) VALUES (to_timestamp(0), 'corrected_photometry')"
        )
        self.storage.exec("INSERT INTO layer2.last_update (dt, catalog) VALUES (to_timestamp(0), 'distance')")

    def get_storage(self) -> postgres.PgStorage:
        return self.storage

    def start(self):
        if self.need_new_container:
            self.container.start()
            postgres.apply(self.config)
        self.storage.connect()

    def stop(self):
        self.storage.disconnect()
        if self.need_new_container:
            self.container.stop()
