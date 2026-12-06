"""Tax codes: what each one means, and where its rate comes from.

A tax code never holds a rate (audit §21.2, A12). It names a kind of tax and,
for VAT, how a supply is treated, or, for withholding tax, the category the
compliance rules know it by. Its rate is read on the day it's needed from
where the codebase already keeps rates, each effective-dated and sourced:

- VAT, standard: the approved rule set in force in the transaction tax engine
  (resolve_indirect_tax_rule_set); while none is registered for the country,
  the standard rate invoices and bills charge (app.domain.accounting.vat).
- VAT, zero-rated: 0% by definition. Exempt and out of scope: no VAT.
- Withholding tax: the category's rate in the compliance rule version in
  force (resolve_rule_version).

Where none of these has a rate for the country on the date, resolving says
so (RateStatus.UNAVAILABLE) and gives the reason; it never falls back to a
figure of its own.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from app.compliance.engine.indirect_tax import IndirectTaxRuleSet, TaxTreatment
from app.compliance.engine.registry import resolve_indirect_tax_rule_set
from app.compliance.multicountry import get_country_profile
from app.compliance.resolver import resolve_rule_version, wht_categories
from app.domain.accounting.vat import STANDARD_VAT_RATE_SOURCES, standard_vat_rate_ppm


class TaxKind(StrEnum):
    VAT = "vat"
    WHT = "wht"


# The posting roles (app.services.posting_account_mappings) a code of each
# kind posts to, on a purchase and on a sale: its GL accounts are whatever
# the organisation maps those roles to.
PURCHASE_ROLES: dict[TaxKind, frozenset[str]] = {
    TaxKind.VAT: frozenset({"VAT_INPUT"}),  # VAT paid to suppliers, to reclaim
    TaxKind.WHT: frozenset({"WHT_PAYABLE"}),  # withheld from a supplier, owed to the authority
}
SALES_ROLES: dict[TaxKind, frozenset[str]] = {
    TaxKind.VAT: frozenset({"VAT_OUTPUT"}),  # VAT charged to customers, owed to the authority
    TaxKind.WHT: frozenset({"WHT_RECEIVABLE"}),  # withheld by a customer, a credit to claim
}
DEFAULT_PURCHASE_ROLE = {TaxKind.VAT: "VAT_INPUT", TaxKind.WHT: "WHT_PAYABLE"}
DEFAULT_SALES_ROLE = {TaxKind.VAT: "VAT_OUTPUT", TaxKind.WHT: "WHT_RECEIVABLE"}

VAT_TREATMENTS: tuple[TaxTreatment, ...] = tuple(TaxTreatment)


class RateStatus(StrEnum):
    SOURCED = "sourced"  # a rate from the engine, the VAT table or a rule version
    BY_TREATMENT = "by_treatment"  # zero-rated, exempt or out of scope: no rate to look up
    UNAVAILABLE = "unavailable"  # nothing in the codebase sources a rate here


class RateSource(StrEnum):
    TRANSACTION_TAX_ENGINE = "transaction_tax_engine"
    STANDARD_VAT_RATES = "standard_vat_rates"
    COMPLIANCE_RULE_VERSION = "compliance_rule_version"


@dataclass(frozen=True, slots=True)
class RateComponent:
    code: str
    name: str
    rate_ppm: int
    compound_on_previous: bool = False


@dataclass(frozen=True, slots=True)
class ResolvedRate:
    status: RateStatus
    # The one rate charged, where there is one: None when unavailable, or
    # when an engine rule set charges several components (see components).
    rate_ppm: int | None
    components: tuple[RateComponent, ...]
    source: RateSource | None
    rule_set_id: str | None
    reference: str  # where the rate comes from, or why there isn't one


def validate_definition(
    kind: TaxKind,
    *,
    treatment: str | None,
    rule_category: str | None,
    purchase_role: str,
    sales_role: str,
) -> None:
    """Raise ValueError unless the fields make a code of this kind: a VAT code
    has a treatment and no category, a withholding-tax code a category its
    rules know and no treatment, and each posts to its kind's roles."""
    if kind is TaxKind.VAT:
        if treatment not in {item.value for item in VAT_TREATMENTS}:
            allowed = ", ".join(item.value for item in VAT_TREATMENTS)
            raise ValueError(f"a VAT code needs a treatment: one of {allowed}")
        if rule_category is not None:
            raise ValueError("a VAT code has no withholding tax category")
    else:
        if treatment is not None:
            raise ValueError("a withholding tax code has no VAT treatment")
        known = wht_categories()
        if rule_category not in known:
            raise ValueError(
                "a withholding tax code needs a category the compliance rules source a "
                f"rate for: one of {', '.join(known)}"
            )
    if purchase_role not in PURCHASE_ROLES[kind]:
        raise ValueError(f"a {kind.value} code can't post purchases to {purchase_role}")
    if sales_role not in SALES_ROLES[kind]:
        raise ValueError(f"a {kind.value} code can't post sales to {sales_role}")


