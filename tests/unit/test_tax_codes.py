"""Tax codes hold no rate: each resolves from where the codebase already keeps
rates, and says so when nothing sources one. Engine figures are fictional."""

from datetime import date

import pytest

from app.compliance.engine.indirect_tax import IndirectTaxComponent, IndirectTaxRuleSet
from app.compliance.engine.rules import RuleSetStatus
from app.compliance.resolver import wht_categories
from app.compliance.versions.ng_2026_1 import NG_2026_1
from app.domain.accounting.tax_codes import (
    DEFAULT_PURCHASE_ROLE,
    DEFAULT_SALES_ROLE,
    RateSource,
    RateStatus,
    TaxKind,
    resolve_rate,
    validate_definition,
)
from app.domain.accounting.vat import (
    STANDARD_VAT_RATE_SOURCES,
    STANDARD_VAT_RATES_PPM,
    standard_vat_rate_ppm,
)
from app.models.tax_code import TaxCode
from tests.unit.tax_engine_fixtures import APPROVED, HALF_UP, SOURCE

ON = date(2026, 12, 6)


def _vat(treatment: str, country: str = "NG", on: date = ON, **kwargs: object):
    return resolve_rate(
        TaxKind.VAT, treatment=treatment, rule_category=None, country_code=country, on=on, **kwargs
    )


def _wht(category: str, country: str = "NG", on: date = ON):
    return resolve_rate(
        TaxKind.WHT, treatment=None, rule_category=category, country_code=country, on=on
    )


def test_the_tax_code_table_has_no_rate_column() -> None:
    assert not [c.name for c in TaxCode.__table__.columns if "rate" in c.name]


def test_standard_vat_is_the_rate_invoices_charge_with_its_source() -> None:
    rate = _vat("standard")
    assert rate.status is RateStatus.SOURCED
    assert rate.source is RateSource.STANDARD_VAT_RATES
    assert rate.rate_ppm == standard_vat_rate_ppm("NG", ON)
    assert rate.rate_ppm is not None
    assert STANDARD_VAT_RATE_SOURCES["NG"] in rate.reference


def test_standard_vat_before_the_sourced_rate_took_effect_has_no_rate() -> None:
    first_effective = STANDARD_VAT_RATES_PPM["NG"][0][0]
    rate = _vat("standard", on=date.fromordinal(first_effective.toordinal() - 1))
    assert rate.status is RateStatus.UNAVAILABLE
    assert rate.rate_ppm is None
    assert "No sourced standard VAT rate for Nigeria" in rate.reference


@pytest.mark.parametrize("country", ["GM", "RW", "KE", "GH", "CI"])
def test_standard_vat_where_nothing_sources_a_rate_says_so(country: str) -> None:
    rate = _vat("standard", country=country)
    assert rate.status is RateStatus.UNAVAILABLE
    assert (rate.rate_ppm, rate.source, rate.components) == (None, None, ())
    assert rate.reference.startswith("No sourced standard VAT rate for ")


def test_an_approved_engine_rule_set_comes_before_the_invoice_table() -> None:
    rule_set = IndirectTaxRuleSet(
        id="TEST-KE-VAT-1",
        country="KE",
        currency="KES",
        tax_type="vat",
        effective_from=date(2026, 1, 1),
        effective_to=None,
        status=RuleSetStatus.ACTIVE,
        approval=APPROVED,
        sources=(SOURCE,),
        components=(
            IndirectTaxComponent("VAT", "VAT", 160_000, "fixture", "vat_payable"),
            IndirectTaxComponent("LEVY", "Levy", 10_000, "fixture", "levy_payable", True),
        ),
        rounding=HALF_UP,
    )
    rate = _vat("standard", country="KE", indirect_rule_sets=[rule_set])
    assert rate.status is RateStatus.SOURCED
    assert rate.source is RateSource.TRANSACTION_TAX_ENGINE
    assert rate.rule_set_id == "TEST-KE-VAT-1"
    # Two components: no single rate, each listed.
    assert rate.rate_ppm is None
    assert [(c.code, c.rate_ppm, c.compound_on_previous) for c in rate.components] == [
        ("VAT", 160_000, False),
        ("LEVY", 10_000, True),
    ]
    assert SOURCE.title in rate.reference
    # Outside the rule set's window it isn't used.
    before = _vat("standard", country="KE", on=date(2025, 12, 31), indirect_rule_sets=[rule_set])
    assert before.status is RateStatus.UNAVAILABLE


