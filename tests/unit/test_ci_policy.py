"""Regression tests for the complete least-privilege CI/CD contract."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
ACTION_REFERENCE = re.compile(r"^\s*uses:\s*([^\s#]+)", re.MULTILINE)
SHA_REFERENCE = re.compile(r"^[^@]+@[0-9a-f]{40}$")


def _workflow(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def _assigned_string(path: Path, name: str) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
        ):
            value = ast.literal_eval(node.value)
            assert isinstance(value, str), (path, name)
            return value
    raise AssertionError((path, name))


def test_tests_do_not_duplicate_owned_version_pins() -> None:
    ci = _workflow("ci.yml")
    live_runtime = ROOT / "tests_live" / "ephemeral_joplin.py"
    owned = {
        (ROOT / ".version").read_text(encoding="utf-8").strip(),
        _assigned_string(ROOT / "src" / "joplin_md_sync" / "mcp_server.py", "MCP_PROTOCOL_VERSION"),
        _assigned_string(live_runtime, "JOPLIN_VERSION"),
        _assigned_string(live_runtime, "JOPLIN_DEB_SHA256"),
        *(
            reference
            for reference in ACTION_REFERENCE.findall(
                "\n".join(path.read_text(encoding="utf-8") for path in WORKFLOWS.glob("*.yml"))
            )
            if not reference.startswith("./")
        ),
        *re.findall(r'^\s+python(?:-version)?:\s+"([^"]+)"$', ci, re.MULTILINE),
    }
    test_paths = [
        *sorted((ROOT / "tests").rglob("*.py")),
        *sorted((ROOT / "tests_live").glob("test_*.py")),
        *sorted((ROOT / "scripts" / "joplin_terminal_service" / "tests").glob("test_*.py")),
    ]
    for path in test_paths:
        content = path.read_text(encoding="utf-8")
        # A version must not match as the tail or head of a longer version number.
        duplicated = sorted(
            value
            for value in owned
            if value and re.search(rf"(?<![0-9.]){re.escape(value)}(?![0-9])", content)
        )
        assert not duplicated, (path, duplicated)


def test_workflow_set_is_event_driven_and_every_action_is_sha_pinned() -> None:
    assert {path.name for path in WORKFLOWS.glob("*.yml")} == {
        "ci.yml",
        "pages.yml",
        "pr-body.yml",
        "release.yml",
    }
    for path in WORKFLOWS.glob("*.yml"):
        content = path.read_text(encoding="utf-8")
        assert "permissions:" in content, path
        assert "concurrency:" in content, path
        for reference in ACTION_REFERENCE.findall(content):
            if reference.startswith("./"):
                continue
            assert SHA_REFERENCE.fullmatch(reference), (path, reference)
        assert "persist-credentials: true" not in content


def test_codeowners_assigns_entire_repository_to_maintainer() -> None:
    codeowners = (ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
    rules = [line for line in codeowners.splitlines() if line and not line.startswith("#")]
    assert rules == ["* @kogeler"]


def test_ci_preserves_project_specific_quality_and_platform_gates() -> None:
    ci = _workflow("ci.yml")
    for job in (
        "quality:",
        "live-joplin:",
        "compatibility:",
        "distribution:",
        "audit:",
        "dependency-review:",
        "codeql:",
        "version:",
    ):
        assert job in ci
    for contract in (
        "make ci PY=python",
        "python-version: ${{ matrix.python }}",
        "platform: linux",
        "arch: arm64",
        "windows-latest",
        "make test-service-installer",
        "name: Live protocols",
        "make test-live PY=python",
        "actions/dependency-review-action@",
        "github/codeql-action/init@",
        "github/codeql-action/analyze@",
        "make standalone checksums smoke-standalone verify-release",
    ):
        assert contract in ci
    assert "security-events: write" in ci
    assert "pull-requests: write" not in ci
    jobs = _jobs(ci)
    # Only candidate publication writes, and it never checks out or runs code.
    assert {name for name, job in jobs.items() if "contents: write" in job} == {"candidate"}
    assert "actions/checkout" not in jobs["candidate"]
    assert "make " not in jobs["candidate"]
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "COVERAGE_MIN ?= 87" in makefile
    assert "--cov-fail-under=$(COVERAGE_MIN)" in makefile


def test_live_ci_uses_checksum_verified_ephemeral_joplin_binary() -> None:
    runtime = (ROOT / "tests_live" / "ephemeral_joplin.py").read_text(encoding="utf-8")
    live_tests = "\n".join(
        path.read_text(encoding="utf-8") for path in (ROOT / "tests_live").glob("test_*.py")
    )
    assert re.search(r'^JOPLIN_VERSION = "[^"]+"$', runtime, re.MULTILINE)
    assert "Joplin-{JOPLIN_VERSION}.deb" in runtime
    assert re.search(
        r'^JOPLIN_DEB_SHA256 = "[0-9a-f]{64}"$',
        runtime,
        re.MULTILINE,
    )
    assert 'TemporaryDirectory(prefix="jms-live-joplin-", dir="/tmp")' in runtime
    assert "dpkg-deb" in runtime
    assert "Xvfb" in runtime
    assert "npm install" not in runtime
    assert 'shutil.which("node")' not in runtime
    assert 'REPO / "token"' not in live_tests


def test_version_job_compares_exact_base_and_head() -> None:
    ci = _workflow("ci.yml")
    assert "github.event.pull_request.base.sha" in ci
    assert "github.event.pull_request.head.repo.full_name" in ci
    assert "github.event.pull_request.head.sha" in ci
    version_job = ci.split("\n  version:\n", 1)[1]
    assert "    name: Version increment\n" in version_job
    # Only a published, non-prerelease release lets an unchanged version pass.
    assert "!current.data.draft && !current.data.prerelease" in version_job
    assert (
        "make version-check PY=python BASE_VERSION_FILE=../base/.version "
        'LATEST_RELEASE="$LATEST_RELEASE"'
    ) in version_job


def test_published_release_makes_later_main_pushes_a_no_op() -> None:
    release = _workflow("release.yml")
    trigger = release.split("\npermissions:", 1)[0]
    assert "paths:" not in trigger
    state = release.split("\n  release-state:\n", 1)[1].split("\n  ci:\n", 1)[0]
    assert "const published = Boolean(existing);" in state
    assert "listReleases" not in state
    assert "if (!published && commit && commit !== context.sha)" in state
    assert "Published release ${tagName} has no tag" in state
    assert "commit !== existing.data.target_commitish" in state
    published = state.index("if (published) {")
    assert state.index('core.setOutput("pypi_required", "false");', published) < state.index(
        "return;", published
    )
    assert state.index("return;", published) < state.index("https://pypi.org/pypi/")
    gate = release.split("\n  ci:\n", 1)[1].split("\n  build-python-distributions:", 1)[0]
    assert "needs: release-state" in gate
    assert "if: needs.release-state.outputs.release_required == 'true'" in gate
    assert "pypi_required" not in gate


def test_release_reuses_ci_and_writes_only_in_publish_job() -> None:
    release = _workflow("release.yml")
    assert "uses: ./.github/workflows/ci.yml" in release
    assert "release-state:" in release
    assert "publish:" in release
    # The CI call only passes the ceiling its candidate job needs.
    writers = {name for name, job in _jobs(release).items() if "contents: write" in job}
    assert writers == {"ci", "publish"}
    assert "make build smoke-wheel smoke-sdist" in release
    assert "make release-inventory PY=python" in release
    assert "actions/download-artifact@" in release
    assert "draft: true" in release
    assert "github.rest.repos.uploadReleaseAsset" in release
    assert "uploaded.status !== 201" in release
    assert '"POST /repos/{owner}/{repo}/releases/{release_id}/assets{?name}"' not in release
    assert "deleteReleaseAsset" in release
    assert "softprops/" not in release
    assert "git push" not in release
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "SOURCE_DATE_EPOCH" in makefile
    assert "scripts/normalize_sdist.py" in makefile


def test_pypi_publication_uses_oidc_and_verified_shared_artifacts() -> None:
    release = _workflow("release.yml")
    assert "pypi_required" in release
    assert "https://pypi.org/pypi/" in release
    assert "already exists; skipping PyPI" in release
    assert "build-python-distributions:" in release
    assert "publish-pypi:" in release
    assert "name: python-distributions" in release
    assert "environment:\n      name: pypi" in release
    # Only the two registry publications prove identity through OIDC.
    oidc = {name for name, job in _jobs(release).items() if "id-token: write" in job}
    assert oidc == {"publish-pypi", "publish-mcp-registry"}
    assert "pypa/gh-action-pypi-publish@" in release
    assert "packages-dir: dist" in release
    assert 'attestations: "true"' in release
    pypi_job = release.split("\n  publish-pypi:\n", 1)[1]
    assert "needs:\n      - release-state\n      - publish\n" in pypi_job
    assert "if: needs.release-state.outputs.pypi_required == 'true'" in pypi_job
    assert release.index("Create exact-version release and upload assets") < release.index(
        "Publish with PyPI Trusted Publishing"
    )
    publish_job = release.split("\n  publish:\n", 1)[1].split("\n  publish-pypi:\n", 1)[0]
    assert "publish-pypi" not in publish_job
    assert "github.rest.repos.deleteRelease" in publish_job
    assert "skip-existing" not in release
    assert "PYPI_TOKEN" not in release
    assert "password:" not in release
    assert "secrets." not in release


def test_pages_validates_prs_and_confines_publish_permissions() -> None:
    pages = _workflow("pages.yml")
    assert "pull_request:" in pages
    assert '"docs/**"' in pages
    assert "make docs-audit" in pages
    assert "site/sitemap.xml" not in pages
    assert pages.count("pages: write") == 1
    assert pages.count("id-token: write") == 1
    assert "github.event_name != 'pull_request'" in pages
    trigger = pages.split("\npermissions:", 1)[0]
    assert '"uv.lock"' in trigger


def test_pr_body_writes_only_for_same_repository_pull_requests() -> None:
    workflow = _workflow("pr-body.yml")
    all_workflows = "\n".join(path.read_text(encoding="utf-8") for path in WORKFLOWS.glob("*.yml"))
    # GitHub's policy for public repositories blocks pull_request_target.
    assert "pull_request_target:" not in all_workflows
    assert all_workflows.count("pull-requests: write") == 1
    assert "github.rest.pulls.update" in workflow
    assert "secrets." not in workflow
    trigger, _, jobs = workflow.partition("\njobs:\n")
    assert "  pull_request:\n" in trigger
    assert "paths:\n      - CHANGELOG.md" in trigger
    assert "types:\n      - opened\n      - reopened\n      - synchronize" in trigger
    assert "permissions:\n  contents: read\n" in trigger
    assert "pull-requests: write" not in trigger
    # A fork never receives the write token, so its body stays unchanged.
    assert "    if: github.event.pull_request.head.repo.full_name == github.repository\n" in jobs
    assert "    permissions:\n      contents: read\n      pull-requests: write\n" in jobs
    assert "refusing concurrent overwrite" in jobs
    checkout = jobs.split("- name: Check out pull request head", 1)[1].split(
        "\n      - name:", 1
    )[0]
    assert "persist-credentials: false" in checkout
    assert "ref: ${{ github.event.pull_request.head.sha }}" in checkout


def test_audit_blocks_pull_requests_only_on_introduced_vulnerabilities() -> None:
    jobs = _jobs(_workflow("ci.yml"))
    audit = jobs["audit"]
    assert "    name: Vulnerability audit\n" in audit
    # Only a pull request compares with its base; main, releases and manual
    # runs audit the complete graph strictly.
    assert (
        "AUDIT_BASE_REF: ${{ github.event_name == 'pull_request' && "
        "github.event.pull_request.base.sha || '' }}"
    ) in audit
    assert "fetch-depth: 0" in audit
    assert 'make audit PY=python AUDIT_BASE_REF="$AUDIT_BASE_REF"' in audit
    assert "make audit" not in jobs["dependency-review"]
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    ci_target = makefile.split("\nci: ", 1)[1].split("\n\n", 1)[0]
    assert " audit " not in ci_target
    assert ".github/scripts/dependency_audit.py --uv" in makefile


def _jobs(workflow: str) -> dict[str, str]:
    body = workflow.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9-]*):\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_ci_result_is_the_single_gate_over_every_ci_job() -> None:
    jobs = _jobs(_workflow("ci.yml"))
    result = jobs["result"]
    assert "    name: CI result\n" in result
    # A skipped required check counts as passing, so the gate must always run.
    assert "    if: always()\n" in result
    needs = re.findall(r"^      - ([a-z][a-z0-9-]*)$", result.split("    needs:\n", 1)[1], re.M)
    # Candidate publication is a convenience, not a merge gate.
    assert set(needs) == set(jobs) - {"result", "candidate"}
