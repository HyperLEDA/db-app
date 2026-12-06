import datetime
import math
from typing import final

import numpy as np
import structlog
from astropy import table

from app.catalogs import layer2
from app.lib import astronomy
from app.lib.storage import enums
from app.specs import fieldapi as fieldapi_spec
from app.tasks import layer2_common, logging

DEFAULT_E_MODULUS = 0.4
CF4PP_METHOD = "CF4++"
_CF4PP_BATCH = 10_000
_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)

_EMPTY = {
    "pgc": np.array([], dtype=np.int64),
    "method": np.array([], dtype=str),
    "d": np.array([], dtype=np.float64),
    "e_d": np.array([], dtype=np.float64),
}


def _without_compilations_that_have_primary(tbl: table.QTable) -> table.QTable:
    datatype = np.asarray(tbl["datatype"])
    is_compilation = datatype == enums.DataType.COMPILATION.value
    if not np.any(is_compilation):
        return tbl

    pgc = np.asarray(tbl["pgc"], dtype=np.int64)
    _, method_codes = np.unique(np.asarray(tbl["method_id"], dtype=str), return_inverse=True)
    key = pgc * np.int64(int(method_codes.max()) + 1) + method_codes.astype(np.int64)
    has_primary = np.isin(key, key[~is_compilation])
    return tbl[~is_compilation | ~has_primary]


def _modulus_sigma(em: np.ndarray, ep: np.ndarray, scatter: np.ndarray) -> np.ndarray:
    measured = np.where(np.isfinite(em) & np.isfinite(ep), 0.5 * (em + ep), np.nan)
    sigma = np.full(measured.shape, np.nan, dtype=np.float64)
    both = np.isfinite(measured) & np.isfinite(scatter)
    sigma = np.where(both, np.maximum(measured, scatter), sigma)
    only_measured = np.isfinite(measured) & ~np.isfinite(scatter)
    sigma = np.where(only_measured, measured, sigma)
    only_scatter = ~np.isfinite(measured) & np.isfinite(scatter)
    sigma = np.where(only_scatter, scatter, sigma)
    return np.where(np.isfinite(sigma) & (sigma > 0.0), sigma, DEFAULT_E_MODULUS)


def _average_by_pgc_method(
    pgc: np.ndarray,
    method: np.ndarray,
    modulus: np.ndarray,
    sigma: np.ndarray,
) -> table.QTable:
    method_labels, method_codes = np.unique(np.asarray(method, dtype=str), return_inverse=True)
    order = np.lexsort((method_codes, pgc))
    pgc_sorted = pgc[order]
    method_sorted = method_codes[order]
    weight = 1.0 / sigma[order] ** 2
    weighted_modulus = modulus[order] * weight
    change = np.empty(len(order), dtype=bool)
    change[0] = True
    if len(order) > 1:
        change[1:] = (pgc_sorted[1:] != pgc_sorted[:-1]) | (method_sorted[1:] != method_sorted[:-1])
    starts = np.flatnonzero(change)
    sum_weight = np.add.reduceat(weight, starts)
    mean_modulus = np.add.reduceat(weighted_modulus, starts) / sum_weight
    sigma_mean = sum_weight**-0.5
    distance = 10.0 ** ((mean_modulus - 25.0) / 5.0)
    e_distance = distance * np.sinh((np.log(10.0) / 5.0) * sigma_mean)
    return table.QTable(
        {
            "pgc": pgc_sorted[starts],
            "method": method_labels[method_sorted[starts]],
            "d": distance,
            "e_d": e_distance,
        }
    )


def aggregate_direct_distances(tbl: table.QTable) -> table.QTable:
    if len(tbl) == 0:
        return table.QTable(_EMPTY)

    kept = tbl[np.asarray(tbl["method_id"], dtype=str) != CF4PP_METHOD]
    if len(kept) == 0:
        return table.QTable(_EMPTY)
    kept = _without_compilations_that_have_primary(kept)
    if len(kept) == 0:
        return table.QTable(_EMPTY)

    em = np.ma.filled(np.ma.asarray(kept["em_modulus"], dtype=float), np.nan).astype(float, copy=False)
    ep = np.ma.filled(np.ma.asarray(kept["ep_modulus"], dtype=float), np.nan).astype(float, copy=False)
    scatter = np.ma.filled(np.ma.asarray(kept["scatter"], dtype=float), np.nan).astype(float, copy=False)
    return _average_by_pgc_method(
        np.asarray(kept["pgc"], dtype=np.int64),
        np.asarray(kept["method_id"], dtype=str),
        np.asarray(kept["modulus"], dtype=float),
        _modulus_sigma(em, ep, scatter),
    )


