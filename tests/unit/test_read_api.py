import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.fixtures.build_repo_fixture import REPO

from cimian_web_studio import tagged
from cimian_web_studio.app import create_app
from cimian_web_studio.codec import load
from cimian_web_studio.repository.config import Repository, Settings

SCHEMA = Path(__file__).resolve().parents[2] / "web" / "openapi.json"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    root = tmp_path / "repo"
    shutil.copytree(REPO, root)
    settings = Settings(
        repositories=(Repository(id="fixture", name="Fixture", root=root.resolve()),),
        state_dir=tmp_path / "state",
    )
    with TestClient(
        create_app(settings, static_dir=tmp_path / "none"), base_url="http://localhost"
    ) as test_client:
        yield test_client


def test_lists_repositories_with_scan_state(client: TestClient) -> None:
    repos = client.get("/api/repositories").json()
    assert [r["id"] for r in repos] == ["fixture"]
    assert repos[0]["last_scan"]["files"] > 0
    assert repos[0]["writable"] is False


def test_packages_are_grouped_with_every_version(client: TestClient) -> None:
    page = client.get("/api/repositories/fixture/packages").json()
    names = [p["name"] for p in page["items"]]
    assert names == sorted(names, key=str.lower)
    browser = next(p for p in page["items"] if p["name"] == "ExampleBrowser")
    assert len(browser["versions"]) == 3
    assert len({v["path"] for v in browser["versions"]}) == 3


def test_package_search_and_filters(client: TestClient) -> None:
    base = "/api/repositories/fixture/packages"
    assert [p["name"] for p in client.get(base, params={"q": "plugin"}).json()["items"]] == [
        "ExampleEditorPlugin"
    ]
    production = client.get(base, params={"catalog": "production"}).json()["items"]
    assert all(any("production" in v["catalogs"] for v in p["versions"]) for p in production)
    creative = client.get(base, params={"category": "Creative"}).json()["items"]
    assert {p["category"] for p in creative} == {"Creative"}
    paged = client.get(base, params={"limit": 2, "offset": 1}).json()
    assert len(paged["items"]) == 2 and paged["total"] > 2


def test_object_detail_returns_tagged_contents(client: TestClient) -> None:
    path = "pkgsinfo/apps/creative/ExampleEditor-2.10.yaml"
    detail = client.get(f"/api/repositories/fixture/objects/{path}").json()
    expected = load((REPO / path).read_bytes())
    assert detail["path"] == path
    assert detail["revision"] == expected.revision
    assert tagged.decode(detail["data"]) == expected.data


def test_invalid_objects_are_listed_with_diagnostics(client: TestClient) -> None:
    invalid = client.get("/api/repositories/fixture/objects", params={"status": "invalid"}).json()
    paths = {o["path"] for o in invalid["items"]}
    assert "pkgsinfo/invalid/Broken-1.0.yaml" in paths
    broken = client.get("/api/repositories/fixture/objects/pkgsinfo/invalid/Broken-1.0.yaml").json()
    assert broken["status"] == "invalid" and broken["diagnostic"]["line"] is not None
    assert broken["data"] is None


def test_manifests_and_catalogs(client: TestClient) -> None:
    manifests = client.get("/api/repositories/fixture/objects", params={"kind": "manifest"}).json()
    assert "manifests/groups/design-lab.yaml" in {o["path"] for o in manifests["items"]}
    # The fixture ships no generated catalogs: every catalog a pkginfo names is listed
    # as not generated yet, with what generating would put in it.
    catalogs = {c["name"]: c for c in client.get("/api/repositories/fixture/catalogs").json()}
    assert list(catalogs) == ["All", "production", "testing"]
    assert all(c["error"] == "Not generated yet" and c["items"] == 0 for c in catalogs.values())
    assert not any(c["up_to_date"] for c in catalogs.values())
    production = client.get("/api/repositories/fixture/catalogs/production").json()
    assert (
        production["members"] == [] and production["expected"] == catalogs["production"]["expected"]
    )
    assert "ExampleEditor" in {m["name"] for m in production["missing"]}


@pytest.mark.parametrize(
    "path",
    ["../outside", "pkgsinfo/../../outside", "%2e%2e/outside", "pkgsinfo//x", "/etc/passwd"],
)
def test_paths_outside_the_repository_are_refused(client: TestClient, path: str) -> None:
    response = client.get(f"/api/repositories/fixture/objects/{path}")
    assert response.status_code in (400, 404)
    assert "root:" not in response.text


def test_unknown_repository_is_not_found(client: TestClient) -> None:
    assert client.get("/api/repositories/nope/packages").status_code == 404


def test_committed_openapi_schema_is_current() -> None:
    current = json.loads(json.dumps(create_app().openapi(), sort_keys=True))
    committed = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert current == committed, "Run `uv run cwsctl openapi --output web/openapi.json`"


def test_where_used_and_validation_routes(client: TestClient) -> None:
    used = client.get("/api/repositories/fixture/where-used/ExampleRuntime").json()
    assert "manifests/site_default.yaml" in {u["source"] for u in used}
    report = client.get("/api/repositories/fixture/validation").json()
    assert report["errors"] > 0 and report["warnings"] > 0
    assert {"parse-error", "missing-package", "include-cycle"} <= {
        i["code"] for i in report["issues"]
    }


