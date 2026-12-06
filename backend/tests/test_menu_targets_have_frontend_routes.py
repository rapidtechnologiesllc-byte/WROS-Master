"""Smoke gate: every menu item the backend can send has a frontend route to open.

The menu is built from RESOURCE_ROUTES (backend seeds). A menu target with no matching
<Route path=...> in frontend/src/routes/*.js(x) shows the user "Page not found" from the
catch-all route. This test reads the route files directly, so it fails the moment a route
is removed or renamed on one side only.

Matching rules mirror react-router for the cases the app uses: literal segments must match
exactly, ":param" segments match any single segment, and the "*" catch-all is ignored.
"""

import pathlib
import re

from app.seeds.init_resources import RESOURCE_ROUTES

ROUTES_DIR = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src" / "routes"
ROUTE_PATH = re.compile(r'path="([^"]*)"')


def _declared_frontend_paths():
    paths = set()
    for source in ROUTES_DIR.glob("*.js*"):
        paths.update(ROUTE_PATH.findall(source.read_text(encoding="utf-8")))
    return {p.strip("/") for p in paths if p.strip("/") and p.strip("/") != "*"}


def _segments_match(pattern, target):
    pattern_parts = pattern.split("/")
    target_parts = target.split("/")
    if len(pattern_parts) != len(target_parts):
        return False
    return all(
        p.startswith(":") or p == t
        for p, t in zip(pattern_parts, target_parts)
    )


def _menu_targets():
    return sorted({route.strip("/") for route in RESOURCE_ROUTES.values() if route and route.strip("/")})


def test_frontend_route_files_were_found():
    # Guard against the test silently checking nothing if the layout moves.
    assert ROUTES_DIR.is_dir(), f"route directory missing: {ROUTES_DIR}"
    assert len(_declared_frontend_paths()) > 50


def test_every_menu_target_has_a_frontend_route():
    declared = _declared_frontend_paths()
    unmatched = [
        target
        for target in _menu_targets()
        if not any(_segments_match(pattern, target) for pattern in declared)
    ]
    assert not unmatched, (
        "Menu targets with no frontend route (users would see 'Page not found'): "
        + ", ".join(f"/{t}" for t in unmatched)
    )
