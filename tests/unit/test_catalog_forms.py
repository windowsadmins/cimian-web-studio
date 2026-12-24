"""The studio's model against what makecatalogs itself wrote, for each form.
`tests/fixtures/makecatalogs` holds the pkginfo and the catalogs."""

import shutil
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.unit.test_catalogs import make_studio
from tests.unit.test_worker import only, posix_only, submit, wait_for, worker_for

from cimian_web_studio import catalogs, platform

FIXTURES = Path(__file__).parents[1] / "fixtures" / "makecatalogs"
REPO = FIXTURES / "repo"
# Folder of generated catalogs, and the version of the makecatalogs that wrote it.
BUILDS = {"old": "2026.11.19.1415", "release": "2026.12.15.1739", "next": "2026.12.24.1430"}


def sources(build: str) -> list[bytes]:
    files = sorted((REPO / "pkgsinfo").rglob("*.yaml"))
    # Variables in typed fields, which earlier versions cannot read.
    return [p.read_bytes() for p in files if build == "next" or p.parent.name != "next-only"]


def copy_catalogs(build: str, to: Path) -> Path:
    return Path(shutil.copytree(FIXTURES / build, to))


@pytest.mark.parametrize("build", BUILDS)
def test_the_model_matches_each_makecatalogs(build: str) -> None:
    form = catalogs.form_for(BUILDS[build])
    for path in (FIXTURES / build).glob("*.yaml"):
        raw = path.read_bytes()
        assert catalogs.render(catalogs.canonical(raw, form)) == raw
    expected = [i for s in sources(build) if (i := catalogs.expected_item(s, form))]
    written = catalogs.canonical((FIXTURES / build / "All.yaml").read_bytes(), form)
    assert len(written) == len(expected)
    for item in written:
        assert any(catalogs.same(item, want) for want in expected), item.get("name")
    assert catalogs.check_output(FIXTURES / build, sources(build), BUILDS[build])["All"] == 7


@pytest.mark.parametrize("build", BUILDS)
@pytest.mark.parametrize("claimed", BUILDS)
def test_catalogs_of_another_form_are_refused(build: str, claimed: str) -> None:
    if build == claimed:
        return
    with pytest.raises(catalogs.CatalogError, match="checked as makecatalogs"):
        catalogs.check_output(FIXTURES / build, sources(build), BUILDS[claimed])


@pytest.mark.parametrize(
    "version,form",
    [
        ("2026.11.19.1415", catalogs.DROPPING),
        ("2026.12.10.0000", catalogs.CARRYING),
        ("2026.12.15.1739", catalogs.CARRYING),
        ("2026.12.24.0000", catalogs.NEXT),
        ("2027.01.05.0900", catalogs.NEXT),
        ("makecatalogs version 2.0.0", catalogs.DROPPING),
        ("", catalogs.DROPPING),
    ],
)
def test_the_version_chooses_the_form(version: str, form: catalogs.Form) -> None:
    assert catalogs.form_for(version) == form


@pytest.mark.parametrize(
    "old,new",
    [
        (b"x_int: 007", b"x_int: 7"),
        (b"x_quoted_number: \"5\"", b"x_quoted_number: 5"),
        (b"x_flow_list: [a, 'b', \"c\"]", b"x_flow_list: [a, b, c]"),
        (b"      x_removal: soon", b"      x_removal: later"),
        (b"    x_int: 007\r\n    x_float: 1.50\r\n", b"    x_float: 1.50\r\n    x_int: 007\r\n"),
        (b"    zeta_first: plain text\r\n", b""),
        (b"    zeta_first:", b"    notes: added\r\n    zeta_first:"),
        (b'    installable_condition: hostname BEGINSWITH "LAB"\r\n', b""),
    ],
)
def test_carried_keys_cannot_change(tmp_path: Path, old: bytes, new: bytes) -> None:
    out = copy_catalogs("next", tmp_path / "out")
    target = out / "All.yaml"
    raw = target.read_bytes()
    assert raw.count(old) == 1
    target.write_bytes(raw.replace(old, new))
    with pytest.raises(catalogs.CatalogError, match=r"All\.yaml"):
        catalogs.check_output(out, sources("next"), BUILDS["next"])


@pytest.mark.parametrize(
    "pkginfo,reason",
    [
        (b"name: A\nvariables: {}\ndescription: ${{ gone }}\n", "not defined"),
        (b"name: A\nvariables: {a: '${{ b }}'}\n", "single value of its own"),
        (b"name: A\nvariables: [a]\n", "name: value"),
        (b"name: A\nunattended_install: yes\n", "cannot tell"),
    ],
)
def test_pkginfo_makecatalogs_would_not_read_so(pkginfo: bytes, reason: str) -> None:
    with pytest.raises(catalogs.CatalogError, match=reason):
        catalogs.expected_item(pkginfo, catalogs.NEXT)


def test_a_pkginfo_with_variables_is_listed_by_their_values() -> None:
    data: dict[str, Any] = {
        "name": "${{ app }}",
        "version": "1",
        "catalogs": ["${{ ring }}"],
        "variables": {"app": "Example", "ring": "testing"},
    }
    summary = platform.summarize("pkginfo", data)
    assert summary["name"] == "Example" and summary["catalogs"] == ["testing"]


# Through the worker: a stand-in that hands back what the real tool wrote.


@posix_only
@pytest.mark.parametrize(
    "printed,outcome",
    [(BUILDS["next"], "succeeded"), (BUILDS["release"], "failed"), ("2.0.0", "failed")],
)
def test_the_worker_version_decides_what_is_accepted(
    tmp_path: Path, printed: str, outcome: str
) -> None:
    root = Path(shutil.copytree(REPO, tmp_path / "repo"))
    tool = f"""
import shutil, sys
if sys.argv[1] == "-V":
    print({printed!r})
    sys.exit(0)
staging = sys.argv[sys.argv.index("--repo_path") + 1]
shutil.copytree({str(FIXTURES / "next")!r}, staging + "/catalogs")
"""
    studio: TestClient
    for studio in make_studio(tmp_path, root):
        worker = worker_for(studio, only(tmp_path, tool))
        worker.hello()
        job_id = submit(studio).json()["id"]
        assert worker.run_once()
        wait_for(studio, job_id, outcome)
    assert (root / "catalogs").exists() == (outcome == "succeeded")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows version resources")
def test_the_file_version_of_a_windows_program_is_read() -> None:
    system = platform.file_version(Path(r"C:\Windows\System32\kernel32.dll"))
    assert system is not None and system.startswith(("10.", "6."))


@pytest.mark.skipif(sys.platform == "win32", reason="not on Windows")
def test_no_file_version_off_windows() -> None:
    assert platform.file_version(Path(sys.executable)) is None
