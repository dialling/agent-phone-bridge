from __future__ import annotations

import json
import re
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


class TaskFolderError(RuntimeError):
    pass


@dataclass
class TaskFolderInfo:
    task_id: str
    name: str
    status: str  # ACTIVE | COMMITTED | DISCARDED
    folder_path: str
    rel_path: str
    inbound_path: str
    task_md_path: str
    file_uri: str
    requirement: str
    created_at: str
    imported_files: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class TaskFolderManager:
    """Creates and manages isolated per-task folders inside `<workspace_root>/tasks/` visible in Antigravity's left sidebar."""

    def __init__(self, workspace_root: Path, tasks_dir_name: str = "tasks") -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.tasks_root = (
            (self.workspace_root / tasks_dir_name).resolve()
            if tasks_dir_name.strip()
            else self.workspace_root
        )

    @staticmethod
    def _slugify(name: str) -> str:
        cleaned = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "_", name.strip()).strip("_.-")
        return cleaned[:42] or "voice_task"

    def _assert_inside_tasks_root(self, target: Path) -> Path:
        resolved = target.expanduser().resolve()
        try:
            resolved.relative_to(self.tasks_root)
        except ValueError as exc:
            raise TaskFolderError(f"Path Jail violation: {resolved} is outside {self.tasks_root}") from exc
        if resolved == self.tasks_root:
            raise TaskFolderError("Refusing to operate directly on tasks_root itself.")
        return resolved

    def open_task_folder(
        self,
        task_name: str,
        requirement: str,
        phone_context: str = "",
    ) -> TaskFolderInfo:
        """Create a dedicated, visible task workspace directory under `<workspace_root>/tasks/`."""
        self.tasks_root.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        ts = now.strftime("%Y%m%d_%H%M%S")
        slug = self._slugify(task_name)
        folder_name = f"{ts}_{slug}"
        folder = (self.tasks_root / folder_name).resolve()
        counter = 1
        while folder.exists():
            folder = (self.tasks_root / f"{folder_name}_{counter}").resolve()
            counter += 1

        inbound = folder / "inbound"
        output_dir = folder / "output"
        folder.mkdir(parents=True, exist_ok=False)
        inbound.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)

        task_id = f"vht_{ts}_{counter}"
        created_at = datetime.now(timezone.utc).isoformat()
        rel_path = folder.relative_to(self.workspace_root).as_posix()

        task_md = folder / "TASK.md"
        phone_block = f"\n## Type-C 手机上下文\n\n{phone_context.strip()}\n" if phone_context.strip() else ""
        task_md.write_text(
            f"# {task_name.strip() or slug}\n\n"
            f"- **Task ID**: `{task_id}`\n"
            f"- **Created**: `{created_at}`\n"
            f"- **Workspace Path**: `{rel_path}`\n"
            f"- **Status**: `ACTIVE`\n\n"
            f"## 需求说明\n\n{requirement.strip()}\n"
            f"{phone_block}\n"
            "## 目录约定\n\n"
            "- `inbound/`：通过 Type-C 从手机拉取的原始文件与截屏（含 SHA-256 校验记录）\n"
            "- `output/`：整理、编译、生成后的最终交付产物\n",
            encoding="utf-8",
        )

        info = TaskFolderInfo(
            task_id=task_id,
            name=folder.name,
            status="ACTIVE",
            folder_path=str(folder),
            rel_path=rel_path,
            inbound_path=str(inbound),
            task_md_path=str(task_md),
            file_uri=task_md.as_uri(),
            requirement=requirement.strip(),
            created_at=created_at,
            imported_files=[],
        )
        self._write_meta(folder, info)
        return info

    def _meta_path(self, folder: Path) -> Path:
        return folder / ".task_meta.json"

    def _write_meta(self, folder: Path, info: TaskFolderInfo) -> None:
        self._meta_path(folder).write_text(
            json.dumps(info.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _read_meta(self, folder: Path) -> Optional[TaskFolderInfo]:
        mp = self._meta_path(folder)
        if not mp.exists():
            return None
        try:
            data = json.loads(mp.read_text(encoding="utf-8"))
            return TaskFolderInfo(**data)
        except Exception:
            return None

    def list_task_folders(self, limit: int = 20) -> List[TaskFolderInfo]:
        if not self.tasks_root.exists():
            return []
        items: List[TaskFolderInfo] = []
        for entry in sorted(self.tasks_root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if not entry.is_dir():
                continue
            info = self._read_meta(entry)
            if info is not None:
                items.append(info)
            else:
                task_md = entry / "TASK.md"
                items.append(
                    TaskFolderInfo(
                        task_id=entry.name,
                        name=entry.name,
                        status="ACTIVE",
                        folder_path=str(entry.resolve()),
                        rel_path=entry.resolve().relative_to(self.workspace_root).as_posix(),
                        inbound_path=str((entry / "inbound").resolve()),
                        task_md_path=str(task_md.resolve()),
                        file_uri=(task_md if task_md.exists() else entry).resolve().as_uri(),
                        requirement="",
                        created_at="",
                    )
                )
            if len(items) >= limit:
                break
        return items

    def record_imported_file(self, task_dir: Path, file_record: Dict[str, Any]) -> TaskFolderInfo:
        folder = self._assert_inside_tasks_root(task_dir)
        info = self._read_meta(folder)
        if info is None:
            raise TaskFolderError(f"Task metadata missing in {folder}")
        info.imported_files.append(file_record)
        self._write_meta(folder, info)
        return info

    def finalize_task_folder(
        self,
        task_dir: Path,
        action: str,
        final_name: str = "",
        summary: str = "",
    ) -> Dict[str, Any]:
        """Finalize a dedicated task folder:
        - `commit`: optionally rename to a clean semantic name under `tasks/`, write `RECEIPT.json`, mark COMMITTED.
        - `discard`: safely delete the temporary task folder inside `tasks/`.
        """
        folder = self._assert_inside_tasks_root(task_dir)
        if not folder.exists():
            raise TaskFolderError(f"Task folder does not exist: {folder}")

        act = action.strip().lower()
        if act == "discard":
            shutil.rmtree(folder)
            return {"ok": True, "action": "discard", "deleted_path": str(folder)}

        if act != "commit":
            raise TaskFolderError(f"Unsupported finalize action: {action} (expected 'commit' or 'discard')")

        info = self._read_meta(folder)
        target_folder = folder
        if final_name.strip():
            slug = self._slugify(final_name)
            candidate = (self.tasks_root / slug).resolve()
            if candidate != folder:
                idx = 1
                while candidate.exists():
                    candidate = (self.tasks_root / f"{slug}_{idx}").resolve()
                    idx += 1
                folder.rename(candidate)
                target_folder = candidate

        rel_path = target_folder.relative_to(self.workspace_root).as_posix()
        task_md = target_folder / "TASK.md"
        if info is not None:
            info.name = target_folder.name
            info.status = "COMMITTED"
            info.folder_path = str(target_folder)
            info.rel_path = rel_path
            info.inbound_path = str((target_folder / "inbound").resolve())
            info.task_md_path = str(task_md.resolve())
            info.file_uri = (task_md if task_md.exists() else target_folder).resolve().as_uri()
            self._write_meta(target_folder, info)

        files_list = sorted(
            p.relative_to(target_folder).as_posix()
            for p in target_folder.rglob("*")
            if p.is_file() and p.name not in {".task_meta.json", "RECEIPT.json"}
        )
        receipt = {
            "task_id": info.task_id if info else target_folder.name,
            "name": target_folder.name,
            "status": "COMMITTED",
            "committed_at": datetime.now(timezone.utc).isoformat(),
            "final_path": str(target_folder),
            "rel_path": rel_path,
            "summary": summary.strip(),
            "imported_files": info.imported_files if info else [],
            "deliverable_files": files_list,
        }
        (target_folder / "RECEIPT.json").write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return {"ok": True, "action": "commit", "receipt": receipt}
