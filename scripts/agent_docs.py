import re
import sys
from pathlib import Path, PurePosixPath
from typing import Final

AGENT_DOCS_DIR: Final[str] = "docs/agents"
ROOT: Final[Path] = Path(__file__).resolve().parent.parent
LINK: Final[re.Pattern[str]] = re.compile(r"\]\(([^)\s]+)\)")
SCHEME: Final[re.Pattern[str]] = re.compile(r"[a-z][a-z0-9+.-]*:", re.IGNORECASE)


def agent_doc_chain(path: str | Path, root: Path) -> list[str]:
    """List the agent docs that apply to a path, outermost first, as repository-relative paths."""
    target = (root / path).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError(f"{path} is outside the repository")

    parts = target.relative_to(root.resolve()).parts
    directories = parts if target.is_dir() else parts[:-1]
    docs = (
        PurePosixPath(AGENT_DOCS_DIR, *directories[:depth], "index.md")
        for depth in range(1, len(directories) + 1)
    )
    return [str(doc) for doc in docs if (root / doc).is_file()]


def list_agent_docs(root: Path) -> list[str]:
    """List every file under the agent docs directory, as repository-relative paths."""
    base = root / AGENT_DOCS_DIR
    if not base.is_dir():
        return []
    files = (path for path in base.rglob("*") if path.is_file() and path.name != ".DS_Store")
    return sorted(path.relative_to(root).as_posix() for path in files)


def relative_links(markdown: str) -> list[str]:
    """List the relative link targets in a Markdown document, without anchors."""
    targets = (target.split("#")[0] for target in LINK.findall(markdown))
    return [target for target in targets if target and not SCHEME.match(target)]


def main(argv: list[str]) -> int:
    """Print the agent docs that apply to the path given on the command line."""
    if len(argv) != 1:
        print("Usage: uv run poe agent-docs <path>", file=sys.stderr)
        return 1

    try:
        docs = agent_doc_chain(Path(argv[0]).resolve(), ROOT)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1

    print("\n".join(docs) if docs else f"No agent docs for {argv[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
