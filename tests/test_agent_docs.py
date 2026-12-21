import re
from pathlib import Path
from typing import Final

import pytest
from scripts.agent_docs import (
    AGENT_DOCS_DIR,
    agent_doc_chain,
    list_agent_docs,
    main,
    relative_links,
)

ROOT: Final[Path] = Path(__file__).resolve().parent.parent
GUIDES: Final[tuple[Path, ...]] = (
    ROOT / "AGENTS.md",
    *(ROOT / doc for doc in list_agent_docs(ROOT)),
    *sorted((ROOT / ".claude" / "skills").glob("*/SKILL.md")),
)
PATH_PREFIXES: Final[tuple[str, ...]] = (
    "src/",
    "tests/",
    "docs/",
    "migrations/",
    "scripts/",
    ".claude/",
    ".github/",
)
CODE_SPAN: Final[re.Pattern[str]] = re.compile(r"`([^`\s]+)`")


def _references(guide: Path) -> list[tuple[str, Path]]:
    text = guide.read_text(encoding="utf-8")
    references = [(target, (guide.parent / target).resolve()) for target in relative_links(text)]

    references.extend(
        (span, ROOT / span.split("#")[0].rstrip(".,:;"))
        for span in CODE_SPAN.findall(text)
        if span.startswith(PATH_PREFIXES) and not any(c in span for c in "*<>{}$")
    )

    return references


@pytest.mark.parametrize("guide", GUIDES, ids=lambda path: str(path.relative_to(ROOT)))
def test_guide_references_exist(guide: Path) -> None:
    missing = [target for target, path in _references(guide) if not path.exists()]

    assert not missing


def test_agent_docs_mirror_existing_directories() -> None:
    docs = list_agent_docs(ROOT)

    invalid = [
        doc
        for doc in docs
        if Path(doc).name != "index.md"
        or not (ROOT / Path(doc).parent.relative_to(AGENT_DOCS_DIR)).is_dir()
    ]

    assert docs
    assert not invalid


def test_agent_docs_cover_every_app_layer() -> None:
    layers = [
        path.name for path in (ROOT / "src" / "app").iterdir() if (path / "__init__.py").is_file()
    ]

    missing = [
        layer
        for layer in layers
        if not (ROOT / AGENT_DOCS_DIR / "src" / "app" / layer / "index.md").is_file()
    ]
    leftover = [path for name in ("AGENTS.md", "CLAUDE.md") for path in (ROOT / "src").rglob(name)]

    assert layers
    assert not missing
    assert not leftover


def _touch(root: Path, *paths: str) -> None:
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).touch()


def test_chain_lists_docs_outermost_first(tmp_path: Path) -> None:
    _touch(
        tmp_path,
        "docs/agents/src/index.md",
        "docs/agents/src/app/infra/index.md",
        "src/app/infra/base.py",
    )

    assert agent_doc_chain("src/app/infra/base.py", tmp_path) == [
        "docs/agents/src/index.md",
        "docs/agents/src/app/infra/index.md",
    ]
    assert agent_doc_chain("src/app/infra", tmp_path) == agent_doc_chain(
        "src/app/infra/new.py", tmp_path
    )
    assert agent_doc_chain(tmp_path / "src" / "main.py", tmp_path) == ["docs/agents/src/index.md"]
    assert agent_doc_chain("Dockerfile", tmp_path) == []
    assert agent_doc_chain(".", tmp_path) == []


def test_chain_rejects_paths_outside_the_repository(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="outside the repository"):
        agent_doc_chain("../elsewhere.py", tmp_path)


def test_list_agent_docs_skips_os_metadata(tmp_path: Path) -> None:
    assert list_agent_docs(tmp_path) == []

    _touch(
        tmp_path, "docs/agents/tests/index.md", "docs/agents/src/index.md", "docs/agents/.DS_Store"
    )

    assert list_agent_docs(tmp_path) == ["docs/agents/src/index.md", "docs/agents/tests/index.md"]


def test_relative_links_drop_anchors_and_external_targets() -> None:
    markdown = "[a](../x.md#y) [b](https://e.com) [c](#top) [d](mailto:a@b.c) [e](y/index.md)"

    assert relative_links(markdown) == ["../x.md", "y/index.md"]


def test_main_prints_the_chain(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(ROOT)

    assert main(["src/app/infra/storage/base.py"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "docs/agents/src/app/index.md",
        "docs/agents/src/app/infra/index.md",
    ]

    assert main(["pyproject.toml"]) == 0
    assert capsys.readouterr().out == "No agent docs for pyproject.toml\n"


def test_main_rejects_bad_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 1
    assert main(["/"]) == 1
    assert "Usage" in capsys.readouterr().err
