from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Literal

import numpy as np
import numpy.typing as npt

from app.lib.crossmatch.rules import base, builtins

RulesMode = Literal["and", "or"]
AcceptMode = Literal["no_candidates", "exactly_one", "both"]


def parse_rules(raw: Mapping[str, Mapping[str, object]]) -> list[base.SubmitRule]:
    parsed: list[base.SubmitRule] = []
    for name, params in raw.items():
        rule_cls = builtins.RULES.get(name)
        if rule_cls is None:
            raise ValueError(f"unknown submit rule: {name}")
        parsed.append(rule_cls.model_validate(params))
    return parsed


def evaluate_rules(
    batch: base.PairBatch,
    rules: Sequence[tuple[str, base.SubmitRule]],
    rules_mode: RulesMode,
) -> tuple[npt.NDArray[np.bool_], dict[str, npt.NDArray[np.bool_]]]:
    if not rules:
        mask = np.ones(len(batch), dtype=np.bool_)
        return mask, {}

    per_rule: dict[str, npt.NDArray[np.bool_]] = {}
    masks: list[npt.NDArray[np.bool_]] = []
    for name, rule in rules:
        rule_mask = rule.evaluate(batch)
        per_rule[name] = rule_mask
        masks.append(rule_mask)

    stacked = np.stack(masks, axis=0)
    combined = stacked.all(axis=0) if rules_mode == "and" else stacked.any(axis=0)
    return combined, per_rule


def surviving_by_record(
    batch: base.PairBatch,
    combined_mask: npt.NDArray[np.bool_],
) -> dict[str, list[int]]:
    survivors: dict[str, list[int]] = defaultdict(list)
    for record_id, pgc, keep in zip(
        batch.record_ids.tolist(), batch.candidate_pgcs.tolist(), combined_mask.tolist(), strict=True
    ):
        if keep:
            bucket = survivors[record_id]
            if pgc not in bucket:
                bucket.append(pgc)
    return survivors


def build_pair_index(batch: base.PairBatch) -> dict[tuple[str, int], int]:
    return {
        (record_id, pgc): idx
        for idx, (record_id, pgc) in enumerate(
            zip(batch.record_ids.tolist(), batch.candidate_pgcs.tolist(), strict=True)
        )
    }


def rule_pass_for_survivor(
    surviving_pgc: int | None,
    record_id: str,
    per_rule: Mapping[str, npt.NDArray[np.bool_]],
    pair_index: Mapping[tuple[str, int], int],
) -> dict[str, bool]:
    if not per_rule:
        return {}
    if surviving_pgc is None:
        return dict.fromkeys(per_rule, False)
    idx = pair_index.get((record_id, surviving_pgc))
    if idx is None:
        return dict.fromkeys(per_rule, False)
    return {name: bool(mask[idx]) for name, mask in per_rule.items()}


def accept_outcome(surviving_count: int, accept_mode: AcceptMode) -> str | None:
    if surviving_count == 0:
        if accept_mode in ("no_candidates", "both"):
            return "new"
        return None
    if surviving_count == 1:
        if accept_mode in ("exactly_one", "both"):
            return "existing"
        return None
    return None
