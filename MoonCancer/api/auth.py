# coding: utf-8
"""config/api.json 读写与 Bearer 令牌鉴权（契约《api-contract.md》§1.1/§1.2）。

**盘上格式 v2（多令牌）**：
    {"port": 18765, "tokens": [
        {"name": "default", "token": "<48位hex>"},
        {"name": "pet",     "token": "<48位hex>"}
    ]}
- 每客户端一个令牌——任何有效令牌拥有全部接口权限；权限细分由调用方
  （插件/客户端）自行控制；手工增删直接编辑本文件（mtime 缓存，改完立即生效）；
- v1 单令牌格式 {"token", "port", ...} 兼容读取（视为 name="default"
  的单令牌），下次写入（端口同步/重生成/add_token）时迁移为 v2；
- read_api_config 返回**归一化视图**：v2 字段之外附 `token` 兼容键
  （镜像首个"主令牌"），启动接力（main.py）与设置页旧调用零改动；
- token 生成/回填/失效语义不变：apiEnable 首开生成主令牌；重生成仅轮换主令牌
  （保留其余令牌）；文件一变即生效（按 mtime/size 缓存，无需重启）；
- /v1/status 豁免鉴权（就绪探测用，不含敏感数据——server 路由表标注）。

路径约定：config 目录取 common.config.config_dir（仓库根/config，绝对路径，
与配置方案目录同源）。测试经 monkeypatch _config_dir 指向临时目录。
"""
import json
import logging
import os
import secrets
import threading

from .errors import UNAUTHORIZED, VALIDATION, ApiError

logger = logging.getLogger('MC.api.auth')

# 令牌名审计：check_auth 命中的令牌名按线程带回（server 统一层动作日志
# 消费——[API] {method}{path} token={name} cfg={cfg}，契约 §5.4）。不改
# check_auth 返回值（现有调用零波及）。ThreadingHTTPServer 每连接一线程且
# keep-alive 复用线程：仅在成功命中时写入，401 路径不更新——server 只在
# check_auth 成功返回后读取，不会读到陈旧名。
_auth_local = threading.local()


def last_auth_name():
    """当前线程最近一次 check_auth 命中的令牌名（未命中/未调用返回 None）"""
    return getattr(_auth_local, 'name', None)

_API_FILENAME = 'api.json'

# 读取缓存：key=(mtime_ns, size)——令牌增删/重生成后旧 token 立即失效（§1.2），
# 无需手动失效；进程内写文件后同步刷新缓存
_cache = {}


def _config_dir() -> str:
    """config 根目录（测试可 monkeypatch 指向临时目录）"""
    from common.config import config_dir
    return config_dir


def config_path() -> str:
    return os.path.join(_config_dir(), _API_FILENAME)


def _normalize(raw):
    """原始 JSON → 归一化视图 {port, tokens:[{name,token}]}。

    v1 单令牌视为 name='default' 的单条目；视图附 token 兼容键
    （主令牌 = 首条目）。结构无效返回 None（调用方降级为未配置）。"""
    if not isinstance(raw, dict):
        return None
    raw_tokens = raw.get('tokens')
    if not (isinstance(raw_tokens, list) and raw_tokens):
        tok = raw.get('token')            # v1 兼容
        if not (isinstance(tok, str) and tok):
            return None
        raw_tokens = [{'name': 'default', 'token': tok}]
    entries = []
    for e in raw_tokens:
        if isinstance(e, dict) and isinstance(e.get('token'), str) and e['token']:
            entries.append({'name': str(e.get('name') or f'token{len(entries)}'),
                            'token': e['token']})
    if not entries:
        return None
    data = {'port': raw.get('port'), 'tokens': entries}
    data['token'] = entries[0]['token']       # 兼容键：主令牌（relay/设置页/旧测试）
    return data


def read_api_config():
    """读 config/api.json 并归一化；缺失/损坏/无有效令牌 → None（调用方降级）。"""
    path = config_path()
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    cached = _cache.get(path)
    if cached is not None and cached[0] == key:
        return cached[1]
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        logger.warning(f'api.json 读取失败（按未配置处理）: {path} -> {e!r}')
        return None
    data = _normalize(raw)
    if data is None:
        logger.warning('api.json 内容无效（无可用令牌），按未配置处理')
        return None
    _cache[path] = (key, data)
    return data


def _save(port, entries) -> dict:
    """写 v2 api.json（mkdir-p + 原子替换）并刷新缓存，返回归一化视图。"""
    path = config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = _normalize({'port': port, 'tokens': entries})
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'port': data['port'], 'tokens': data['tokens']},
                  f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    _cache.pop(path, None)      # 下次读取按新 mtime 重建缓存
    logger.info(f'api.json 已写入: port={data["port"]} '
                f'tokens={[e["name"] for e in data["tokens"]]}')
    return data


def write_api_config(token: str, port: int, name: str = 'default') -> dict:
    """写入单令牌 api.json（v2）。既有调用方（ensure/regenerate/测试）语义不变；
    多令牌文件的增删走 add_token / revoke_token，勿用本函数（会丢弃其余令牌）。"""
    return _save(port, [{'name': name, 'token': token}])


