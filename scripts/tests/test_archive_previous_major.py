"""Tests for scripts/archive_previous_major.py."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import archive_previous_major as apm  # noqa: E402


# ---------------------------------------------------------------------------
# parse_tag
# ---------------------------------------------------------------------------

def test_parse_tag_v1_0():
    assert apm.parse_tag("v1.0") == (1, 0)


def test_parse_tag_v10_3():
    assert apm.parse_tag("v10.3") == (10, 3)


def test_parse_tag_v0_9_returns_none():
    # MAJOR < 1 is pre-baseline, not a managed release tag
    assert apm.parse_tag("v0.9") is None


def test_parse_tag_v1_0_rc1_returns_none():
    assert apm.parse_tag("v1.0-rc1") is None


def test_parse_tag_release_prefix_returns_none():
    assert apm.parse_tag("release/v1.2") is None


def test_parse_tag_no_v_prefix_returns_none():
    assert apm.parse_tag("1.0") is None


def test_parse_tag_empty_returns_none():
    assert apm.parse_tag("") is None


# ---------------------------------------------------------------------------
# find_previous_release
# ---------------------------------------------------------------------------

def test_find_previous_empty_list():
    assert apm.find_previous_release([], current_tag="v1.0") is None


def test_find_previous_only_current():
    assert apm.find_previous_release(["v1.0"], current_tag="v1.0") is None


def test_find_previous_one_older():
    assert apm.find_previous_release(
        ["v1.0", "v2.0"], current_tag="v2.0"
    ) == (1, 0, "v1.0")


def test_find_previous_multiple_older():
    assert apm.find_previous_release(
        ["v1.0", "v1.5", "v2.0"], current_tag="v2.0"
    ) == (1, 5, "v1.5")


def test_find_previous_out_of_order():
    assert apm.find_previous_release(
        ["v2.0", "v1.0", "v1.5"], current_tag="v2.0"
    ) == (1, 5, "v1.5")


def test_find_previous_filters_malformed():
    assert apm.find_previous_release(
        ["release/v1.2", "v1.0-rc1", "v0.9", "v1.0", "v2.0"],
        current_tag="v2.0",
    ) == (1, 0, "v1.0")


# ---------------------------------------------------------------------------
# decide_archive
# ---------------------------------------------------------------------------

def test_decide_no_previous():
    assert apm.decide_archive(current_major=1, previous_major=None) == "noop-first-release"


def test_decide_same_major():
    assert apm.decide_archive(current_major=1, previous_major=1) == "noop-same-major"


def test_decide_major_bump():
    assert apm.decide_archive(current_major=2, previous_major=1) == "archive"


def test_decide_two_step_major_bump():
    # v1.x → v3.0 (skipping v2): still an archive of v1 — only the immediate
    # predecessor gets archived. v2 was never deployed live anyway.
    assert apm.decide_archive(current_major=3, previous_major=1) == "archive"


def test_decide_downgrade_is_error():
    assert apm.decide_archive(current_major=1, previous_major=2) == "error-downgrade"


# ---------------------------------------------------------------------------
# add_nav_exclude_to_front_matter
# ---------------------------------------------------------------------------

def test_add_nav_exclude_fresh_front_matter(tmp_path):
    p = tmp_path / "index.md"
    p.write_text(
        "---\n"
        "title: Power\n"
        "nav_order: 3\n"
        "parent: Hardware\n"
        "---\n"
        "\n"
        "# Power PCB\n"
        "Some body content.\n"
    )
    modified = apm.add_nav_exclude_to_front_matter(p)
    assert modified is True
    txt = p.read_text()
    assert "nav_exclude: true" in txt
    # Front-matter still bounded by exactly one --- pair at start
    assert txt.count("\n---\n") >= 1
    # Body untouched
    assert "# Power PCB" in txt
    assert "Some body content." in txt


def test_add_nav_exclude_already_present(tmp_path):
    p = tmp_path / "index.md"
    original = (
        "---\n"
        "title: Power\n"
        "nav_exclude: true\n"
        "---\n"
        "\n"
        "Body.\n"
    )
    p.write_text(original)
    modified = apm.add_nav_exclude_to_front_matter(p)
    assert modified is False
    assert p.read_text() == original


def test_add_nav_exclude_no_front_matter(tmp_path):
    p = tmp_path / "index.md"
    original = "# Just a heading\nNo front-matter at all.\n"
    p.write_text(original)
    modified = apm.add_nav_exclude_to_front_matter(p)
    assert modified is False
    assert p.read_text() == original


def test_add_nav_exclude_body_has_dashes(tmp_path):
    """A `---` inside a markdown body (horizontal rule, code block, etc.)
    must not confuse the front-matter parser."""
    p = tmp_path / "index.md"
    p.write_text(
        "---\n"
        "title: Power\n"
        "---\n"
        "\n"
        "# Power PCB\n"
        "\n"
        "Some intro text.\n"
        "\n"
        "---\n"
        "\n"
        "More content after a horizontal rule.\n"
    )
    modified = apm.add_nav_exclude_to_front_matter(p)
    assert modified is True
    txt = p.read_text()
    # nav_exclude landed in the FIRST front-matter block, not the body rule
    head, rest = txt.split("\n---\n", 1)
    assert "nav_exclude: true" in head
    # Horizontal rule still in the body
    assert "More content after a horizontal rule." in rest


def test_add_nav_exclude_idempotent(tmp_path):
    """Running twice produces the same file as running once."""
    p = tmp_path / "index.md"
    p.write_text(
        "---\n"
        "title: Power\n"
        "---\n"
        "Body.\n"
    )
    apm.add_nav_exclude_to_front_matter(p)
    after_first = p.read_text()
    apm.add_nav_exclude_to_front_matter(p)
    after_second = p.read_text()
    assert after_first == after_second
    assert after_first.count("nav_exclude: true") == 1


# ---------------------------------------------------------------------------
# list_release_tags
# ---------------------------------------------------------------------------

def test_list_release_tags_parses_gh_json(monkeypatch):
    import json
    import subprocess

    captured = {}

    def fake(args, *a, **kw):
        captured["args"] = list(args)
        return json.dumps([
            {"tagName": "v2.0"},
            {"tagName": "v1.5"},
            {"tagName": "v0.9"},
        ])

    monkeypatch.setattr(subprocess, "check_output", fake)
    result = apm.list_release_tags()
    assert result == ["v2.0", "v1.5", "v0.9"]
    assert captured["args"][:2] == ["gh", "release"]


def test_list_release_tags_empty(monkeypatch):
    import subprocess
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "[]")
    assert apm.list_release_tags() == []


# ---------------------------------------------------------------------------
# existing_archive_path
# ---------------------------------------------------------------------------

def test_existing_archive_path_present(tmp_path):
    consumer_dir = tmp_path / "HW-Module-PowerBoard"
    (consumer_dir / "v1").mkdir(parents=True)
    assert apm.existing_archive_path(consumer_dir, previous_major=1) is True


def test_existing_archive_path_absent(tmp_path):
    consumer_dir = tmp_path / "HW-Module-PowerBoard"
    consumer_dir.mkdir(parents=True)
    assert apm.existing_archive_path(consumer_dir, previous_major=1) is False


def test_existing_archive_path_consumer_dir_missing(tmp_path):
    """If consumer dir doesn't exist at all yet (truly first deploy),
    the check just returns False — caller handles 'no docs to archive'."""
    missing = tmp_path / "does-not-exist"
    assert apm.existing_archive_path(missing, previous_major=1) is False


# ---------------------------------------------------------------------------
# rewrite_archived_markdown
# ---------------------------------------------------------------------------

def test_rewrite_archived_markdown_multiple_files(tmp_path):
    archive = tmp_path / "v1"
    archive.mkdir()
    (archive / "index.md").write_text("---\ntitle: A\n---\nbody A\n")
    (archive / "extra.md").write_text("---\ntitle: B\n---\nbody B\n")
    (archive / "nested" / "sub.md").parent.mkdir()
    (archive / "nested" / "sub.md").write_text("---\ntitle: C\n---\nbody C\n")
    # Non-markdown file should be ignored
    (archive / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    modified_count = apm.rewrite_archived_markdown(archive)
    assert modified_count == 3
    assert "nav_exclude: true" in (archive / "index.md").read_text()
    assert "nav_exclude: true" in (archive / "extra.md").read_text()
    assert "nav_exclude: true" in (archive / "nested" / "sub.md").read_text()
    # PNG unchanged
    assert (archive / "image.png").read_bytes() == b"\x89PNG\r\n\x1a\n"


def test_rewrite_archived_markdown_skips_already_excluded(tmp_path):
    archive = tmp_path / "v1"
    archive.mkdir()
    (archive / "a.md").write_text("---\ntitle: A\nnav_exclude: true\n---\nbody\n")
    (archive / "b.md").write_text("---\ntitle: B\n---\nbody\n")
    modified_count = apm.rewrite_archived_markdown(archive)
    assert modified_count == 1


def test_rewrite_archived_markdown_no_md_files(tmp_path):
    archive = tmp_path / "v1"
    archive.mkdir()
    (archive / "image.png").write_bytes(b"\x89PNG")
    assert apm.rewrite_archived_markdown(archive) == 0


# ---------------------------------------------------------------------------
# snapshot_consumer_dir
# ---------------------------------------------------------------------------

def test_snapshot_copies_top_level_files(tmp_path):
    src = tmp_path / "HW-Module-PowerBoard"
    src.mkdir()
    (src / "index.md").write_text("---\ntitle: Power\n---\nbody\n")
    (src / "schematic.pdf").write_bytes(b"%PDF-1.4 fake\n")
    dst = src / "v1"

    apm.snapshot_consumer_dir(src, dst)

    assert (dst / "index.md").read_text() == "---\ntitle: Power\n---\nbody\n"
    assert (dst / "schematic.pdf").read_bytes() == b"%PDF-1.4 fake\n"


def test_snapshot_excludes_existing_v_archive_subdirs(tmp_path):
    """Older archives must NOT end up nested inside the new archive
    (which would produce /v2/v1/, /v3/v2/v1/, …)."""
    src = tmp_path / "HW-Module-PowerBoard"
    src.mkdir()
    (src / "index.md").write_text("live\n")
    # An existing /v0/ archive from a long-ago Major bump
    (src / "v0").mkdir()
    (src / "v0" / "index.md").write_text("ancient\n")
    dst = src / "v1"

    apm.snapshot_consumer_dir(src, dst)

    assert (dst / "index.md").read_text() == "live\n"
    # v0 NOT copied into the new v1 archive
    assert not (dst / "v0").exists()


def test_snapshot_copies_nested_dirs(tmp_path):
    src = tmp_path / "HW-Module-PowerBoard"
    (src / "JLCPCB").mkdir(parents=True)
    (src / "index.md").write_text("live\n")
    (src / "JLCPCB" / "bom.csv").write_text("part,qty\n")
    dst = src / "v1"

    apm.snapshot_consumer_dir(src, dst)

    assert (dst / "JLCPCB" / "bom.csv").read_text() == "part,qty\n"


def test_snapshot_excludes_any_v_prefixed_subdir(tmp_path):
    """Pattern is `v[0-9]*`, not literal `v0/v1/v2`. v10 must also be
    excluded for forward-compat with double-digit majors."""
    src = tmp_path / "HW-Module-PowerBoard"
    src.mkdir()
    (src / "index.md").write_text("live\n")
    (src / "v0").mkdir()
    (src / "v0" / "x.txt").write_text("v0 archive\n")
    (src / "v10").mkdir()
    (src / "v10" / "x.txt").write_text("v10 archive\n")
    dst = src / "v11"

    apm.snapshot_consumer_dir(src, dst)

    assert not (dst / "v0").exists()
    assert not (dst / "v10").exists()


# ---------------------------------------------------------------------------
# Per-variant subfolders (design variants: <repo>/<variant>/…)
# ---------------------------------------------------------------------------

def test_snapshot_includes_variant_dirs(tmp_path):
    """Variant folders (2m/, 70cm/, incl. nested JLCPCB/) are archived
    completely; older v<N>/ archives are not, and the new archive (which
    lives inside src, as in main()) does not recurse into itself."""
    src = tmp_path / "HW-Module-FMTransceiver"
    (src / "2m" / "JLCPCB").mkdir(parents=True)
    (src / "70cm").mkdir()
    (src / "v1").mkdir()
    (src / "index.md").write_text("---\ntitle: FM\n---\nbody\n")
    (src / "2m" / "a.pdf").write_bytes(b"%PDF 2m\n")
    (src / "70cm" / "b.pdf").write_bytes(b"%PDF 70cm\n")
    (src / "2m" / "JLCPCB" / "c.zip").write_bytes(b"PK zip\n")
    (src / "v1" / "old.pdf").write_bytes(b"%PDF old\n")
    dst = src / "v2"

    apm.snapshot_consumer_dir(src, dst)

    assert (dst / "index.md").is_file()
    assert (dst / "2m" / "a.pdf").read_bytes() == b"%PDF 2m\n"
    assert (dst / "70cm" / "b.pdf").read_bytes() == b"%PDF 70cm\n"
    assert (dst / "2m" / "JLCPCB" / "c.zip").read_bytes() == b"PK zip\n"
    assert not (dst / "v1").exists()
    assert not (dst / "v2").exists()
    # Live variant folders are left untouched.
    assert (src / "2m" / "a.pdf").is_file()


def test_snapshot_keeps_variant_dir_starting_with_v(tmp_path):
    """Only v<digit>* folders are archives. A variant named e.g. `vhf`
    starts with `v` but is a normal variant folder and must be archived."""
    src = tmp_path / "HW-Module-FMTransceiver"
    (src / "vhf").mkdir(parents=True)
    (src / "index.md").write_text("live\n")
    (src / "vhf" / "a.pdf").write_bytes(b"%PDF vhf\n")
    dst = src / "v1"

    apm.snapshot_consumer_dir(src, dst)

    assert (dst / "vhf" / "a.pdf").read_bytes() == b"%PDF vhf\n"


def test_rewrite_marks_nested_markdown(tmp_path):
    archive = tmp_path / "v2"
    (archive / "2m").mkdir(parents=True)
    (archive / "index.md").write_text("---\ntitle: FM\n---\nbody\n")
    (archive / "2m" / "notes.md").write_text("---\ntitle: 2m\n---\nbody 2m\n")

    modified_count = apm.rewrite_archived_markdown(archive)

    assert modified_count == 2
    assert "nav_exclude: true" in (archive / "index.md").read_text()
    nested = (archive / "2m" / "notes.md").read_text()
    assert nested.startswith("---\ntitle: 2m\nnav_exclude: true\n---\n")


# ---------------------------------------------------------------------------
# main — end-to-end orchestration (subprocess stubbed)
# ---------------------------------------------------------------------------

def _stub_subprocess_for_main(monkeypatch, tags, target_repo_files=None):
    """Stub subprocess.check_output and check_call for main().

    `tags` is the gh release list payload.
    `target_repo_files` is a dict {relative_path: content} for files in
    the cloned target repo's consumer directory. If None, the consumer
    directory is created empty inside the fake clone.
    """
    import json
    import shutil
    import subprocess

    payload = json.dumps([{"tagName": t} for t in tags])
    clone_dir_holder = {}

    def fake_check_output(args, *a, **kw):
        if args[:2] == ["gh", "release"]:
            return payload
        raise AssertionError(f"unexpected check_output: {args}")

    def fake_check_call(args, *a, **kw):
        # Recognise: git clone, rsync, git -C cwd add/commit/push
        if args[0] == "git" and args[1] == "clone":
            # last arg is the destination dir
            dest = Path(args[-1])
            dest.mkdir(parents=True, exist_ok=True)
            (dest / ".git").mkdir(parents=True, exist_ok=True)  # fake git dir
            clone_dir_holder["path"] = dest
            consumer = dest / "docs" / "remote-station" / "hardware" / "HW-Module-PowerBoard"
            consumer.mkdir(parents=True, exist_ok=True)
            for rel, content in (target_repo_files or {}).items():
                f = consumer / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(content, bytes):
                    f.write_bytes(content)
                else:
                    f.write_text(content)
            return 0
        if args[0] == "rsync":
            # Re-use real rsync for the test — it's a small tmp dir
            return subprocess.run(list(args), check=True).returncode
        if args[0] == "git" and "-C" in args:
            # Treat all in-clone git ops as success
            return 0
        raise AssertionError(f"unexpected check_call: {args}")

    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    monkeypatch.setattr(subprocess, "check_call", fake_check_call)
    # Preserve the clone dir so test assertions can inspect it after main()
    real_rmtree = shutil.rmtree

    def keep_clone_rmtree(path, *a, **kw):
        # Only the clone workdir survives; the SSH key dir must really go.
        if Path(path).name.startswith("hwci-archive-"):
            return None
        return real_rmtree(path, *a, **kw)

    monkeypatch.setattr(shutil, "rmtree", keep_clone_rmtree)
    return clone_dir_holder


FAKE_KEY = (
    "-----BEGIN OPENSSH PRIVATE KEY-----\n"
    "SECRETKEYMATERIALAAAA\n"
    "-----END OPENSSH PRIVATE KEY-----"
)


def _set_env(monkeypatch, current_tag, repo_name="HW-Module-PowerBoard"):
    monkeypatch.setenv("GH_TOKEN", "fake-token")
    monkeypatch.setenv("DOCS_DEPLOY_KEY", FAKE_KEY)
    monkeypatch.setenv("GITHUB_REF_NAME", current_tag)
    monkeypatch.setenv("REPO_NAME", repo_name)
    monkeypatch.setenv("TARGET_REPO", "OE5XRX/OE5XRX.github.io")


def test_main_first_release_noop(monkeypatch, capsys):
    # Only the current tag exists — no previous release to archive
    _stub_subprocess_for_main(monkeypatch, tags=["v1.0"])
    _set_env(monkeypatch, current_tag="v1.0")
    rc = apm.main()
    captured = capsys.readouterr()
    assert rc == 0
    assert "noop-first-release" in captured.out
    # No clone, no rsync was attempted (the stub would have AssertionError'd
    # on unexpected calls; check_output only got gh release list)


def test_main_same_major_noop(monkeypatch, capsys):
    _stub_subprocess_for_main(monkeypatch, tags=["v1.0", "v1.1"])
    _set_env(monkeypatch, current_tag="v1.1")
    rc = apm.main()
    captured = capsys.readouterr()
    assert rc == 0
    assert "noop-same-major" in captured.out


def test_main_downgrade_errors(monkeypatch, capsys):
    _stub_subprocess_for_main(monkeypatch, tags=["v1.0", "v2.0"])
    _set_env(monkeypatch, current_tag="v1.0")
    rc = apm.main()
    captured = capsys.readouterr()
    assert rc != 0
    assert "error-downgrade" in captured.out or "::error::" in captured.out


def test_main_major_bump_archives(monkeypatch, capsys):
    holder = _stub_subprocess_for_main(
        monkeypatch,
        tags=["v1.0", "v1.5", "v2.0"],
        target_repo_files={
            "index.md": "---\ntitle: Power\n---\nlive content\n",
            "schematic.pdf": b"%PDF-fake\n",
        },
    )
    _set_env(monkeypatch, current_tag="v2.0")
    rc = apm.main()
    captured = capsys.readouterr()
    assert rc == 0
    # Archive directory exists and has the snapshotted content
    archive = holder["path"] / "docs/remote-station/hardware/HW-Module-PowerBoard/v1"
    assert archive.is_dir()
    assert "nav_exclude: true" in (archive / "index.md").read_text()
    # PDF copied verbatim
    assert (archive / "schematic.pdf").read_bytes() == b"%PDF-fake\n"
    assert "archive" in captured.out


def test_main_existing_archive_guard(monkeypatch, capsys):
    holder = _stub_subprocess_for_main(
        monkeypatch,
        tags=["v1.0", "v2.0"],
        target_repo_files={
            "index.md": "live\n",
            "v1/index.md": "already archived previously\n",
        },
    )
    _set_env(monkeypatch, current_tag="v2.0")
    rc = apm.main()
    captured = capsys.readouterr()
    assert rc == 0
    # Existing archive was NOT overwritten
    archive_index = holder["path"] / "docs/remote-station/hardware/HW-Module-PowerBoard/v1/index.md"
    assert archive_index.read_text() == "already archived previously\n"
    assert "exists" in captured.out.lower() or "skip" in captured.out.lower()


# ---------------------------------------------------------------------------
# SSH deploy-key handling
# ---------------------------------------------------------------------------

import os  # noqa: E402
import stat  # noqa: E402
import shlex  # noqa: E402
import subprocess  # noqa: E402

import pytest  # noqa: E402


def test_github_known_hosts_has_all_official_key_types():
    lines = apm.GITHUB_KNOWN_HOSTS.strip().splitlines()
    types = {line.split()[1] for line in lines}
    assert types == {"ssh-ed25519", "ecdsa-sha2-nistp256", "ssh-rsa"}
    assert all(line.startswith("github.com ") for line in lines)


def test_ssh_deploy_key_file_is_0600_and_newline_terminated():
    with apm.ssh_deploy_env(FAKE_KEY) as env:
        parts = shlex.split(env["GIT_SSH_COMMAND"])
        key_path = Path(parts[parts.index("-i") + 1])
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
        text = key_path.read_text()
        assert text.endswith("-----END OPENSSH PRIVATE KEY-----\n")


def test_ssh_deploy_key_normalises_crlf():
    with apm.ssh_deploy_env(FAKE_KEY.replace("\n", "\r\n") + "\r\n") as env:
        parts = shlex.split(env["GIT_SSH_COMMAND"])
        key_path = Path(parts[parts.index("-i") + 1])
        assert "\r" not in key_path.read_text()


def test_ssh_command_is_strict_and_uses_only_the_deploy_key():
    with apm.ssh_deploy_env(FAKE_KEY) as env:
        cmd = env["GIT_SSH_COMMAND"]
        parts = shlex.split(cmd)
        assert parts[0] == "ssh"
        assert "IdentitiesOnly=yes" in parts
        assert "StrictHostKeyChecking=yes" in parts
        assert "StrictHostKeyChecking=no" not in cmd
        kh = [p for p in parts if p.startswith("UserKnownHostsFile=")]
        assert len(kh) == 1
        known_hosts = Path(kh[0].split("=", 1)[1])
        assert known_hosts.read_text() == apm.GITHUB_KNOWN_HOSTS
        assert "SECRETKEYMATERIAL" not in cmd


def test_ssh_deploy_env_cleans_up_on_success():
    with apm.ssh_deploy_env(FAKE_KEY) as env:
        parts = shlex.split(env["GIT_SSH_COMMAND"])
        key_path = Path(parts[parts.index("-i") + 1])
        assert key_path.exists()
    assert not key_path.exists()
    assert not key_path.parent.exists()


def test_ssh_deploy_env_cleans_up_on_exception():
    with pytest.raises(RuntimeError):
        with apm.ssh_deploy_env(FAKE_KEY) as env:
            parts = shlex.split(env["GIT_SSH_COMMAND"])
            key_path = Path(parts[parts.index("-i") + 1])
            raise RuntimeError("boom")
    assert not key_path.parent.exists()


@pytest.mark.parametrize("bad", ["", "   \n", None])
def test_ssh_deploy_env_rejects_empty_key(bad):
    with pytest.raises(ValueError) as exc:
        with apm.ssh_deploy_env(bad):
            pass
    assert "DOCS_DEPLOY_KEY" in str(exc.value)


def test_ssh_deploy_env_preserves_parent_environment(monkeypatch):
    monkeypatch.setenv("SOME_MARKER", "x")
    with apm.ssh_deploy_env(FAKE_KEY) as env:
        assert env["SOME_MARKER"] == "x"


def test_ssh_deploy_env_does_not_leak_key_into_child_env(monkeypatch):
    monkeypatch.setenv("DOCS_DEPLOY_KEY", FAKE_KEY)
    with apm.ssh_deploy_env(FAKE_KEY) as env:
        assert "DOCS_DEPLOY_KEY" not in env
        assert "SECRETKEYMATERIAL" not in "".join(env.values())


def _capture_calls(monkeypatch):
    """Like _stub_subprocess_for_main, but records (args, env, key file
    state) for every check_call."""
    calls = []
    holder = _stub_subprocess_for_main(
        monkeypatch,
        tags=["v1.0", "v2.0"],
        target_repo_files={"index.md": "---\ntitle: P\n---\nlive\n"},
    )
    inner = subprocess.check_call

    def recording(args, *a, **kw):
        env = kw.get("env") or {}
        key_mode = None
        if "GIT_SSH_COMMAND" in env:
            parts = shlex.split(env["GIT_SSH_COMMAND"])
            kp = Path(parts[parts.index("-i") + 1])
            key_mode = stat.S_IMODE(kp.stat().st_mode) if kp.exists() else None
        calls.append((list(args), env.get("GIT_SSH_COMMAND"), key_mode))
        return inner(args, *a, **kw)

    monkeypatch.setattr(subprocess, "check_call", recording)
    return calls, holder


def test_main_clones_and_pushes_over_ssh_with_key(monkeypatch):
    calls, _ = _capture_calls(monkeypatch)
    _set_env(monkeypatch, current_tag="v2.0")
    assert apm.main() == 0
    clone = next(c for c in calls if c[0][:2] == ["git", "clone"])
    push = next(c for c in calls if "push" in c[0])
    assert "git@github.com:OE5XRX/OE5XRX.github.io.git" in clone[0]
    assert not any("x-access-token" in a for c in calls for a in c[0])
    assert not any("https://" in a for c in calls for a in c[0])
    for _args, ssh_cmd, key_mode in (clone, push):
        assert ssh_cmd is not None
        assert key_mode == 0o600


def test_main_removes_key_file_afterwards(monkeypatch):
    calls, _ = _capture_calls(monkeypatch)
    _set_env(monkeypatch, current_tag="v2.0")
    apm.main()
    parts = shlex.split(next(c[1] for c in calls if c[1]))
    assert not Path(parts[parts.index("-i") + 1]).exists()


def test_main_never_prints_key_or_key_path(monkeypatch, capsys):
    calls, _ = _capture_calls(monkeypatch)
    _set_env(monkeypatch, current_tag="v2.0")
    apm.main()
    parts = shlex.split(next(c[1] for c in calls if c[1]))
    key_path = parts[parts.index("-i") + 1]
    out = capsys.readouterr()
    for stream in (out.out, out.err):
        assert "SECRETKEYMATERIAL" not in stream
        assert key_path not in stream
        assert "fake-token" not in stream


def test_main_cleans_up_when_push_fails(monkeypatch, capsys):
    calls, _ = _capture_calls(monkeypatch)
    inner = subprocess.check_call

    def failing(args, *a, **kw):
        if "push" in args:
            raise subprocess.CalledProcessError(1, ["git", "push"])
        return inner(args, *a, **kw)

    monkeypatch.setattr(subprocess, "check_call", failing)
    _set_env(monkeypatch, current_tag="v2.0")
    with pytest.raises(subprocess.CalledProcessError):
        apm.main()
    parts = shlex.split(next(c[1] for c in calls if c[1]))
    assert not Path(parts[parts.index("-i") + 1]).parent.exists()
    out = capsys.readouterr()
    assert "SECRETKEYMATERIAL" not in out.out + out.err


def test_main_missing_key_fails_before_cloning(monkeypatch, capsys):
    calls, _ = _capture_calls(monkeypatch)
    _set_env(monkeypatch, current_tag="v2.0")
    monkeypatch.delenv("DOCS_DEPLOY_KEY")
    assert apm.main() == apm.EXIT_NO_KEY
    assert "DOCS_DEPLOY_KEY" in capsys.readouterr().out
    assert not any(c[0][:2] == ["git", "clone"] for c in calls)


def test_main_noop_does_not_need_key(monkeypatch):
    _stub_subprocess_for_main(monkeypatch, tags=["v1.0", "v1.1"])
    _set_env(monkeypatch, current_tag="v1.1")
    monkeypatch.delenv("DOCS_DEPLOY_KEY")
    assert apm.main() == 0


def test_main_gh_release_list_still_uses_gh_token(monkeypatch):
    _stub_subprocess_for_main(monkeypatch, tags=["v1.0"])
    _set_env(monkeypatch, current_tag="v1.0")
    seen = {}
    inner = subprocess.check_output

    def spy(args, *a, **kw):
        seen["env"] = kw.get("env")
        return inner(args, *a, **kw)

    monkeypatch.setattr(subprocess, "check_output", spy)
    apm.main()
    # gh inherits GH_TOKEN (= github.token) from the process environment
    assert seen["env"] is None
    assert os.environ["GH_TOKEN"] == "fake-token"


def test_main_no_child_process_inherits_the_key(monkeypatch):
    seen = []
    calls, _ = _capture_calls(monkeypatch)
    inner_out = subprocess.check_output  # stub installed by _capture_calls

    def spy_out(args, *a, **kw):
        seen.append(kw.get("env") if kw.get("env") is not None else dict(os.environ))
        return inner_out(args, *a, **kw)

    inner_call = subprocess.check_call  # recording wrapper from _capture_calls

    def spy_call(args, *a, **kw):
        seen.append(kw.get("env") if kw.get("env") is not None else dict(os.environ))
        return inner_call(args, *a, **kw)

    monkeypatch.setattr(subprocess, "check_output", spy_out)
    monkeypatch.setattr(subprocess, "check_call", spy_call)
    _set_env(monkeypatch, current_tag="v2.0")
    assert apm.main() == 0
    assert seen
    for env in seen:
        assert "DOCS_DEPLOY_KEY" not in env
        assert "SECRETKEYMATERIAL" not in "".join(env.values())


def test_main_all_git_commands_run_with_ssh_env(monkeypatch):
    calls, _ = _capture_calls(monkeypatch)
    _set_env(monkeypatch, current_tag="v2.0")
    apm.main()
    git_calls = [c for c in calls if c[0][0] == "git"]
    assert len(git_calls) >= 5
    assert all(c[1] for c in git_calls)