def compute_cf4pp_distances(
    inputs: table.QTable,
    fieldapi_client: fieldapi_spec.FieldAPIClient,
) -> table.QTable:
    if len(inputs) == 0:
        return table.QTable(_EMPTY)

    c_kms = astronomy.to(astronomy.const("c"), "km/s")
    pgcs: list[int] = []
    distances: list[float] = []
    errors: list[float] = []
    for start in range(0, len(inputs), _CF4PP_BATCH):
        chunk = inputs[start : start + _CF4PP_BATCH]
        targets: list[fieldapi_spec.DistanceTarget] = []
        target_pgcs: list[int] = []
        for pgc, ra, dec, cz, e_cz in zip(
            chunk["pgc"], chunk["ra"], chunk["dec"], chunk["cz"], chunk["e_cz"], strict=True
        ):
            z = float(cz) / c_kms
            e_z = float(e_cz) / c_kms
            if not math.isfinite(z) or not math.isfinite(e_z) or e_z < 0.0 or e_z >= 10.0:
                continue
            if z <= -0.1 or z >= 10.0:
                continue
            targets.append(
                fieldapi_spec.DistanceTarget(
                    ra_deg=float(ra),
                    dec_deg=float(dec),
                    z=z,
                    e_z=e_z,
                )
            )
            target_pgcs.append(int(pgc))
        if not targets:
            continue
        solutions = fieldapi_client.calculate_cf4pp_distance(targets)
        for pgc, group in zip(target_pgcs, solutions, strict=True):
            if len(group) != 1:
                continue
            solution = group[0]
            if not math.isfinite(solution.distance_mpc) or solution.distance_mpc <= 0.0:
                continue
            if not math.isfinite(solution.e_distance_mpc) or solution.e_distance_mpc <= 0.0:
                continue
            pgcs.append(pgc)
            distances.append(solution.distance_mpc)
            errors.append(solution.e_distance_mpc)

    if not pgcs:
        return table.QTable(_EMPTY)
    return table.QTable(
        {
            "pgc": np.asarray(pgcs, dtype=np.int64),
            "method": np.asarray([CF4PP_METHOD] * len(pgcs), dtype=str),
            "d": np.asarray(distances, dtype=np.float64),
            "e_d": np.asarray(errors, dtype=np.float64),
        }
    )


def _combine(direct: table.QTable, cf4pp: table.QTable) -> table.QTable:
    if len(direct) == 0:
        return cf4pp
    if len(cf4pp) == 0:
        return direct
    return table.vstack([direct, cf4pp])


@final
class Layer2ImportDistanceTask(layer2_common.Layer2CatalogImportTask):
    def __init__(
        self,
        logger: structlog.stdlib.BoundLogger,
        batch_size: int = 100000,
        dry_run: bool = False,
        silent: bool = False,
        since: datetime.datetime | str | None = None,
        cleanup_orphans: bool = True,
    ) -> None:
        super().__init__(
            logger,
            batch_size=batch_size,
            dry_run=dry_run,
            silent=silent,
            since=since,
            cleanup_orphans=cleanup_orphans,
        )

    @classmethod
    def name(cls) -> str:
        return "layer2-import-distance"

    def run(self) -> None:
        last_update_dt = self.start_run(layer2.Catalog.DISTANCE)
        full_scan = self.since is not None and self.since <= _EPOCH

        self.log.info(
            "Starting Layer 2 distance import",
            last_update=last_update_dt.ctime(),
            dry_run=self.dry_run,
            cleanup_orphans=self.cleanup_orphans,
            full_scan=full_scan,
        )

        objects_to_save = 0
        for offset, pgcs in self.repository.iter_distance_changed_pgc_batches(
            last_update_dt,
            batch_size=self.batch_size,
            full_scan=full_scan,
        ):
            with layer2_common.trace_batch(self.name(), offset=offset, input_size=len(pgcs)) as span:
                direct = aggregate_direct_distances(self.repository.get_distance_records_for_pgcs(pgcs))
                cf4pp = compute_cf4pp_distances(
                    self.repository.get_cf4pp_inputs_for_pgcs(pgcs),
                    self.fieldapi_client,
                )
                combined = _combine(direct, cf4pp)
                saved = len(combined)
                objects_to_save += saved
                if not self.dry_run:
                    self.repository.save("layer2.distance", combined, delete_pgcs=pgcs)
                span.set_attribute("batch.objects_saved", saved)
                span.set_attribute("batch.total_processed", objects_to_save)
            self.log.info(
                "Processed batch",
                last_pgc=offset,
                batch_size=len(pgcs),
                total_processed=objects_to_save,
            )

        orphans_to_delete = self.finalize_catalog(layer2.Catalog.DISTANCE)
        self.log.info("Layer 2 distance import completed", last_update=last_update_dt.ctime())

        if not self.silent:
            logging.print_table(
                ("Description", "Count"),
                layer2_common.import_summary_rows(objects_to_save, orphans_to_delete, dry_run=self.dry_run),
            )
