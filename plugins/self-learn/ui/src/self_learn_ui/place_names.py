"""Place names and folder hints for the UI, using only the host's supplied text."""
from pathlib import PurePosixPath, PureWindowsPath


def short_name(label: str) -> str:
    path = label.replace("\\", "/")
    if path.startswith(("/", "~/")) or PureWindowsPath(label).is_absolute():
        return PurePosixPath(path).name or label
    return label


def parent_tail(path: str | None, *, parent: str | None = None) -> str:
    if not isinstance(parent, str) or not parent:
        if not isinstance(path, str):
            return ""
        parent = path.replace("\\", "/").rstrip("/").rpartition("/")[0]
    parts = [part for part in parent.replace("\\", "/").split("/") if part]
    return "/".join(parts[-2:])