def test_conditions_route_explains_a_manifest(client: TestClient) -> None:
    rules = client.get(
        "/api/repositories/fixture/conditions/manifests/groups/design-lab.yaml"
    ).json()
    assert rules[0]["rule"] == "hostname contains 'LAB-' and architecture is 'arm64'"
    assert rules[1]["unknown_facts"] == ["department"]


def test_package_fields_come_from_the_newest_version_that_sets_them(client: TestClient) -> None:
    browser = client.get("/api/repositories/fixture/packages/ExampleBrowser").json()
    assert browser["category"] == "Browsers"


def test_manifest_view_lays_out_sections_includes_and_rules(client: TestClient) -> None:
    view = client.get("/api/repositories/fixture/manifests/manifests/groups/design-lab.yaml").json()
    assert view["name"] == "groups/design-lab"
    assert view["catalogs"] == ["testing", "production"]
    assert view["includes"] == [{"name": "site_default", "path": "manifests/site_default.yaml"}]
    sections = {s["field"]: s["items"] for s in view["sections"]}
    assert {"name": "ExampleEditor", "package": "ExampleEditor"} in sections["managed_installs"]
    assert sections["managed_uninstalls"] == [{"name": "ExampleLegacy", "package": None}]
    block = view["conditional"][0]
    assert block["condition"]["rule"] == "hostname contains 'LAB-' and architecture is 'arm64'"
    assert block["sections"][0]["items"][0]["name"] == "ExampleEditorPlugin"
    assert view["included_by"] == ["manifests/computers/EXAMPLE-0001.yaml"]
    assert {i["code"] for i in view["issues"]} == {
        "missing-package",
        "unsupported-condition-form",
        "unknown-fact",
    }


def test_manifest_view_reports_missing_includes(client: TestClient) -> None:
    view = client.get(
        "/api/repositories/fixture/manifests/manifests/groups/broken-refs.yaml"
    ).json()
    assert view["includes"] == [{"name": "groups/does-not-exist", "path": None}]
    assert (
        client.get(
            "/api/repositories/fixture/manifests/pkgsinfo/tools/ExampleRuntime-5.0.yaml"
        ).status_code
        == 404
    )


def test_rescan_finds_outside_edits(client: TestClient, tmp_path: Path) -> None:
    import os

    root = tmp_path / "repo"
    target = root / "manifests/site_default.yaml"
    before = client.get("/api/repositories/fixture/objects/manifests/site_default.yaml").json()[
        "revision"
    ]
    target.write_bytes(target.read_bytes().replace(b"ExampleRuntime", b"ExampleRuntimeX"))
    os.utime(target, ns=(10**18, 10**18))
    token = client.get("/api/session").json()["csrf_token"]
    assert client.post("/api/repositories/fixture/rescan").status_code == 403
    summary = client.post(
        "/api/repositories/fixture/rescan", headers={"X-CSRF-Token": token}
    ).json()
    assert summary["changed"] == ["manifests/site_default.yaml"]
    after = client.get("/api/repositories/fixture/objects/manifests/site_default.yaml").json()[
        "revision"
    ]
    assert after != before
    repos = client.get("/api/repositories").json()
    assert repos[0]["last_scan"]["changed"] == ["manifests/site_default.yaml"]


def test_a_later_scan_does_not_hide_a_change(client: TestClient, tmp_path: Path) -> None:
    import os

    headers = {"X-CSRF-Token": client.get("/api/session").json()["csrf_token"]}

    def rescan() -> dict[str, Any]:
        return client.post("/api/repositories/fixture/rescan", headers=headers).json()

    def edit(path: str) -> None:
        target = tmp_path / "repo" / path
        target.write_bytes(target.read_bytes() + b"\n")
        os.utime(target, ns=(10**18, 10**18))

    edit("manifests/site_default.yaml")
    found = rescan()
    edit("pkgsinfo/apps/browsers/ExampleBrowser-136.0.yaml")
    rescan()
    later = rescan()

    assert later["changed"] == []
    assert later["recent_changes"][0]["path"].startswith("pkgsinfo/apps/browsers/ExampleBrowser")
    change = later["recent_changes"][1]
    assert change == {"path": "manifests/site_default.yaml", "at": found["finished_at"]}


def test_background_watcher_picks_up_changes(tmp_path: Path) -> None:
    import os
    import time

    root = tmp_path / "repo"
    shutil.copytree(REPO, root)
    settings = Settings(
        repositories=(Repository(id="fixture", name="Fixture", root=root.resolve()),),
        state_dir=tmp_path / "state",
        rescan_seconds=0.2,
    )
    with TestClient(
        create_app(settings, static_dir=tmp_path / "none"), base_url="http://localhost"
    ) as c:
        target = root / "manifests/site_default.yaml"
        target.write_bytes(target.read_bytes().replace(b"ExampleRuntime", b"ExampleRuntimeY"))
        os.utime(target, ns=(10**18 + 5, 10**18 + 5))
        for _ in range(50):
            if c.get("/api/repositories").json()[0]["last_scan"]["changed"] == [
                "manifests/site_default.yaml"
            ]:
                break
            time.sleep(0.1)
        else:
            raise AssertionError("watcher never rescanned")
