"""assets 同步：首次启动引导与运行期资源更新共用。

不依赖 Updater.exe，只依赖 requests；manifest 结构与 C++ 更新器一致：
{ "version": "...", "files": [{"path", "size", "md5"}] }
"""
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import quote

import requests

from common.logger import get_logger

logger = get_logger('AssetsSync')

ASSETS_BASE_URL = 'https://raw.githubusercontent.com/SwakinX/MoonCancer/main/assets'
ASSETS_MANIFEST_URL = f'{ASSETS_BASE_URL}/manifest.json'
PROXY_PREFIXES = ('https://gh-proxy.com/', 'https://ghfast.top/', 'https://gh-proxy.org/')

_PREFERRED_PROXY = ''
_CONNECT_TIMEOUT = 6
_READ_TIMEOUT = 15
_SESSIONS = {}


def _session(prefix):
    session = _SESSIONS.get(prefix)
    if session is None:
        session = requests.Session()
        _SESSIONS[prefix] = session
    return session


def _base_folder(base_folder=None):
    if base_folder:
        return Path(base_folder)
    # 打包后 cwd 是 <安装目录>/app，资源在上一级
    return Path(os.getcwd()).parent


def _assets_dir(base_folder=None):
    return _base_folder(base_folder) / 'assets'


def assets_ready(base_folder=None):
    """manifest 和 import 期必需的 detect.json 都存在才算就绪。"""
    assets = _assets_dir(base_folder)
    return (assets / 'manifest.json').is_file() and (assets / 'config' / 'detect.json').is_file()


def _candidates():
    if _PREFERRED_PROXY:
        yield _PREFERRED_PROXY
    for prefix in PROXY_PREFIXES:
        if prefix != _PREFERRED_PROXY:
            yield prefix
    yield ''


def _fetch(url, timeout=_READ_TIMEOUT):
    global _PREFERRED_PROXY
    last_error = None
    for prefix in _candidates():
        try:
            response = _session(prefix).get(prefix + url, timeout=(_CONNECT_TIMEOUT, timeout))
            response.raise_for_status()
            _PREFERRED_PROXY = prefix
            return response.content
        except requests.RequestException as e:
            last_error = e
            logger.debug(f'资源请求失败 {prefix or "direct"}: {e}')
    logger.warning(f'资源请求失败: {url} ({last_error})')
    return None


def _file_md5(path):
    digest = hashlib.md5()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url, target, expected_md5=None):
    global _PREFERRED_PROXY
    last_error = None
    for prefix in _candidates():
        tmp = target.with_name(target.name + '.tmp')
        try:
            with _session(prefix).get(prefix + url, timeout=(_CONNECT_TIMEOUT, _READ_TIMEOUT), stream=True) as response:
                response.raise_for_status()
                with open(tmp, 'wb') as f:
                    for chunk in response.iter_content(64 * 1024):
                        if chunk:
                            f.write(chunk)
            if expected_md5 and _file_md5(tmp).lower() != expected_md5.lower():
                raise ValueError('md5 不匹配')
            os.replace(tmp, target)
            _PREFERRED_PROXY = prefix
            return True
        except Exception as e:
            last_error = e
            try:
                tmp.unlink()
            except OSError:
                pass
            logger.debug(f'资源下载失败 {prefix or "direct"}: {url} ({e})')
    logger.warning(f'资源下载失败: {url} ({last_error})')
    return False


def _safe_target(assets_dir, relative_path):
    if not relative_path:
        return None
    rel = Path(relative_path)
    if rel.is_absolute():
        return None
    try:
        target = (assets_dir / rel).resolve()
        target.relative_to(assets_dir.resolve())
    except (OSError, ValueError):
        return None
    return target


def _load_manifest(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _remove_empty_dirs(target, assets_dir):
    parent = target.parent
    while parent != assets_dir and parent.is_dir():
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def sync_assets(base_folder=None, progress=None):
    """同步资源；progress(index, total, path) 可选。

    返回变更数量（>=0），失败返回 -1。失败时保留旧 manifest，下次重试。
    """
    assets_dir = _assets_dir(base_folder)
    manifest_path = assets_dir / 'manifest.json'

    remote_bytes = _fetch(ASSETS_MANIFEST_URL, timeout=10)
    if not remote_bytes:
        return -1
    try:
        remote = json.loads(remote_bytes.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as e:
        logger.warning(f'远端 manifest 解析失败: {e}')
        return -1

    remote_files = remote.get('files')
    if not isinstance(remote_files, list) or not remote_files:
        logger.warning('远端 manifest 文件列表为空')
        return -1

    remote_map = {}
    for item in remote_files:
        if isinstance(item, dict) and item.get('path'):
            remote_map[item['path']] = item

    local = _load_manifest(manifest_path) or {}
    local_files = local.get('files') if isinstance(local.get('files'), list) else []
    local_map = {}
    for item in local_files:
        if isinstance(item, dict) and item.get('path'):
            local_map[item['path']] = item

    logger.info(f"资源版本: local={local.get('version', 'none')}, remote={remote.get('version', 'none')}")
    assets_dir.mkdir(parents=True, exist_ok=True)

    pending = []
    for path, meta in remote_map.items():
        target = _safe_target(assets_dir, path)
        if target is None:
            logger.warning(f'跳过非法资源路径: {path}')
            continue
        local_meta = local_map.get(path)
        if local_meta and target.is_file() and local_meta.get('size') == meta.get('size') and local_meta.get('md5') == meta.get('md5'):
            continue
        pending.append((path, meta, target))

    total = len(pending)
    for _ in range(2):
        failed = []
        for index, (path, meta, target) in enumerate(pending, 1):
            if progress:
                progress(index, total, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            url = f'{ASSETS_BASE_URL}/{quote(path, safe="/")}'
            if not _download(url, target, meta.get('md5')):
                failed.append((path, meta, target))
        pending = failed
        if not pending:
            break

    if pending:
        # 写入部分 manifest，避免下次把已成功的文件全部重下
        failed_paths = {path for path, _, _ in pending}
        partial_files = []
        for path, meta in remote_map.items():
            if path in failed_paths:
                if path in local_map:
                    partial_files.append(local_map[path])
            else:
                partial_files.append(meta)
        partial = dict(remote)
        partial['files'] = partial_files
        try:
            manifest_path.write_text(json.dumps(partial, ensure_ascii=False, indent=4), encoding='utf-8')
        except OSError as e:
            logger.warning(f'写入部分 manifest 失败: {e}')
        logger.warning(f'{len(pending)} 个资源下载失败，已写入部分 manifest，下次重试')
        return -1

    updated = total - len(pending)
    removed = 0
    for path in local_map:
        if path in remote_map:
            continue
        target = _safe_target(assets_dir, path)
        if target is None or not target.is_file():
            continue
        try:
            target.unlink()
            removed += 1
            _remove_empty_dirs(target, assets_dir)
        except OSError as e:
            logger.warning(f'删除旧资源失败 {path}: {e}')

    try:
        manifest_path.write_bytes(remote_bytes)
    except OSError as e:
        logger.warning(f'写入 manifest 失败: {e}')
        return -1

    logger.info(f'资源同步完成: 更新 {updated}, 删除 {removed}')
    return updated + removed
