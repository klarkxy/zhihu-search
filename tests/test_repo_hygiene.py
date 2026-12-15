"""Repository hygiene tests for zhihu-search docs and skill metadata."""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")


def test_skill_frontmatter_valid() -> None:
    skill_md = ROOT / "skills" / "zhihu-search" / "SKILL.md"
    assert skill_md.is_file(), "skills/zhihu-search/SKILL.md must exist"
    text = skill_md.read_text(encoding="utf-8")
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
    assert m, "SKILL.md must start with YAML frontmatter"
    fm = m.group(1)
    assert re.search(r"^name:\s*zhihu-search\s*$", fm, re.M)
    assert re.search(r"^description:\s*.+", fm, re.M)


def test_top_level_docs_have_no_broken_relative_links() -> None:
    for rel in ("README.md", "AGENT_SETUP.md", "setup/README.md"):
        doc = ROOT / rel
        assert doc.is_file(), f"Missing expected doc: {rel}"
        text = re.sub(r"```[\s\S]*?```", "", doc.read_text(encoding="utf-8"))
        for target in LINK_RE.findall(text):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            file_part = target.split("#", 1)[0]
            if not file_part:
                continue
            resolved = (doc.parent / file_part).resolve()
            assert resolved.exists(), f"{rel}: broken relative link -> {target}"
