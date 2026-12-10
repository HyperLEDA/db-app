import datetime
from typing import final

import numpy as np
import structlog
from astropy import table
from astropy import units as u

from app.catalogs import layer2
from app.lib.physics import distances as phys
from app.lib.physics import velocity as vel
from app.lib.storage import enums
from app.specs import fieldapi as fieldapi_spec
from app.tasks import layer2_common, logging

DEFAULT_E_MODULUS = u.Quantity(0.4, u.Unit("mag"))
CF4PP_METHOD = "CF4++"
TRGB_METHOD = "TRGB"
_CF4PP_BATCH = 10_000
_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)
_MPC = u.Unit("Mpc")
_DEG = u.Unit("deg")

_EMPTY = {
    "pgc": np.array([], dtype=np.int64),
    "method": np.array([], dtype=str),
    "d": u.Quantity([], _MPC),
    "e_d": u.Quantity([], _MPC),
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


def _modulus_sigma(em: u.Quantity, ep: u.Quantity) -> u.Quantity:
    measured_ok = np.isfinite(em) & np.isfinite(ep)
    sigma = u.Quantity(np.full(np.shape(em), np.nan), em.unit)
    if np.any(measured_ok):
        sigma[measured_ok] = phys.modulus_sigma(em[measured_ok], ep[measured_ok])
    invalid = ~(np.isfinite(sigma) & (sigma > 0 * em.unit))
    sigma[invalid] = DEFAULT_E_MODULUS.to(em.unit)
    return sigma


def aggregate_direct_distances(tbl: table.QTable) -> table.QTable:
    if len(tbl) == 0:
        return table.QTable(_EMPTY)

    kept = tbl[np.asarray(tbl["method_id"], dtype=str) != CF4PP_METHOD]
    if len(kept) == 0:
        return table.QTable(_EMPTY)
    kept = _without_compilations_that_have_primary(kept)
    if len(kept) == 0:
        return table.QTable(_EMPTY)

    work = table.QTable(kept, copy=True)
    work["sigma"] = _modulus_sigma(work["em_modulus"], work["ep_modulus"])
    work["w"] = 1.0 / work["sigma"] ** 2
    work["mod_w"] = work["modulus"] * work["w"]
    grouped = work.group_by(["pgc", "method_id"])
    sums = grouped["mod_w", "w"].groups.aggregate(np.sum)
    mean_modulus = sums["mod_w"] / sums["w"]
    sigma_mean = sums["w"] ** (-0.5)
    distance, e_distance = phys.modulus_to_distance(mean_modulus, sigma_mean)
    return table.QTable(
        {
            "pgc": grouped.groups.keys["pgc"],
            "method": grouped.groups.keys["method_id"],
            "d": distance,
            "e_d": e_distance,
        }
    )


def compute_cf4pp_distances(
    inputs: table.QTable,
    fieldapi_client: fieldapi_spec.FieldAPIClient,
) -> table.QTable:
    if len(inputs) == 0:
        return table.QTable(_EMPTY)

    z = vel.heliocentric_cz_to_z(inputs["cz"])
    e_z = vel.heliocentric_cz_to_z(inputs["e_cz"])
    ra_deg = np.asarray(inputs["ra"].to_value(_DEG), dtype=float)
    dec_deg = np.asarray(inputs["dec"].to_value(_DEG), dtype=float)
    z_vals = np.asarray(z.to_value(u.dimensionless_unscaled), dtype=float)
    e_z_vals = np.asarray(e_z.to_value(u.dimensionless_unscaled), dtype=float)
    pgcs = np.asarray(inputs["pgc"], dtype=np.int64)

    out_pgcs: list[int] = []
    distances: list[float] = []
    errors: list[float] = []
    for start in range(0, len(inputs), _CF4PP_BATCH):
        stop = start + _CF4PP_BATCH
        targets: list[fieldapi_spec.DistanceTarget] = []
        target_pgcs: list[int] = []
        for index in range(start, min(stop, len(inputs))):
            redshift = z_vals[index]
            redshift_error = e_z_vals[index]
            if not np.isfinite(redshift) or not np.isfinite(redshift_error):
                continue
            if redshift_error < 0.0 or redshift_error >= 10.0:
                continue
            if redshift <= -0.1 or redshift >= 10.0:
                continue
            targets.append(
                fieldapi_spec.DistanceTarget(
                    ra_deg=float(ra_deg[index]),
                    dec_deg=float(dec_deg[index]),
                    z=float(redshift),
                    e_z=float(redshift_error),
                )
            )
            target_pgcs.append(int(pgcs[index]))
        if not targets:
            continue
        solutions = fieldapi_client.calculate_cf4pp_distance(targets)
        for pgc, group in zip(target_pgcs, solutions, strict=True):
            if len(group) != 1:
                continue
            solution = group[0]
            if not np.isfinite(solution.distance_mpc) or solution.distance_mpc <= 0.0:
                continue
            if not np.isfinite(solution.e_distance_mpc) or solution.e_distance_mpc < 0.0:
                continue
            out_pgcs.append(pgc)
            distances.append(solution.distance_mpc)
            errors.append(solution.e_distance_mpc)

    if not out_pgcs:
        return table.QTable(_EMPTY)
    return table.QTable(
        {
            "pgc": np.asarray(out_pgcs, dtype=np.int64),
            "method": np.asarray([CF4PP_METHOD] * len(out_pgcs), dtype=str),
            "d": u.Quantity(distances, _MPC),
            "e_d": u.Quantity(errors, _MPC),
        }
    )


def select_preferred_distances(tbl: table.QTable) -> table.QTable:
    if len(tbl) <= 1:
        return tbl

    methods = np.asarray(tbl["method"], dtype=str)
    pgcs = np.asarray(tbl["pgc"], dtype=np.int64)
    rank = np.where(methods == TRGB_METHOD, 0, np.where(methods == CF4PP_METHOD, 2, 1))
    order = np.lexsort((methods, rank, pgcs))
    sorted_tbl = tbl[order]
    sorted_pgcs = np.asarray(sorted_tbl["pgc"], dtype=np.int64)
    _, first_idx = np.unique(sorted_pgcs, return_index=True)
    return sorted_tbl[np.sort(first_idx)]


def _combine(direct: table.QTable, cf4pp: table.QTable) -> table.QTable:
    if len(direct) == 0:
        combined = cf4pp
    elif len(cf4pp) == 0:
        combined = direct
    else:
        combined = table.vstack([direct, cf4pp])
    return select_preferred_distances(combined)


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
