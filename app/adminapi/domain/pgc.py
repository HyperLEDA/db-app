from typing import final

from app.adminapi import repository
from app.lib.web.errors import NotFoundError
from app.specs import adminapi as spec


@final
class PgcManager:
    def __init__(self, repo: repository.Repository) -> None:
        self._repo = repo

    def merge_pgcs(self, r: spec.MergePgcsRequest) -> spec.MergePgcsResponse:
        all_pgcs = [pgc for merge in r.merges for pgc in (merge.target_pgc, *merge.source_pgcs)]
        existing = self._repo.get_existing_pgcs(all_pgcs)
        for pgc in all_pgcs:
            if pgc not in existing:
                raise NotFoundError(entity_name="pgc", entity=str(pgc))

        merges = [(merge.target_pgc, list(merge.source_pgcs)) for merge in r.merges]
        with self._repo.with_tx():
            reassigned_records = self._repo.merge_pgcs(merges)

        return spec.MergePgcsResponse(reassigned_records=reassigned_records, merges=len(merges))
