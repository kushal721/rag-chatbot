"""Documents in a folder (`scripts/ingest.py`, the evaluation runner's `--prepare`)."""

from pathlib import Path

from app.ingest.parse import ParseError, document_kind


def document_files(folder: Path) -> list[Path]:
    """Supported files directly in `folder`, sorted by name. README files and hidden files are
    skipped."""
    files = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.name.startswith(".") or path.stem.upper() == "README":
            continue
        try:
            document_kind(path.name)
        except ParseError:
            continue
        files.append(path)
    return files


def load_documents(folder: Path) -> list[tuple[str, bytes]]:
    """(filename, bytes) for each document file. Raises ValueError with a message to print."""
    if not folder.is_dir():
        raise ValueError(f"{folder} is not a folder.")
    files = document_files(folder)
    if not files:
        raise ValueError(f"No .pdf, .md or .txt documents in {folder}.")
    return [(path.name, path.read_bytes()) for path in files]
