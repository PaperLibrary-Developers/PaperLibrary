"""Remove only known, unreferenced figure files. Never sweep a library directory."""
import re
from pathlib import Path

from paperlib.domain.workstation_locks import task_lock
from paperlib.legacy.figures import IMAGE_EXTS, resolve_image_path

_GENERATED = re.compile(r"(?:crop_[a-f0-9]{32}\.png|fig_\d{3}\.\w+)")


def cleanup_images(db, pid, rows, *, explicit=False):
    """Call outside paper_writes. Serialize reuse of fig_NNN paths with extraction."""
    if not rows:
        return
    root = Path(db.data_dir).resolve() / "images"
    with task_lock(db, pid, "figure-files"):
        targets = set()
        for row in rows:
            raw = row.get("image_path") or ""
            path = resolve_image_path(db.data_dir, raw)
            if not path:
                continue
            file = Path(path)
            if (not file.is_relative_to(root) or file.suffix.lower() not in IMAGE_EXTS
                    or (not explicit and (file.parent != root / pid or not _GENERATED.fullmatch(file.name)))):
                continue
            # Never follow a symlink or junction to delete a different image.
            if file == root.parent / raw:
                targets.add(file)
        if not targets:
            return
        # Legacy rows can refer to the same file using different relative paths.
        for raw in db.repo.figure_image_paths():
            if not raw:
                continue
            try:
                targets.discard((root.parent / raw.replace("\\", "/").strip()).resolve())
            except (OSError, ValueError):
                return
            if not targets:
                return
        for file in targets:
            try:
                file.unlink(missing_ok=True)
            except OSError:
                pass
