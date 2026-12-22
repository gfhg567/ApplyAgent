"""Local maintenance: sanitized diagnostics, consistent zip backups and safe restore.

Backups contain only local app data owned by ApplyAgent:
- business.sqlite / checkpoints.sqlite (consistent SQLite backup API snapshots)
- vault/ encrypted attachment & secret files
- llm-settings.json (model options + opaque vault reference; never the API key)

Browser profiles (login sessions/cookies) are intentionally excluded. Vault files stay
encrypted with the OS keyring master key, so restoring on a different machine/user may
require re-entering encrypted secrets.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from backend.app.browser.channel import (
    browser_launch_available,
    playwright_chromium_installed,
    resolve_browser_channel,
)
from backend.app.config import AppConfig
from backend.app.domain.exceptions import ApplyAgentError, PolicyDeniedError

APP_VERSION = "0.5.0"
BACKUP_FORMAT = "applyagent-backup"
BACKUP_VERSION = 1
BACKUPS_DIRNAME = "backups"
INCOMING_DIRNAME = "incoming"
MAX_BACKUP_BYTES = 200 * 1024 * 1024
MAX_BACKUP_ENTRIES = 3000
MAX_BACKUP_UNCOMPRESSED_BYTES = 500 * 1024 * 1024
KEEP_BACKUPS = 5

BACKUP_FILENAME_RE = re.compile(
    r"^applyagent-backup-\d{8}-\d{6}(?:-[a-z0-9]{4})?\.zip$"
)
STAGED_RESTORE_RE = re.compile(r"^restore-[a-f0-9]{12}\.zip$")
_LLM_SETTINGS_FILENAME = "llm-settings.json"
_VAULT_DIRNAME = "vault"
_ALLOWED_SINGLE_FILES = {"business.sqlite", "checkpoints.sqlite", _LLM_SETTINGS_FILENAME}
_DIAG_TABLES = (
    "tasks",
    "task_events",
    "human_requests",
    "review_snapshots",
    "submission_attempts",
    "application_records",
    "application_lists",
    "application_list_items",
    "companies",
    "jobs",
    "profile_fields",
    "profile_revisions",
    "resume_versions",
    "memory_entries",
    "vault_secrets",
    "attachments",
    "chat_conversations",
    "chat_messages",
    "authorized_origins",
    "site_experiences",
)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sqlite_snapshot(source: Path, destination: Path) -> None:
    src = sqlite3.connect(str(source), timeout=10.0)
    dst = sqlite3.connect(str(destination))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _backup_meta(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {
        "backup_id": path.name,
        "file_name": path.name,
        "size_bytes": stat.st_size,
        "created_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
    }


def _rotate_backups(backups_dir: Path, keep: int) -> None:
    if keep <= 0:
        return
    candidates = sorted(
        (
            p
            for p in backups_dir.iterdir()
            if p.is_file() and BACKUP_FILENAME_RE.fullmatch(p.name)
        ),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
        reverse=True,
    )
    for stale in candidates[keep:]:
        try:
            stale.unlink()
        except OSError:
            continue


def list_backups(config: AppConfig, *, backups_dir: Path | None = None) -> list[dict[str, Any]]:
    directory = (backups_dir or (config.app_data_dir.resolve() / BACKUPS_DIRNAME)).resolve()
    if not directory.is_dir():
        return []
    items = [
        _backup_meta(path)
        for path in directory.iterdir()
        if path.is_file() and BACKUP_FILENAME_RE.fullmatch(path.name)
    ]
    items.sort(key=lambda item: (item["created_at"], item["backup_id"]), reverse=True)
    return items


def create_backup_archive(
    config: AppConfig,
    *,
    backups_dir: Path | None = None,
    keep: int = KEEP_BACKUPS,
) -> dict[str, Any]:
    """Create a consistent zip backup under app-data/backups and rotate old archives."""
    data_dir = config.app_data_dir.resolve()
    directory = (backups_dir or (data_dir / BACKUPS_DIRNAME)).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    db_source = data_dir / config.db_filename
    if not db_source.is_file():
        raise ApplyAgentError(
            code="BACKUP_FAILED",
            safe_message="本地数据库文件不存在，无法创建备份",
            retryable=False,
        )

    staging = directory / f".staging-{uuid.uuid4().hex[:8]}"
    staging.mkdir(parents=True, exist_ok=False)
    try:
        files: list[dict[str, Any]] = []

        def register(relative_path: str, staged_file: Path) -> None:
            files.append(
                {
                    "path": relative_path,
                    "size": staged_file.stat().st_size,
                    "sha256": _sha256_file(staged_file),
                }
            )

        business_stage = staging / config.db_filename
        _sqlite_snapshot(db_source, business_stage)
        register(config.db_filename, business_stage)

        checkpoints_source = data_dir / config.checkpoints_db_filename
        if checkpoints_source.is_file():
            checkpoints_stage = staging / config.checkpoints_db_filename
            try:
                _sqlite_snapshot(checkpoints_source, checkpoints_stage)
            except sqlite3.Error:
                shutil.copy2(checkpoints_source, checkpoints_stage)
            register(config.checkpoints_db_filename, checkpoints_stage)

        vault_source = data_dir / _VAULT_DIRNAME
        if vault_source.is_dir():
            copied = 0
            for path in sorted(vault_source.rglob("*")):
                if path.is_symlink() or not path.is_file():
                    continue
                copied += 1
                if copied > MAX_BACKUP_ENTRIES:
                    raise ApplyAgentError(
                        code="BACKUP_FAILED",
                        safe_message="加密资料文件数量过多，无法完成备份",
                        retryable=False,
                    )
                relative = path.relative_to(vault_source)
                destination = staging / _VAULT_DIRNAME / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, destination)
                register(f"{_VAULT_DIRNAME}/{relative.as_posix()}", destination)

        llm_source = data_dir / _LLM_SETTINGS_FILENAME
        if llm_source.is_file():
            llm_stage = staging / _LLM_SETTINGS_FILENAME
            shutil.copy2(llm_source, llm_stage)
            register(_LLM_SETTINGS_FILENAME, llm_stage)

        manifest = {
            "format": BACKUP_FORMAT,
            "version": BACKUP_VERSION,
            "app_version": APP_VERSION,
            "created_at": _iso_now(),
            "files": files,
            "notes": (
                "包含本地数据库、任务检查点、加密资料库文件与模型设置（不含 API Key 明文、"
                "浏览器登录会话与系统凭据库密钥）。同机同一用户恢复可保留加密数据；"
                "换机恢复时加密资料可能需要重新录入。"
            ),
        }
        manifest_path = staging / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        stamp = _utc_stamp()
        backup_name = f"applyagent-backup-{stamp}.zip"
        if (directory / backup_name).exists():
            backup_name = f"applyagent-backup-{stamp}-{uuid.uuid4().hex[:4]}.zip"
        final_path = directory / backup_name
        temp_zip = directory / f".{backup_name}.tmp"
        try:
            with zipfile.ZipFile(temp_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.write(manifest_path, "manifest.json")
                for item in files:
                    archive.write(staging / item["path"], item["path"])
            os.replace(temp_zip, final_path)
        finally:
            if temp_zip.exists():
                try:
                    temp_zip.unlink()
                except OSError:
                    pass
        _rotate_backups(directory, keep)
        return _backup_meta(final_path)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _invalid_backup(message: str = "备份文件无效或已损坏，无法恢复") -> ApplyAgentError:
    return ApplyAgentError(code="INVALID_BACKUP", safe_message=message, retryable=False)


def _is_allowed_entry(name: str) -> bool:
    if name in _ALLOWED_SINGLE_FILES:
        return True
    return name.startswith(f"{_VAULT_DIRNAME}/") and len(name) > len(_VAULT_DIRNAME) + 1


def _safe_parts(name: str) -> list[str]:
    if not name or "\\" in name or name.startswith("/") or ":" in name:
        raise _invalid_backup()
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise _invalid_backup()
    return parts


def extract_backup_archive(
    archive_path: Path, extract_dir: Path
) -> tuple[dict[str, Any], list[str]]:
    """Validate a backup zip and extract it into a clean empty directory."""
    try:
        size = archive_path.stat().st_size
    except OSError as exc:
        raise _invalid_backup("找不到备份文件，请重新选择") from exc
    if size > MAX_BACKUP_BYTES:
        raise _invalid_backup("备份文件过大（超过 200MB），无法恢复")
    try:
        archive = zipfile.ZipFile(archive_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise _invalid_backup("备份文件不是有效的 ZIP 压缩包") from exc

    try:
        with archive:
            entries = [info for info in archive.infolist() if not info.is_dir()]
            if not entries or len(entries) > MAX_BACKUP_ENTRIES:
                raise _invalid_backup()
            total_size = 0
            seen: set[str] = set()
            for info in entries:
                name = info.filename
                _safe_parts(name)
                if name != "manifest.json" and not _is_allowed_entry(name):
                    raise _invalid_backup("备份包含无法识别的内容，已停止恢复")
                if name in seen:
                    raise _invalid_backup("备份文件内容重复，已停止恢复")
                if info.flag_bits & 0x1:
                    raise _invalid_backup("不支持加密的压缩包，请导出未加密的备份")
                seen.add(name)
                total_size += max(0, info.file_size)
                if total_size > MAX_BACKUP_UNCOMPRESSED_BYTES:
                    raise _invalid_backup("备份解压后体积过大，无法恢复")
            if "manifest.json" not in seen:
                raise _invalid_backup("备份缺少清单文件，无法确认内容")

            manifest_info = archive.getinfo("manifest.json")
            if manifest_info.file_size > 1024 * 1024:
                raise _invalid_backup()
            try:
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise _invalid_backup("备份清单损坏，无法恢复") from exc
            if not isinstance(manifest, dict):
                raise _invalid_backup()
            if manifest.get("format") != BACKUP_FORMAT:
                raise _invalid_backup("这不是 ApplyAgent 导出的备份文件")
            if manifest.get("version") != BACKUP_VERSION:
                raise _invalid_backup("备份版本不受支持，请使用当前版本的备份文件")
            raw_files = manifest.get("files")
            if not isinstance(raw_files, list) or not raw_files:
                raise _invalid_backup()

            expected: dict[str, dict[str, Any]] = {}
            for item in raw_files:
                if not isinstance(item, dict):
                    raise _invalid_backup()
                item_path = item.get("path")
                item_size = item.get("size")
                item_sha = item.get("sha256")
                if (
                    not isinstance(item_path, str)
                    or not isinstance(item_size, int)
                    or item_size < 0
                    or not isinstance(item_sha, str)
                    or len(item_sha) != 64
                    or not _is_allowed_entry(item_path)
                    or item_path in expected
                ):
                    raise _invalid_backup()
                expected[item_path] = {"size": item_size, "sha256": item_sha}

            if "business.sqlite" not in expected:
                raise _invalid_backup("备份中缺少主数据库，无法恢复")
            content_names = {info.filename for info in entries if info.filename != "manifest.json"}
            if content_names != set(expected):
                raise _invalid_backup("备份清单与文件内容不一致，已停止恢复")

            extract_dir.mkdir(parents=True, exist_ok=True)
            for info in entries:
                if info.filename == "manifest.json":
                    continue
                destination = extract_dir.joinpath(*_safe_parts(info.filename))
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, destination.open("wb") as target:
                    shutil.copyfileobj(source, target, length=1024 * 1024)
                meta = expected[info.filename]
                if destination.stat().st_size != meta["size"] or (
                    _sha256_file(destination) != meta["sha256"]
                ):
                    raise _invalid_backup("备份文件校验失败，文件可能已损坏")

            _check_sqlite_file(
                extract_dir / "business.sqlite",
                required_tables=("tasks", "schema_migrations"),
            )
            checkpoints = extract_dir / "checkpoints.sqlite"
            if checkpoints.is_file():
                _check_sqlite_file(checkpoints, required_tables=())
            return manifest, sorted(expected)
    finally:
        archive.close()


def _check_sqlite_file(path: Path, *, required_tables: tuple[str, ...]) -> None:
    try:
        con = sqlite3.connect(str(path))
    except sqlite3.Error as exc:
        raise _invalid_backup("备份中的数据库无法打开") from exc
    try:
        result = [row[0] for row in con.execute("PRAGMA integrity_check;").fetchall()]
        if result != ["ok"]:
            raise _invalid_backup("备份中的数据库校验失败，文件可能已损坏")
        tables = {
            row[0]
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ).fetchall()
        }
        if any(table not in tables for table in required_tables):
            raise _invalid_backup("备份中的数据库结构不完整，无法恢复")
    except sqlite3.Error as exc:
        raise _invalid_backup("备份中的数据库校验失败") from exc
    finally:
        con.close()


def _copy_owned_files(data_dir: Path, config: AppConfig, destination: Path) -> None:
    """Copy current local app data files into a rollback directory."""
    destination.mkdir(parents=True, exist_ok=True)
    for name in (config.db_filename, config.checkpoints_db_filename, _LLM_SETTINGS_FILENAME):
        source = data_dir / name
        if source.is_file():
            shutil.copy2(source, destination / name)
    vault_source = data_dir / _VAULT_DIRNAME
    if vault_source.is_dir():
        shutil.copytree(vault_source, destination / _VAULT_DIRNAME, dirs_exist_ok=True)


def _remove_owned_files(data_dir: Path, config: AppConfig) -> None:
    for name in (config.db_filename, config.checkpoints_db_filename, _LLM_SETTINGS_FILENAME):
        path = data_dir / name
        if path.exists():
            path.unlink()
    for suffix in ("-wal", "-shm"):
        for name in (config.db_filename, config.checkpoints_db_filename):
            sibling = data_dir / f"{name}{suffix}"
            if sibling.exists():
                sibling.unlink()
    vault_dir = data_dir / _VAULT_DIRNAME
    if vault_dir.exists():
        shutil.rmtree(vault_dir, ignore_errors=False)


def _apply_restored_files(
    data_dir: Path, config: AppConfig, extract_dir: Path, manifest: dict[str, Any]
) -> None:
    restored_names = {item["path"] for item in manifest["files"]}
    for suffix in ("-wal", "-shm"):
        for name in (config.db_filename, config.checkpoints_db_filename):
            sibling = data_dir / f"{name}{suffix}"
            if sibling.exists():
                sibling.unlink()
    for name in (config.db_filename, config.checkpoints_db_filename, _LLM_SETTINGS_FILENAME):
        if name in restored_names:
            os.replace(extract_dir / name, data_dir / name)
        else:
            target = data_dir / name
            if target.exists():
                target.unlink()
    vault_target = data_dir / _VAULT_DIRNAME
    if vault_target.exists():
        shutil.rmtree(vault_target, ignore_errors=False)
    if (extract_dir / _VAULT_DIRNAME).is_dir():
        shutil.copytree(extract_dir / _VAULT_DIRNAME, vault_target)


def perform_restore(
    config: AppConfig,
    staged_path: Path,
    *,
    before_apply: Callable[[], None] | None = None,
    keep_backups: int = KEEP_BACKUPS,
) -> dict[str, Any]:
    """Validate, safety-backup and apply a staged backup; roll back on failure."""
    data_dir = config.app_data_dir.resolve()
    incoming_dir = (data_dir / INCOMING_DIRNAME).resolve()
    staged = staged_path.resolve()
    if staged.parent != incoming_dir:
        raise PolicyDeniedError("恢复文件路径无效")
    if not staged.is_file():
        raise ApplyAgentError(
            code="RESOURCE_NOT_FOUND",
            safe_message="恢复文件不存在，请重新选择备份",
            retryable=False,
        )
    work_root = Path(tempfile.mkdtemp(prefix=".restore-", dir=str(data_dir)))
    extract_dir = work_root / "extract"
    rollback_dir = work_root / "rollback"
    try:
        manifest, files_restored = extract_backup_archive(staged, extract_dir)
        safety_backup = create_backup_archive(config, keep=keep_backups)
        if before_apply is not None:
            before_apply()
        _copy_owned_files(data_dir, config, rollback_dir)
        try:
            _apply_restored_files(data_dir, config, extract_dir, manifest)
        except Exception as exc:
            try:
                _remove_owned_files(data_dir, config)
                for item in rollback_dir.iterdir():
                    if item.is_dir():
                        shutil.copytree(item, data_dir / item.name, dirs_exist_ok=True)
                    else:
                        shutil.copy2(item, data_dir / item.name)
            except Exception:
                pass
            raise ApplyAgentError(
                code="RESTORE_FAILED",
                safe_message="恢复备份失败，已尝试回滚到恢复前状态",
                retryable=False,
            ) from exc
        return {
            "restored": True,
            "needs_restart": True,
            "restored_at": _iso_now(),
            "files_restored": files_restored,
            "safety_backup": safety_backup,
        }
    finally:
        shutil.rmtree(work_root, ignore_errors=True)


def build_diagnostics_report(
    config: AppConfig,
    *,
    runtime_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a sanitized diagnostics snapshot (counts, flags, file sizes; no secrets/PII)."""
    data_dir = config.app_data_dir.resolve()
    table_counts: dict[str, int] = {}
    migrations: list[str] = []
    db_error: str | None = None
    if config.db_path.is_file():
        try:
            con = sqlite3.connect(str(config.db_path), timeout=5.0)
            try:
                for table in _DIAG_TABLES:
                    try:
                        count = con.execute(f"SELECT COUNT(*) FROM {table};").fetchone()[0]
                        table_counts[table] = int(count)
                    except sqlite3.Error:
                        continue
                try:
                    migrations = [
                        str(row[0])
                        for row in con.execute(
                            "SELECT version FROM schema_migrations ORDER BY version;"
                        ).fetchall()
                    ]
                except sqlite3.Error:
                    migrations = []
            finally:
                con.close()
        except sqlite3.Error as exc:
            db_error = type(exc).__name__

    data_entries: list[dict[str, Any]] = []
    if data_dir.is_dir():
        for child in sorted(data_dir.iterdir(), key=lambda p: p.name):
            try:
                if child.is_file():
                    data_entries.append({"name": child.name, "size_bytes": child.stat().st_size})
                elif child.is_dir():
                    data_entries.append({"name": f"{child.name}/", "size_bytes": None})
            except OSError:
                continue

    browser_profiles: list[str] = []
    profiles_dir = config.browser_profiles_dir
    if profiles_dir.is_dir():
        try:
            browser_profiles = sorted(
                child.name for child in profiles_dir.iterdir() if child.is_dir()
            )
        except OSError:
            browser_profiles = []

    backups = list_backups(config)
    report: dict[str, Any] = {
        "generated_at": _iso_now(),
        "app_version": APP_VERSION,
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "data_dir_exists": data_dir.is_dir(),
        "database_error": db_error,
        "schema_migrations": migrations,
        "table_counts": table_counts,
        "app_data_entries": data_entries,
        "browser_profiles": browser_profiles,
        "backup_count": len(backups),
        "latest_backup": backups[0] if backups else None,
        "config_flags": {
            "real_site_pilot": config.real_site_pilot,
            "headless": config.headless,
            "max_concurrent_tasks": config.max_concurrent_tasks,
            "allowed_origin_count": len(config.real_site_allowed_origins),
            "max_upload_bytes": config.max_upload_bytes,
        },
        "browser": {
            "playwright_chromium_installed": playwright_chromium_installed(),
            "resolved_channel": resolve_browser_channel(config),
            "launch_available": browser_launch_available(config),
        },
    }
    if runtime_info:
        report["runtime"] = runtime_info
    return report