def generate_token() -> str:
    """48 位随机 hex token"""
    return secrets.token_hex(24)


def ensure_api_config(port=None) -> dict:
    """确保 api.json 存在且与 cfgGUI 同步（server 启动前调用）。

    - 首次开启（缺失/无效）：生成主令牌落盘；
    - 端口变化（--port 覆盖 / 设置页改 apiPort）：**保留全部令牌**仅同步 port
      （v1 文件顺带迁移为 v2）；
    - 主令牌回填 cfgGUI.apiToken（内存，不落盘 gui.json——api.json 为权威）。
    返回生效配置视图。"""
    from common.config import cfgGUI
    data = read_api_config()
    port = int(port) if port is not None else int(cfgGUI.apiPort.value)
    if data is None:
        data = _save(port, [{'name': 'default', 'token': generate_token()}])
    elif data.get('port') != port:
        data = _save(port, data['tokens'])
    try:
        cfgGUI.set(cfgGUI.apiToken, data['token'], save=False)
    except Exception as e:      # GUI 配置不可用（纯服务场景等）不阻塞
        logger.debug(f'apiToken 回填 GUI 配置失败（忽略）: {e!r}')
    return data


def current_token() -> str:
    """主令牌（api.json 缺失/无效返回 ''，设置页据此显示"未生成"）"""
    return (read_api_config() or {}).get('token') or ''


def current_token_masked() -> str:
    """主令牌掩码（前4…后2，如 a3f9…c2）；未生成返回 ''（设置页展示用）"""
    token = current_token()
    return f'{token[:4]}…{token[-2:]}' if token else ''


def regenerate_token() -> dict:
    """重新生成**主令牌**并落盘（旧主令牌立即失效；其余令牌保留）。
    设置页"重新生成"按钮调用。端口/其余令牌沿用；缺失视为首次生成。"""
    from common.config import cfgGUI
    data = read_api_config()
    port = int(data['port']) if data and data.get('port') else int(cfgGUI.apiPort.value)
    entries = list(data['tokens']) if data else []
    if entries:
        entries[0] = {**entries[0], 'token': generate_token()}
    else:
        entries = [{'name': 'default', 'token': generate_token()}]
    new_data = _save(port, entries)
    try:
        cfgGUI.set(cfgGUI.apiToken, new_data['token'], save=False)
    except Exception as e:      # GUI 配置不可用不阻塞
        logger.debug(f'apiToken 回填 GUI 配置失败（忽略）: {e!r}')
    return new_data


def add_token(name: str) -> dict:
    """新增客户端令牌（名称唯一），返回新条目。

    供令牌管理 UI / 运维脚本调用；手工编辑 api.json 同效。"""
    if not isinstance(name, str) or not name.strip():
        raise ApiError(VALIDATION, f'令牌名称需为非空字符串: {name!r}', detail={'name': name})
    name = name.strip()
    data = read_api_config()
    port = int(data['port']) if data and data.get('port') else 18765
    entries = list(data['tokens']) if data else []
    if any(e['name'] == name for e in entries):
        raise ApiError(VALIDATION, f'令牌名称已存在: {name}', detail={'name': name})
    entry = {'name': name, 'token': generate_token()}
    entries.append(entry)
    _save(port, entries)
    return dict(entry)


def revoke_token(name: str) -> bool:
    """按名称删除令牌（主令牌为最后一条时拒绝——至少保留一个可用令牌）。"""
    data = read_api_config()
    if not data:
        return False
    entries = [e for e in data['tokens'] if e['name'] != name]
    if len(entries) == len(data['tokens']):
        return False                                   # 无此名称
    if not entries:
        logger.warning('拒绝删除最后一个令牌（至少保留主令牌）')
        return False
    _save(data['port'], entries)
    return True


def check_auth(header) -> dict:
    """校验 Authorization: Bearer <token>（契约 §1.2，多令牌）。

    - 头缺失/格式错/不匹配任何令牌 → 401 UNAUTHORIZED；
    - 任何有效令牌拥有全部接口权限（权限细分由调用方/插件侧负责）。
    通过返回命中的令牌条目；命中令牌名经 last_auth_name() 带回（令牌名审计，
    server 动作日志消费）并进 debug 日志。"""
    if not isinstance(header, str) or not header.startswith('Bearer '):
        raise ApiError(UNAUTHORIZED, '缺少 Authorization: Bearer <token>',
                       detail={'header': 'Authorization'})
    token = header[7:].strip()
    data = read_api_config()
    matched = None
    for ent in (data or {}).get('tokens') or []:
        t = ent.get('token') or ''
        try:
            if token and t and secrets.compare_digest(token, t):
                matched = ent
                break
        except TypeError:          # 非 ASCII 等比较异常按不匹配处理
            continue
    if matched is None:
        raise ApiError(UNAUTHORIZED, 'token 无效', detail={'header': 'Authorization'})
    _auth_local.name = matched.get('name')      # 令牌名带回（线程内）
    logger.debug(f'auth ok: token={matched.get("name")}')
    return matched