@pytest.mark.parametrize("treatment", ["zero_rated", "exempt", "out_of_scope"])
def test_treatments_without_a_rate_to_look_up(treatment: str) -> None:
    for country in ("NG", "GH"):
        rate = _vat(treatment, country=country)
        assert rate.status is RateStatus.BY_TREATMENT
        assert rate.rate_ppm == 0
        assert rate.source is None


@pytest.mark.parametrize("category", ["goods", "services"])
def test_withholding_tax_reads_the_rule_version_in_force(category: str) -> None:
    rate = _wht(category)
    assert rate.status is RateStatus.SOURCED
    assert rate.source is RateSource.COMPLIANCE_RULE_VERSION
    assert rate.rule_set_id == NG_2026_1.id
    assert rate.rate_ppm == NG_2026_1.wht.rate_for(category)


def test_withholding_tax_before_any_rule_version_has_no_rate() -> None:
    rate = _wht("services", on=date(2025, 12, 31))
    assert rate.status is RateStatus.UNAVAILABLE
    assert "No withholding tax rules for Nigeria on 2025-12-31" in rate.reference


@pytest.mark.parametrize("country", ["GM", "RW", "KE", "GH", "CI"])
def test_withholding_tax_outside_nigeria_has_no_sourced_rate(country: str) -> None:
    rate = _wht("services", country=country)
    assert rate.status is RateStatus.UNAVAILABLE
    assert rate.rate_ppm is None


def test_a_category_the_version_lacks_has_no_rate() -> None:
    rate = _wht("royalties")
    assert rate.status is RateStatus.UNAVAILABLE
    assert "has no withholding tax rate for royalties" in rate.reference


def test_an_uncatalogued_country_is_refused() -> None:
    with pytest.raises(ValueError, match="Unsupported country code"):
        _vat("standard", country="US")


def test_every_standard_vat_rate_cites_a_source() -> None:
    assert set(STANDARD_VAT_RATES_PPM) <= set(STANDARD_VAT_RATE_SOURCES)


def test_wht_categories_are_the_rule_versions() -> None:
    assert set(wht_categories()) == {entry.category for entry in NG_2026_1.wht.categories}


def _validate(kind: TaxKind, **changes: object) -> None:
    fields: dict[str, object] = {
        "treatment": "standard" if kind is TaxKind.VAT else None,
        "rule_category": None if kind is TaxKind.VAT else "services",
        "purchase_role": DEFAULT_PURCHASE_ROLE[kind],
        "sales_role": DEFAULT_SALES_ROLE[kind],
    }
    fields.update(changes)
    validate_definition(kind, **fields)  # type: ignore[arg-type]


def test_a_valid_definition_of_each_kind_passes() -> None:
    _validate(TaxKind.VAT)
    _validate(TaxKind.WHT)


@pytest.mark.parametrize(
    ("kind", "changes", "message"),
    [
        (TaxKind.VAT, {"treatment": None}, "needs a treatment"),
        (TaxKind.VAT, {"treatment": "other"}, "needs a treatment"),
        (TaxKind.VAT, {"rule_category": "services"}, "no withholding tax category"),
        (TaxKind.WHT, {"treatment": "standard"}, "no VAT treatment"),
        (TaxKind.WHT, {"rule_category": None}, "needs a category"),
        (TaxKind.WHT, {"rule_category": "royalties"}, "needs a category"),
        (TaxKind.VAT, {"purchase_role": "WHT_PAYABLE"}, "can't post purchases"),
        (TaxKind.WHT, {"sales_role": "VAT_OUTPUT"}, "can't post sales"),
    ],
)
def test_an_inconsistent_definition_is_refused(
    kind: TaxKind, changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _validate(kind, **changes)
