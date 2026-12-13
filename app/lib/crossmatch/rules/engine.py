from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from app.lib.crossmatch.rules.base import PairBatch, SubmitRule
from app.lib.crossmatch.rules.builtins import RULES

RulesMode = Literal["and", "or"]
AcceptMode = Literal["no_candidates", "exactly_one", "both"]


def parse_rules(raw: Mapping[str, Mapping[str, object]]) -> list[SubmitRule]:
    parsed: list[SubmitRule] = []
    for name, params in raw.items():
        rule_cls = RULES.get(name)
        if rule_cls is None:
            raise ValueError(f"unknown submit rule: {name}")
        parsed.append(rule_cls.model_validate(params))
    return parsed


def evaluate_rules(
    batch: PairBatch,
    rules: Sequence[tuple[str, SubmitRule]],
    rules_mode: RulesMode,
) -> tuple[NDArray[np.bool_], dict[str, NDArray[np.bool_]]]:
    if not rules:
        mask = np.ones(len(batch), dtype=np.bool_)
        return mask, {}

    per_rule: dict[str, NDArray[np.bool_]] = {}
    masks: list[NDArray[np.bool_]] = []
    for name, rule in rules:
        rule_mask = rule.evaluate(batch)
        per_rule[name] = rule_mask
        masks.append(rule_mask)

    stacked = np.stack(masks, axis=0)
    combined = stacked.all(axis=0) if rules_mode == "and" else stacked.any(axis=0)
    return combined, per_rule


def surviving_by_record(
    batch: PairBatch,
    combined_mask: NDArray[np.bool_],
) -> dict[str, list[int]]:
    survivors: dict[str, list[int]] = defaultdict(list)
    for record_id, pgc, keep in zip(batch.record_ids, batch.candidate_pgcs, combined_mask, strict=True):
        if keep:
            survivors[str(record_id)].append(int(pgc))
    return survivors


def rule_pass_for_survivor(
    batch: PairBatch,
    surviving_pgc: int | None,
    record_id: str,
    per_rule: Mapping[str, NDArray[np.bool_]],
) -> dict[str, bool]:
    if not per_rule:
        return {}
    if surviving_pgc is None:
        return dict.fromkeys(per_rule, False)
    for i, (rid, pgc) in enumerate(zip(batch.record_ids, batch.candidate_pgcs, strict=True)):
        if str(rid) == record_id and int(pgc) == surviving_pgc:
            return {name: bool(mask[i]) for name, mask in per_rule.items()}
    return dict.fromkeys(per_rule, False)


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
