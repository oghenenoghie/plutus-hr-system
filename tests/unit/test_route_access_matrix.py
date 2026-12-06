"""Who may call each route must not change by accident.

route_access_matrix.json records, for every route, the roles its gates admit
(see tests/unit/route_access.py). This test fails when any recorded route now
admits a different set of roles, whether the gate is a role check or a
permission check. That is what lets role checks move to permission checks
safely: the declaration changes, the access doesn't.

Routes added or removed since the fixture was written are not compared, so
new features don't have to touch this file. After an intended access change,
regenerate the fixture (see route_access.py) and say why in the commit.
"""

import json
from pathlib import Path

from app.main import app
from tests.unit.route_access import access_matrix

FIXTURE = Path(__file__).with_name("route_access_matrix.json")


def test_route_access_is_unchanged() -> None:
    expected: dict[str, str | list[str]] = json.loads(FIXTURE.read_text())
    actual = access_matrix(app)

    shared = expected.keys() & actual.keys()
    # The comparison only means something if most recorded routes still exist.
    assert len(shared) >= 0.9 * len(expected), (
        f"only {len(shared)} of {len(expected)} recorded routes still exist; "
        "regenerate route_access_matrix.json"
    )
    changed = {
        route: {"recorded": expected[route], "now": actual[route]}
        for route in sorted(shared)
        if expected[route] != actual[route]
    }
    assert not changed, "route access changed:\n" + json.dumps(changed, indent=2)