def _sources_text(rule_set: IndirectTaxRuleSet) -> str:
    cited = set(rule_set.cited_sources())
    titles = [f"{s.title} ({s.reference})" for s in rule_set.sources if s.id in cited]
    return "; ".join(titles) or rule_set.id


def _resolve_vat(
    treatment: TaxTreatment,
    country_code: str,
    on: date,
    indirect_rule_sets: Sequence[IndirectTaxRuleSet] | None,
) -> ResolvedRate:
    if treatment is TaxTreatment.ZERO_RATED:
        return ResolvedRate(
            RateStatus.BY_TREATMENT, 0, (), None, None, "Zero-rated: taxable at 0%."
        )
    if treatment is TaxTreatment.EXEMPT:
        return ResolvedRate(RateStatus.BY_TREATMENT, 0, (), None, None, "Exempt: no VAT charged.")
    if treatment is TaxTreatment.OUT_OF_SCOPE:
        return ResolvedRate(
            RateStatus.BY_TREATMENT, 0, (), None, None, "Out of scope: no VAT charged."
        )
    try:
        rule_set = resolve_indirect_tax_rule_set(
            country_code, TaxKind.VAT.value, on, rule_sets=indirect_rule_sets
        )
    except ValueError:  # TaxConfigurationError: nothing approved in force
        pass
    else:
        components = tuple(
            RateComponent(c.code, c.name, c.rate_ppm, c.compound_on_previous)
            for c in rule_set.components
        )
        single = components[0].rate_ppm if len(components) == 1 else None
        return ResolvedRate(
            RateStatus.SOURCED,
            single,
            components,
            RateSource.TRANSACTION_TAX_ENGINE,
            rule_set.id,
            f"Transaction tax rule set {rule_set.id}: {_sources_text(rule_set)}",
        )
    standard = standard_vat_rate_ppm(country_code, on)
    if standard is not None:
        return ResolvedRate(
            RateStatus.SOURCED,
            standard,
            (RateComponent("VAT", "VAT", standard),),
            RateSource.STANDARD_VAT_RATES,
            None,
            f"Standard VAT rate: {STANDARD_VAT_RATE_SOURCES[country_code]}",
        )
    name = get_country_profile(country_code).name
    return ResolvedRate(
        RateStatus.UNAVAILABLE,
        None,
        (),
        None,
        None,
        f"No sourced standard VAT rate for {name} on {on.isoformat()}.",
    )


def _resolve_wht(category: str, country_code: str, on: date) -> ResolvedRate:
    name = get_country_profile(country_code).name
    try:
        version = resolve_rule_version(country_code, on)
    except ValueError:
        return ResolvedRate(
            RateStatus.UNAVAILABLE,
            None,
            (),
            None,
            None,
            f"No withholding tax rules for {name} on {on.isoformat()}.",
        )
    for entry in version.wht.categories:
        if entry.category == category:
            return ResolvedRate(
                RateStatus.SOURCED,
                entry.rate_ppm,
                (RateComponent("WHT", f"Withholding tax ({category})", entry.rate_ppm),),
                RateSource.COMPLIANCE_RULE_VERSION,
                version.id,
                f"Compliance rule version {version.id}, withholding tax on {category}",
            )
    return ResolvedRate(
        RateStatus.UNAVAILABLE,
        None,
        (),
        None,
        version.id,
        f"Rule version {version.id} has no withholding tax rate for {category}.",
    )


def resolve_rate(
    kind: TaxKind,
    *,
    treatment: str | None,
    rule_category: str | None,
    country_code: str,
    on: date,
    indirect_rule_sets: Sequence[IndirectTaxRuleSet] | None = None,
) -> ResolvedRate:
    """The rate a code of this definition carries in the country on the date.
    `indirect_rule_sets` replaces the engine's registry (for tests).
    Raises ValueError for a country that isn't catalogued."""
    country = get_country_profile(country_code).code
    if kind is TaxKind.VAT:
        if treatment is None:
            raise ValueError("a VAT code needs a treatment")
        return _resolve_vat(TaxTreatment(treatment), country, on, indirect_rule_sets)
    if rule_category is None:
        raise ValueError("a withholding tax code needs a category")
    return _resolve_wht(rule_category, country, on)
