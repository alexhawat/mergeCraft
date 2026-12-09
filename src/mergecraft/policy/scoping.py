"""Policy scope resolution — deterministic inheritance org → repo → path → symbol."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from typing import Literal

from mergecraft.classify.path_globs import path_full_matches_glob
from mergecraft.policy.schema import PolicyRule, RuleScope  # noqa: TC001

SourceLayer = Literal["org", "repo", "path", "symbol", "global"]

_LAYER_ORDER: dict[SourceLayer, int] = {
    "global": 0,
    "org": 1,
    "repo": 2,
    "path": 3,
    "symbol": 4,
}


@dataclass(frozen=True, slots=True)
class ScopeContext:
    """Runtime scope inputs for policy resolution."""

    org: str
    repo: str
    branch: str
    path: str
    language: str
    symbol: str | None = None


@dataclass(frozen=True, slots=True)
class EffectiveRule:
    """A rule that applies in the current scope, with its source layer."""

    rule: PolicyRule
    source_layer: SourceLayer

    @property
    def id(self) -> str:
        """Stable rule id — convenience alias for ``rule.id``."""
        return self.rule.id


def _source_layer(scope: RuleScope | None) -> SourceLayer:
    if scope is None:
        return "global"
    if scope.symbol is not None:
        return "symbol"
    if scope.path is not None:
        return "path"
    if scope.repo is not None:
        return "repo"
    if scope.org is not None:
        return "org"
    return "global"


def _scope_matches(
    scope: RuleScope | None,
    context: ScopeContext,
    *,
    unresolved: frozenset[str] = frozenset(),
) -> bool:
    """Return whether ``scope`` matches ``context``.

    A dimension named in ``unresolved`` is treated as matching: the caller could
    not resolve it for this run and over-approximating keeps the rule from
    silently failing open. The default resolves every dimension strictly, so
    every existing caller keeps its behaviour.
    """
    if scope is None:
        return True
    return _scope_fields_match(
        org=scope.org,
        repo=scope.repo,
        branch=scope.branch,
        path=scope.path,
        language=scope.language,
        symbol=scope.symbol,
        context=context,
        unresolved=unresolved,
    )


def _scope_fields_match(
    *,
    org: str | None,
    repo: str | None,
    branch: str | None,
    path: str | None,
    language: str | None,
    symbol: str | None,
    context: ScopeContext,
    unresolved: frozenset[str] = frozenset(),
) -> bool:
    """Return whether these raw scope fields match ``context``.

    ``org`` and ``repo`` compare case-insensitively (GitHub owner and repository
    names are). ``path`` reads the repo-path glob dialect shared with
    ``review.ignorePaths`` and declared Scope paths
    (:func:`~mergecraft.classify.path_globs.path_full_matches_glob`): ``*`` stays
    inside one segment and ``**`` spans zero or more directories.

    ``path`` is compared exactly as given. A rule's path was already normalised by
    ``RuleScope``; a waiver's was not, because normalising a waiver would widen a
    gate relaxation. Callers keep those two contracts visible instead of routing a
    waiver through ``RuleScope``.
    """
    if org is not None and "org" not in unresolved and org.casefold() != context.org.casefold():
        return False
    if repo is not None and "repo" not in unresolved and repo.casefold() != context.repo.casefold():
        return False
    if branch is not None and "branch" not in unresolved and branch != context.branch:
        return False
    if language is not None and "language" not in unresolved and language != context.language:
        return False
    if (
        path is not None
        and "path" not in unresolved
        and not path_full_matches_glob(path, context.path)
    ):
        return False
    if symbol is None:
        return True
    if "symbol" in unresolved:
        return True
    if context.symbol is None:
        return False
    return fnmatch.fnmatch(context.symbol, symbol)


def resolve_effective_rules(
    rules: list[PolicyRule],
    *,
    context: ScopeContext,
    unresolved: frozenset[str] = frozenset(),
) -> list[EffectiveRule]:
    """Return rules whose scope matches ``context``, ordered by inheritance depth.

    When multiple rules share the same ``id``, the deepest matching scope wins
    (org → repo → path → symbol).

    Args:
        rules (list[PolicyRule]): Every declared rule.
        context (ScopeContext): The dimension values this caller could resolve.
        unresolved (frozenset[str], optional): Dimensions the caller could not
            resolve. A rule that declares one of them matches, and the layer
            depth still comes from what the rule declares, so a symbol-layer
            rule stays deeper than a repo-layer rule. Defaults to an empty set,
            which resolves every dimension strictly.

    Returns:
        list[EffectiveRule]: One entry per effective rule id, deepest first.
    """
    effective = [
        EffectiveRule(rule=rule, source_layer=_source_layer(rule.scope))
        for rule in rules
        if _scope_matches(rule.scope, context, unresolved=unresolved)
    ]
    by_id: dict[str, EffectiveRule] = {}
    for entry in effective:
        existing = by_id.get(entry.rule.id)
        if (
            existing is None
            or _LAYER_ORDER[entry.source_layer] > _LAYER_ORDER[existing.source_layer]
        ):
            by_id[entry.rule.id] = entry
    return sorted(
        by_id.values(),
        key=lambda entry: (_LAYER_ORDER[entry.source_layer], entry.rule.id),
    )


__all__ = [
    "EffectiveRule",
    "ScopeContext",
    "SourceLayer",
    "resolve_effective_rules",
]
