"""Tests for .github/scripts/dockerhub_readme.py, the Docker Hub README builder.

The builder runs on every README change on main and its output is what Docker
Hub readers see, so these pin down the contract: it fits Docker Hub's size cap,
every in-page link has a target, nothing points at a relative path (which would
break on Docker Hub), and the AdGuard/Technitium setups are on the page.
"""

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "dockerhub_readme.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("dockerhub_readme", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture(scope="module")
def page(mod):
    return mod.build()


def _outside_fences(text):
    out, fence = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
            continue
        if not fence:
            out.append(line)
    return "\n".join(out)


def _fenced(text):
    out, fence = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
            continue
        if fence:
            out.append(line)
    return "\n".join(out)


def _heading_ids(text):
    return {
        "user-content-" + re.sub(r"[^\w\- ]", "", h.strip().lower()).replace(" ", "-")
        for h in re.findall(r"(?m)^#{1,6} (.*)$", _outside_fences(text))
    }


def test_fits_docker_hub_limit(mod, page):
    assert len(page.encode()) <= mod.LIMIT


def test_main_writes_file_and_reports_size(mod, tmp_path, monkeypatch, capsys):
    out = tmp_path / "dh.md"
    monkeypatch.setattr("sys.argv", ["dockerhub_readme.py", str(out)])
    mod.main()
    assert out.read_text() == mod.build()
    assert "bytes" in capsys.readouterr().out


def test_over_limit_fails_loudly(mod, tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "LIMIT", 100)
    monkeypatch.setattr("sys.argv", ["dockerhub_readme.py", str(tmp_path / "dh.md")])
    with pytest.raises(SystemExit) as e:
        mod.main()
    assert "over the" in str(e.value)
    assert not (tmp_path / "dh.md").exists()


def test_provider_setups_are_on_the_page(page):
    text = _outside_fences(page)
    # One compose serves every provider; only Technitium's own setup steps come over,
    # right after the Quick Start, before Image Tags.
    assert "## AdGuard Home setup" not in text
    assert text.index("## Quick Start") < text.index("## Technitium DNS setup") < text.index("## Image Tags")
    assert "Query Logs (Sqlite)" in text and "Create Token" in text
    assert "BLOCKER_URL" in page and "## Your ad-blocker" in text


def test_github_only_sections_dropped(mod, page):
    for title in mod.DROP:
        assert f"\n## {title}\n" not in page


def test_every_anchor_has_a_target(page):
    ids = _heading_ids(page)
    anchors = re.findall(r"\]\(#([^)\s]+)\)", _outside_fences(page))
    assert anchors, "expected in-page links"
    for a in anchors:
        assert a.startswith("user-content-"), f"anchor without Docker Hub prefix: #{a}"
        assert a in ids, f"anchor has no heading: #{a}"


def test_no_relative_links(page):
    targets = re.findall(r"\]\(([^)\s]+)\)", _outside_fences(page))
    targets += re.findall(r'src="([^"]+)"', page)
    for t in targets:
        assert t.startswith(("#", "https://", "http://")), f"relative link breaks on Docker Hub: {t}"


def test_provider_guides_never_linked(page):
    # Technitium's setup is on the page, so its links stay on the page; the AdGuard
    # guide isn't, so it links to GitHub.
    assert not re.search(r"technitium/README\.md", page)
    assert "](https://github.com/m00grin/ph-intercept/blob/main/adguard/README.md)" in page


def test_dropped_subsection_links_go_to_github(page):
    assert "### Older settings" not in page
    assert "](https://github.com/m00grin/ph-intercept/blob/main/README.md#older-settings)" in page


def test_compose_examples_pull_from_docker_hub(page):
    code = _fenced(page)
    assert "ghcr.io/m00grin/ph-intercept" not in code
    assert code.count("image: m00grin/ph-intercept:latest") == 1


def test_shared_comment_blocks_dropped_but_provider_notes_kept(mod):
    shared = {"# shared one", "# shared two"}
    text = (
        "```yaml\n"
        "# shared one\n# shared two\nA: 1\n"     # fully shared block -> dropped
        "# shared one\n# adguard only\nB: 2\n"   # mixed block -> kept whole
        "```\n"
        "# shared one\n"                         # outside a fence -> untouched
    )
    out = mod.drop_shared_comments(text, shared)
    assert "A: 1" in out and "B: 2" in out
    assert out.count("# shared one") == 2
    assert "# shared two" not in out
    assert "# adguard only" in out


def test_fix_links(mod):
    text = "[a](#intro) [b](#user-content-x) [c](compose.yaml) [d](https://e.com) ```\n[f](g.md)\n```"
    out = mod.fix_links(text)
    assert "](#user-content-intro)" in out
    assert "](#user-content-x)" in out
    assert f"]({mod.BLOB}compose.yaml)" in out
    assert "](https://e.com)" in out


_PROVIDER_COMPOSES = ["compose.yaml"]


def _active(text):
    return [l.rstrip() for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]


def _compose_blocks(text):
    return [b for b in re.findall(r"```yaml\n(.*?)```", text, re.S) if "services:" in b]


def test_docker_hub_composes_keep_every_active_line(page):
    blocks = _compose_blocks(page)
    assert len(blocks) == len(_PROVIDER_COMPOSES)
    for block, src in zip(blocks, _PROVIDER_COMPOSES):
        real = (ROOT / src).read_text().replace("ghcr.io/m00grin/ph-intercept", "m00grin/ph-intercept")
        # Docker runs the image's own healthcheck, so the Docker Hub copy leaves the Podman one out.
        real = re.sub(r"\n    healthcheck:\n(      .*\n)+", "\n", real)
        assert "healthcheck:" not in block
        assert _active(block) == _active(real), src


def test_docker_hub_composes_drop_only_commented_settings(page):
    for block in _compose_blocks(page):
        assert not re.search(r"# (READ_ONLY|HIDE_CLIENT|HIDE_DOMAIN|([A-Z]+_)?IGNORE_(CLIENTS|DOMAINS)):", block)
        assert "and 2-player mode: see Configuration" in block


def test_drop_optional_examples(mod):
    text = ("```yaml\n      A: 1\n\n      # Optional: note\n      # more\n      # B: \"true\"\n\n"
            "      # Optional: active one\n      C: \"\"\n\n    # Optional: docker hint\n    # dns:\n```\n")
    out = mod.drop_optional_examples(text)
    assert "B:" not in out and "C: \"\"" in out and "# dns:" in out and "\n\n\n" not in out


@pytest.mark.parametrize("readme,compose", [
    ("README.md", "compose.yaml"),
    ("adguard/README.md", "adguard/compose.yaml"),
    ("technitium/README.md", "technitium/compose.yaml"),
])
def test_readme_example_compose_matches_compose_file(readme, compose):
    example = re.search(r"```yaml\n(.*?)```", (ROOT / readme).read_text(), re.S).group(1)
    real = (ROOT / compose).read_text()
    # Every setting line (active or commented out) in compose.yaml must be in the README example.
    setting = re.compile(r"^\s*#?\s*([A-Z][A-Z0-9_]*):", re.M)
    assert set(setting.findall(real)) <= set(setting.findall(example)), readme
    assert _active(example) == _active(real), readme


def test_hub_page_keeps_entities_and_drops_only_repeated_setup_notes(page):
    out = page
    assert "## Entities" in out
    assert "**Portainer users:** Skip the `.env` file" in out      # step 1 keeps the instructions
    assert "Portainer Web users" not in out and "CLI users: Create a .env" not in out   # the compose copy goes


@pytest.mark.parametrize("compose", ["compose.yaml", "adguard/compose.yaml", "technitium/compose.yaml", "docs/setup/blocky-compose.yaml"])
def test_compose_healthcheck_matches_dockerfile(compose):
    import json
    import yaml
    hc = yaml.safe_load((ROOT / compose).read_text())["services"]["ph-intercept"]["healthcheck"]
    line = re.search(r"HEALTHCHECK (.*?)\\\n\s*CMD (\[[^\n]*\])", (ROOT / "Dockerfile").read_text(), re.S)
    opts = dict(re.findall(r"--([a-z-]+)=(\S+)", line.group(1)))
    assert hc["test"] == ["CMD", *json.loads(line.group(2))]
    assert (hc["interval"], hc["timeout"], hc["start_period"], str(hc["retries"])) == (
        opts["interval"], opts["timeout"], opts["start-period"], opts["retries"])
