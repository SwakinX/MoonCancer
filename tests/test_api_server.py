# coding:utf-8
"""api.server HTTP 适配器测试（契约《api-contract.md》§3 全表）：全部离线可跑。

起真实 ThreadingHTTPServer（随机端口）+ urllib 请求；registry.invoke 打成
假工具（不触 Detect/Device/TaskService）。覆盖：鉴权 401 / scope 403（含
token 重生成旧 token 立即失效）/ 路由参数校验 / 统一错误体格式 / 501
battle/* / shots 存档与防路径穿越 / 事件流 200 与 410 / 状态门三态与
task/pause|resume（介入模型）/ 令牌名审计日志 / task start 确认门
全流程（HTTP 应答）/ start_server-stop_server 生命周期（含空闲看护线程）。

common.config / common.image / scripts.task.context 以 sys.modules 桩替换
（真实模块连带 qfluentwidgets 与 common.logger 的 logs 目录副作用，保持测试
零磁盘污染、零 Qt 依赖）。约定：sys.path 指向 MoonCancer 包目录。
"""
import json
import pathlib
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

import api  # noqa: E402
from api import auth, confirm, ctxbind, events, server  # noqa: E402
from api.errors import (ApiError, DEVICE_NOT_READY, NOT_FOUND,  # noqa: E402
                        TASK_RUNNING, VALIDATION)
from common.const import __semver__  # noqa: E402

# PNG 直出端点只透传 bytes，样本无需可解码
PNG = b'\x89PNG\r\n\x1a\n' + b'0123456789abcdef'

TOKEN = 'ab' * 24                   # 48 位 hex
CFG = 'c1'                          # 测试配置名（ASCII，避免 URL 编码分支）


class _Item:
    def __init__(self, v):
        self.value = v


class FakeSchedule:
    def __init__(self, paused=False):
        self.paused = paused
        self.calls = []

    def isPaused(self):
        return self.paused

    def setPause(self, pause):
        self.calls.append(pause)
        self.paused = pause


class FakeCtx:
    """status / 状态门 / pause 端点消费的任务上下文替身"""

    def __init__(self, name=CFG, running=True, paused=False, task='battle',
                 device=True, fuse_value=7):
        self.name = name
        self._running = running
        self.schedule = FakeSchedule(paused)
        self.api_paused_at = None
        self.fuse = types.SimpleNamespace(value=fuse_value, max=300, _suspended=False)
        self.task_manager = types.SimpleNamespace(
            current_task=(types.SimpleNamespace(
                task_type=types.SimpleNamespace(value=task)) if task else None))
        self.device = object() if device else None
        self.cfg = types.SimpleNamespace(region=_Item('CN'), simulatorType=_Item('mumu'))

    @property
    def is_running(self):
        return self._running


# ==================== 假 invoke（HTTP 层映射测试的被调对象） ====================

CALLS = []


def fake_invoke(name, cfg=None, **kw):
    CALLS.append((name, cfg, kw))
    if name == 'screenshot':
        return PNG
    if name == 'template':
        if kw.get('ref') == 'base/MENU':
            return PNG
        raise ApiError(NOT_FOUND, f'模板不存在或为占位条目: {kw.get("ref")}',
                       detail={'ref': kw.get('ref')})
    if name == 'query_state':
        if not kw.get('names'):
            raise ApiError(VALIDATION, 'names 不能为空', detail={'names': kw.get('names')})
        return {'isMenu': {'value': True} if kw.get('with_meta', True) else True}
    if name == 'log_tail':
        return {'lines': ['l1'], 'truncated': False}
    if name == 'battle_state':
        return {'turn': np.int64(3), 'pos': (1, 2), 'arr': np.zeros(2), 'cfg': cfg}
    if name == 'ocr':
        return {'echo': dict(kw)}
    if name == 'device_connect':
        return {'connected': True, 'cfg': cfg}
    if name == 'device_disconnect':
        return {'disconnected': True, 'stopped_task': bool(kw.get('force'))}
    if name == 'device_reconnect':
        return {'connected': True, 'stopped_task': True}
    if name == 'task_stop':
        return {'stopped': True}
    if name == 'task_restart':
        raise ApiError(TASK_RUNNING, '任务运行中', detail={'cfg': cfg})
    if name == 'tap':
        return {'ok': True, 'pos': list(kw['pos'])}
    if name == 'list_plans':
        return {'plans': [{'name': CFG}]}
    if name == 'plan_get':
        if cfg == 'ghost':
            raise ApiError(NOT_FOUND, f'配置方案不存在: {cfg}', detail={'name': cfg})
        return {'name': cfg, 'battle_count': 1, 'quest_notes': ''}
    if name == 'plan_update':
        updates = kw.get('updates') or {}
        if 'nope' in updates:
            raise ApiError(VALIDATION, '未知字段: nope', detail={'unknown': ['nope']})
        if cfg == 'busy':
            raise ApiError(TASK_RUNNING, '配置运行中拒写', detail={'cfg': cfg})
        return {'name': cfg, **updates}
    if name == 'detect_catalog':
        return {'catalog_version': f'{__semver__}+0', 'states': []}
    return {'ok': True}


# ==================== common.config / common.image 桩 ====================

def _install_common_config_stub(tmp_dir, port=19999):
    """common.config 桩：cfgGUI 五个 Api 项 + build_config/get_config_list/config_dir"""
    cfggui = types.SimpleNamespace(
        apiEnable=_Item(True), apiPort=_Item(port), apiToken=_Item(''),
        apiIdleResumeMin=_Item(10), currentCfg=_Item(CFG),
        configs=_Item([CFG, 'idle1']),
        set=lambda *a, **k: None)
    stub = types.SimpleNamespace(
        cfgGUI=cfggui, config_dir=str(tmp_dir),
        build_config=lambda name: types.SimpleNamespace(region=_Item('CN'),
                                                        simulatorType=_Item('mumu')),
        get_config_list=lambda: [CFG, 'idle1'])
    return patch.dict(sys.modules, {'common.config': stub}), cfggui


def _install_common_image_stub():
    """common.image 桩：_templates_index 的 IMG 组替身（MENU 8x4、礼装含占位）"""

    def arr(*shape):
        return np.zeros(shape, dtype=np.uint8)

    base = types.SimpleNamespace(_names=['MENU'], MENU=(arr(4, 8, 3), arr(4, 8)))
    img_enum = types.SimpleNamespace(
        BASE=types.SimpleNamespace(value=base),
        IMG_CN=types.SimpleNamespace(value=types.SimpleNamespace(_names=[])),
        IMG_JP=types.SimpleNamespace(value=types.SimpleNamespace(_names=[])),
        REISOU=types.SimpleNamespace(value={'event_ce': None, 'teatime': (arr(2, 3, 3), arr(2, 3))}),
        GRANDDUEL=types.SimpleNamespace(value={'berserker': (arr(2, 3, 3), arr(2, 3))}))
    # common.image 模块桩：属性 IMG 即枚举（_templates_index 经 `from common.image import IMG` 取用）
    return patch.dict(sys.modules, {'common.image': types.SimpleNamespace(IMG=img_enum)})


# ==================== HTTP 客户端辅助 ====================

_PORT = 0       # setUpClass 填充
_httpd = None


def http(method, path, body=None, token=TOKEN, raw_body=None):
    """对测试实例发请求；4xx/5xx 经 HTTPError 返回状态码与错误体（契约错误模型）"""
    url = f'http://127.0.0.1:{_PORT}/v1{path}'
    data = raw_body if raw_body is not None else (
        json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None)
    headers = {'Content-Type': 'application/json'} if data is not None else {}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def jbody(raw):
    return json.loads(raw.decode('utf-8'))


def wait_event(bus, type_, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        evs = [e for e in bus.query(0)[0] if e['type'] == type_]
        if evs:
            return evs
        time.sleep(0.02)
    raise AssertionError(f'等待事件 {type_} 超时')


# ==================== 服务器测试 ====================

class TestServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global _PORT, _httpd
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = pathlib.Path(cls._tmp.name)
        cls.logs = cls.tmp / 'logs'
        (cls.logs / 'QUEST_STUCK_1').mkdir(parents=True)
        (cls.logs / 'Fuse_00.png').write_bytes(PNG)
        (cls.logs / 'QUEST_STUCK_1' / 'shot_01.png').write_bytes(PNG)
        # 类级补丁：配置桩 + api.json + invoke 假工具 + server 接缝
        cfg_p, cls.cfggui = _install_common_config_stub(cls.tmp)
        cfg_p.start()
        cls.addClassCleanup(cfg_p.stop)
        auth_p = patch.object(auth, '_config_dir', lambda: str(cls.tmp))
        auth_p.start()
        cls.addClassCleanup(auth_p.stop)
        auth.write_api_config(TOKEN, 19999)                 # 全 scope token
        inv_p = patch.object(api.registry, 'invoke', fake_invoke)
        inv_p.start()
        cls.addClassCleanup(inv_p.stop)
        cls._seam_patchers = [
            patch.object(server, '_current_cfg', lambda: CFG),
            patch.object(server, '_config_names', lambda: [CFG, 'idle1']),
            patch.object(server, '_get_context',
                         lambda name: FakeCtx(name) if name == CFG else None),
            patch.object(server, '_api_port', lambda: 19999),
            patch.object(server, '_logs_dir', lambda: str(cls.logs)),
            # status device.emulator 探测接缝打桩（真模块 scripts.device.controller
            # 连带重依赖；TTL 缓存换测试专用 dict，防跨类串味）
            patch.object(server, '_emulator_running', lambda cfg: False),
            patch.object(server, '_EMU_CACHE', {}),
            # 待应答弹窗接缝打桩：真模块 scripts.battle.cheat 导入面重
            patch.object(server, '_pending_dialog', lambda name: None),
        ]
        for p in cls._seam_patchers:
            p.start()
            cls.addClassCleanup(p.stop)
        # 真实 HTTP 实例（随机端口）
        _httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.ApiHandler)
        _httpd.daemon_threads = True
        _PORT = _httpd.server_address[1]
        cls._thread = threading.Thread(target=_httpd.serve_forever,
                                       kwargs={'poll_interval': 0.05}, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls):
        _httpd.shutdown()
        _httpd.server_close()
        cls._thread.join(timeout=5)
        cls._tmp.cleanup()

    def setUp(self):
        CALLS.clear()
        # 每测试独立总线
        self.bus = events.EventBus()
        p1 = patch.object(events, '_bus', self.bus)
        p1.start()
        self.addCleanup(p1.stop)

    def _gate_ctx(self, running=True, paused=False):
        """状态门 / pause 端点的稳定 ctx 桩：_get_context 每次返回同一实例，
        pause/resume 的标记与 schedule 变更可跨请求观察"""
        ctx = FakeCtx(CFG, running=running, paused=paused)
        p = patch.object(server, '_get_context',
                         lambda name: ctx if name == CFG else None)
        p.start()
        self.addCleanup(p.stop)
        return ctx

    # ---- 鉴权（契约 §1.2） ----

    def test_401_missing_token(self):
        status, _, raw = http('GET', '/plans', token=None)
        self.assertEqual(status, 401)
        err = jbody(raw)['error']
        self.assertEqual(err['code'], 'UNAUTHORIZED')
        self.assertIn('message', err)

    def test_401_bad_token(self):
        status, _, raw = http('GET', '/plans', token='ff' * 24)
        self.assertEqual(status, 401)
        self.assertEqual(jbody(raw)['error']['code'], 'UNAUTHORIZED')

    def test_401_malformed_header(self):
        status, _, _ = http('GET', '/plans', token='Basic xyz')
        self.assertEqual(status, 401)

    def test_token_regeneration_invalidates_old(self):
        new_token = 'cd' * 24
        auth.write_api_config(new_token, 19999)            # 设置页重生成（§1.2 旧 token 立即失效）
        self.addCleanup(auth.write_api_config, TOKEN, 19999)
        status, _, _ = http('GET', '/plans', token=TOKEN)
        self.assertEqual(status, 401)
        status, _, _ = http('GET', '/plans', token=new_token)
        self.assertEqual(status, 200)

    # ---- status（契约 §3.1，无鉴权） ----

    def test_status_no_auth_and_shape(self):
        self.bus.emit('task.started', CFG, {})
        status, _, raw = http('GET', '/status', token=None)
        self.assertEqual(status, 200)
        data = jbody(raw)
        self.assertEqual(data['version'], __semver__)
        self.assertTrue(data['ready'])
        self.assertEqual(data['api'], {'port': 19999})
        self.assertEqual(data['current_cfg'], CFG)
        self.assertEqual(data['last_event_seq'], 1)
        self.assertEqual([c['name'] for c in data['configs']], [CFG, 'idle1'])
        run = data['configs'][0]
        self.assertEqual(run['running'], True)
        self.assertEqual(run['task'], 'battle')
        self.assertEqual(run['status'], 'running')
        self.assertEqual(run['paused'], False)
        self.assertEqual(run['region'], 'CN')
        self.assertEqual(run['fuse'], {'value': 7, 'max': 300, 'suspended': False})
        self.assertEqual(run['device']['connected'], True)
        self.assertEqual(run['device']['simulator_type'], 'mumu')
        self.assertIsNone(run['device']['process'])        # FakeCtx 无 ce_pid → 未附加
        self.assertEqual(run['device']['emulator'],
                         {'running': False, 'checked_by': 'instance'})   # 探测接缝打桩
        self.assertNotIn('resolved_by', run['device'])     # 不暴露平铺字段
        self.assertNotIn('candidates', run['device'])      # cfg 缺 vmProcessName → 候选降级空
        idle = data['configs'][1]                          # 无上下文配置：读盘（桩）默认值
        self.assertEqual((idle['running'], idle['status'], idle['task']), (False, 'idle', None))
        self.assertEqual(idle['device']['connected'], False)
        self.assertEqual(idle['device']['emulator'],
                         {'running': False, 'checked_by': 'instance'})
        self.assertEqual(idle['fuse'], {'value': 0, 'max': 300, 'suspended': False})

    def test_status_paused_state(self):
        ctx = FakeCtx(CFG, running=True, paused=True)
        with patch.object(server, '_get_context', lambda name: ctx if name == CFG else None):
            _, _, raw = http('GET', '/status')
        entry = jbody(raw)['configs'][0]
        self.assertEqual((entry['status'], entry['paused']), ('paused', True))

    # ---- observe 端点 ----

    def test_plans(self):
        status, _, raw = http('GET', '/plans')
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw)['plans'][0]['name'], CFG)

    # ---- plans/{name} 读写（契约 §3.25：读 task / 写 config，无租约） ----

    def test_plan_get_endpoint(self):
        status, _, raw = http('GET', f'/plans/{CFG}')
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw)['name'], CFG)
        self.assertIn('quest_notes', jbody(raw))
        self.assertEqual(CALLS[-1], ('plan_get', CFG, {}))

    def test_plan_get_unicode_path_unquoted(self):
        status, _, _ = http('GET', '/plans/%E9%BB%98%E8%AE%A4')     # 默认
        self.assertEqual(status, 200)
        self.assertEqual(CALLS[-1][:2], ('plan_get', '默认'))

    def test_plan_get_404(self):
        status, _, raw = http('GET', '/plans/ghost')
        self.assertEqual(status, 404)
        self.assertEqual(jbody(raw)['error']['code'], 'NOT_FOUND')

    def test_plan_patch_endpoint_200(self):
        status, _, raw = http('PATCH', f'/plans/{CFG}', body={'battle_count': 10})
        self.assertEqual(status, 200)
        self.assertEqual(CALLS[-1],
                         ('plan_update', CFG, {'updates': {'battle_count': 10}}))
        self.assertEqual(jbody(raw)['battle_count'], 10)

    def test_plan_patch_validation_400(self):
        status, _, raw = http('PATCH', f'/plans/{CFG}', body={'nope': 1})
        self.assertEqual(status, 400)
        self.assertEqual(jbody(raw)['error']['code'], 'VALIDATION')
        status, _, _ = http('PATCH', f'/plans/{CFG}', raw_body=b'[1,2]')
        self.assertEqual(status, 400)                       # 非对象 body

    def test_plan_patch_running_409(self):
        status, _, raw = http('PATCH', '/plans/busy', body={'battle_count': 5})
        self.assertEqual(status, 409)
        err = jbody(raw)['error']
        self.assertEqual((err['code'], err['detail']['cfg']), ('TASK_RUNNING', 'busy'))

    def test_plan_patch_no_state_gate(self):
        status, _, _ = http('PATCH', f'/plans/{CFG}', body={})
        self.assertEqual(status, 200)                       # 契约 §3.25：写不经状态门（运行中拒写在工具层）

    def test_query_state_validation_and_meta_param(self):
        status, _, raw = http('GET', '/query_state')
        self.assertEqual(status, 400)                       # names 缺失 → VALIDATION（工具层）
        self.assertEqual(jbody(raw)['error']['code'], 'VALIDATION')
        status, _, raw = http('GET', '/query_state?names=isMenu')
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw), {'isMenu': {'value': True}})
        self.assertEqual(CALLS[-1], ('query_state', None, {'names': 'isMenu', 'with_meta': True}))
        status, _, raw = http('GET', '/query_state?names=isMenu&meta=false')
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw), {'isMenu': True})      # 轻量模式
        self.assertEqual(CALLS[-1][2]['with_meta'], False)
        status, _, _ = http('GET', '/query_state?cfg=nope&names=isMenu')
        self.assertEqual(status, 200)                       # cfg 透传（假 invoke 不校验）
        self.assertEqual(CALLS[-1][1], 'nope')

    def test_ocr_endpoint_and_items_mapping(self):
        # 契约 §3.24：rect JSON/逗号两种形式、缺省 None；_ocr_items 富结构映射抽测
        status, _, raw = http('GET', '/ocr')
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw), {'echo': {'rect': None}})
        status, _, raw = http('GET', '/ocr?rect=[0.1,0.2,0.5,0.8]')
        self.assertEqual(jbody(raw), {'echo': {'rect': [0.1, 0.2, 0.5, 0.8]}})
        status, _, _ = http('GET', '/ocr?rect=0.1,0.2,0.5,0.8')
        self.assertEqual(CALLS[-1][2]['rect'], [0.1, 0.2, 0.5, 0.8])
        status, _, raw = http('GET', '/ocr?rect=bad')
        self.assertEqual(status, 400)
        self.assertEqual(jbody(raw)['error']['code'], 'VALIDATION')
        # 纯函数：RapidOCR 三元组 → 相对坐标富结构
        from api.tools import _ocr_items, _rel_rect
        from api.errors import ApiError as _AE
        fake = types.SimpleNamespace(
            txts=[' AP 40 ', '确定'], scores=[0.98765, 0.5],
            boxes=[[[100, 200], [228, 200], [228, 216], [100, 216]],
                   [[640, 600], [700, 600], [700, 620], [640, 620]]])
        items = _ocr_items(fake, 1280, 720)
        self.assertEqual(items[0], {'text': 'AP 40',
                                    'box': [100 / 1280, 200 / 720, 228 / 1280, 216 / 720],
                                    'center': [164 / 1280, 208 / 720], 'confidence': 0.9877})
        self.assertEqual(items[1]['confidence'], 0.5)
        self.assertEqual(_rel_rect([0, 0, 1, 1]), (0.0, 0.0, 1.0, 1.0))
        with self.assertRaises(_AE):
            _rel_rect([0.5, 0.5, 0.2, 0.8])

    def test_ocr_numpy_regression(self):
        # txts/scores/boxes 为 numpy 数组时不得用 `x or []` 判空
        #（ndarray 布尔歧义 ValueError）——契约 §3.24 富结构映射
        from api.tools import _ocr_items
        fake = types.SimpleNamespace(
            txts=['AP 40'],
            scores=np.array([0.98765]),
            boxes=np.array([[[100, 200], [228, 200], [228, 216], [100, 216]]]))
        items = _ocr_items(fake, 1280, 720)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['box'], [100 / 1280, 200 / 720, 228 / 1280, 216 / 720])
        # 全 None（空帧）安全返回 []
        self.assertEqual(_ocr_items(types.SimpleNamespace(txts=None, scores=None,
                                                           boxes=None), 1280, 720), [])

    def test_device_lifecycle_routes(self):
        # 契约 §3.27：三个端点均不经状态门（对比 act/tap 状态门 409）；force 透传
        status, _, raw = http('POST', '/device/connect', body={'cfg': CFG})
        self.assertEqual(status, 200)
        self.assertTrue(jbody(raw)['connected'])
        status, _, _ = http('POST', '/device/disconnect', body={'force': True})
        self.assertEqual(status, 200)
        self.assertEqual(CALLS[-1], ('device_disconnect', None, {'force': True}))
        status, _, _ = http('POST', '/device/reconnect')
        self.assertEqual(status, 200)
        # 对照：act/tap 任务运行中 → 409 TASK_RUNNING（生命周期端点不在此列）
        status, _, raw = http('POST', '/act/tap', body={'pos': [0.5, 0.5]})
        self.assertEqual(status, 409)
        self.assertEqual(jbody(raw)['error']['code'], 'TASK_RUNNING')

    def test_keepalive_body_drain_on_404(self):
        # 未知路径带 body → 404 JSON 且请求体已排空；
        # 同一 keep-alive 连接的下一请求（task/restart）不被残留 body 污染
        import http.client
        conn = http.client.HTTPConnection('127.0.0.1', _PORT)
        try:
            conn.request('POST', '/v1/nope', body='{"x":"y"}',
                         headers={'Authorization': f'Bearer {TOKEN}',
                                  'Content-Type': 'application/json'})
            r1 = conn.getresponse()
            self.assertEqual(r1.status, 404)
            self.assertIn('application/json', r1.getheader('Content-Type'))
            r1.read()
            conn.request('POST', '/v1/task/restart', body='{}',
                         headers={'Authorization': f'Bearer {TOKEN}',
                                  'Content-Type': 'application/json'})
            r2 = conn.getresponse()
            d2 = r2.read()
            self.assertIn('application/json', r2.getheader('Content-Type'))  # 不是 501 裸 HTML
            self.assertEqual(r2.status, 409)      # fake_invoke task_restart → TASK_RUNNING
            self.assertEqual(json.loads(d2)['error']['code'], 'TASK_RUNNING')
        finally:
            conn.close()

    def test_battle_state_jsonify_fallback(self):
        status, _, raw = http('GET', '/battle_state')
        self.assertEqual(status, 200)
        data = jbody(raw)
        self.assertEqual(data['turn'], 3)                   # numpy 标量 → int
        self.assertEqual(data['pos'], [1, 2])               # tuple → list
        self.assertEqual(data['arr'], [0.0, 0.0])           # ndarray → list

    def test_detect_catalog(self):
        status, _, raw = http('GET', '/detect_catalog')
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw)['catalog_version'], f'{__semver__}+0')

    def test_logs_params(self):
        status, _, raw = http('GET', '/logs?cfg=main')
        self.assertEqual(status, 200)
        self.assertEqual(CALLS[-1], ('log_tail', None, {'n': 100, 'source': 'main'}))
        status, _, _ = http('GET', '/logs?cfg=c1&tail=30')
        self.assertEqual(status, 200)
        self.assertEqual(CALLS[-1], ('log_tail', CFG, {'n': 30}))
        status, _, _ = http('GET', '/logs')                 # cfg 省略 → 当前配置语义
        self.assertEqual(status, 200)
        self.assertEqual(CALLS[-1], ('log_tail', None, {'n': 100}))
        status, _, raw = http('GET', '/logs?tail=abc')
        self.assertEqual(status, 400)
        self.assertEqual(jbody(raw)['error']['code'], 'VALIDATION')

    # ---- 事件流（契约 §3.22） ----

    def test_events_poll_and_410(self):
        for i in range(3):
            self.bus.emit('task.progress', CFG, {'i': i})
        status, _, raw = http('GET', '/events')             # since 省略 = 只收新事件
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw), {'events': [], 'last_seq': 3})
        status, _, raw = http('GET', '/events?since=0')
        self.assertEqual(status, 200)
        data = jbody(raw)
        self.assertEqual([e['seq'] for e in data['events']], [1, 2, 3])
        self.assertEqual(data['last_seq'], 3)
        self.assertEqual(set(data['events'][0]), {'seq', 'ts', 'type', 'cfg', 'data'})
        status, _, raw = http('GET', '/events?since=abc')
        self.assertEqual(status, 400)
        status, _, raw = http('GET', '/events?since=1')
        self.assertEqual(status, 200)
        self.assertEqual(len(jbody(raw)['events']), 2)

    def test_events_truncated_410(self):
        small = events.EventBus(max_buffer=3)
        with patch.object(events, '_bus', small):
            for _ in range(5):
                small.emit('t', CFG, {})
            status, _, raw = http('GET', '/events?since=1')
        self.assertEqual(status, 410)
        err = jbody(raw)['error']
        self.assertEqual((err['code'], err['detail']['oldest_seq']),
                         ('EVENTS_TRUNCATED', 3))

    # ---- battle/*（契约 §3.15：v1 按键序列包装；状态门同 act） ----

    def test_battle_routes_state_gate_running_409(self):
        # 默认 FakeCtx running=True → 状态门前置拒绝（未触工具）
        for path, body in (('/battle/tap_card', {'index': 0}),
                           ('/battle/cast_skill', {'slot': 'A'}),
                           ('/battle/order_change', {'out': 1, 'in': 1}),
                           ('/battle/select_enemy', {'pos': 1})):
            status, _, raw = http('POST', path, body={'cfg': CFG, **body})
            self.assertEqual(status, 409, path)
            err = jbody(raw)['error']
            self.assertEqual(err['code'], 'TASK_RUNNING', path)
            self.assertEqual(err['detail'], {'cfg': CFG}, path)
        self.assertEqual(CALLS, [])                         # 门前置，未触工具

    def test_battle_routes_dispatch_when_not_running(self):
        self._gate_ctx(running=False)
        http('POST', '/battle/tap_card', body={'cfg': CFG, 'index': 2, 'wait': 100})
        self.assertEqual(CALLS[-1], ('battle_tap_card', CFG, {'index': 2, 'wait': 100}))
        http('POST', '/battle/cast_skill', body={'cfg': CFG, 'slot': 'A', 'target': 2})
        self.assertEqual(CALLS[-1], ('battle_cast_skill', CFG,
                                     {'slot': 'A', 'target': 2, 'wait': 0}))
        http('POST', '/battle/order_change', body={'cfg': CFG, 'out': 1, 'in': 6})
        self.assertEqual(CALLS[-1], ('battle_order_change', CFG,
                                     {'out': 1, 'swap_in': 6, 'wait': 0}))   # "in"→swap_in 换名
        http('POST', '/battle/select_enemy', body={'cfg': CFG, 'pos': 3})
        self.assertEqual(CALLS[-1], ('battle_select_enemy', CFG, {'pos': 3, 'wait': 0}))

    def test_battle_routes_allowed_when_paused(self):
        self._gate_ctx(running=True, paused=True)
        status, _, raw = http('POST', '/battle/tap_card', body={'index': 1})
        self.assertEqual(status, 200)                       # 任务已暂停 → 放行
        self.assertEqual(jbody(raw), {'ok': True})          # fake_invoke 兜底响应

    def test_battle_unknown_subpath_404(self):
        # 未知 battle 子路径 → 404（端点不存在）
        status, _, raw = http('POST', '/battle/no_such')
        self.assertEqual(status, 404)
        self.assertEqual(jbody(raw)['error']['code'], 'NOT_FOUND')

    # ---- 状态门（契约 §3.10/§3.26/§5.3） ----

    def test_act_state_gate_running_409(self):
        status, _, raw = http('POST', '/act/tap', body={'cfg': CFG, 'pos': [0.5, 0.5]})
        self.assertEqual(status, 409)
        err = jbody(raw)['error']
        self.assertEqual(err['code'], 'TASK_RUNNING')
        self.assertEqual(err['detail'], {'cfg': CFG})
        self.assertIn('task/pause', err['message'])         # 提示介入路径
        self.assertEqual(CALLS, [])                         # 门前置，未触工具

    def test_state_gate_paused_and_not_running_allow(self):
        ctx = self._gate_ctx(running=True, paused=True)
        status, _, raw = http('POST', '/act/tap', body={'pos': [0.5, 0.5]})
        self.assertEqual(status, 200)                       # 任务已暂停 → 放行
        self.assertEqual(jbody(raw)['ok'], True)
        ctx._running = False
        status, _, _ = http('POST', '/act/swipe',
                            body={'begin': [0, 0], 'end': [1, 1]})
        self.assertEqual(status, 200)                       # 未运行 → 放行

    def test_state_gate_observe_and_task_exempt(self):
        self._gate_ctx(running=True, paused=False)
        status, _, _ = http('GET', '/battle_state')         # observe 不受门限
        self.assertEqual(status, 200)
        status, _, raw = http('POST', '/task/stop',
                              body={'cfg': CFG, 'reason': 'x'})   # task 不受门限（大红按钮）
        self.assertEqual(status, 200)
        self.assertEqual(CALLS[-1][:2], ('task_stop', CFG))
        status, _, _ = http('PATCH', f'/plans/{CFG}', body={})              # plans 写不经状态门
        self.assertEqual(status, 200)

    def test_cheat_routes_state_gate(self):
        cases = (('GET', '/cheat/status', None),
                 ('POST', '/cheat/enhance', {'count': 2}),
                 ('POST', '/cheat/enhance_from_screen', {}),
                 ('POST', '/cheat/kill_all', {'enemy_count': 2}),
                 ('POST', '/cheat/clean', {}))
        for method, path, body in cases:
            status, _, raw = http(method, path, body=body)
            self.assertEqual(status, 409, path)
            self.assertEqual(jbody(raw)['error']['code'], 'TASK_RUNNING', path)
        self.assertEqual(CALLS, [])                         # 门前置，未触工具

    def test_cheat_routes_allowed_when_paused(self):
        self._gate_ctx(running=True, paused=True)
        status, _, raw = http('GET', '/cheat/status?cfg=c1')
        self.assertEqual(status, 200)
        self.assertEqual(CALLS[-1][:2], ('cheat_status', 'c1'))
        status, _, raw = http('POST', '/cheat/enhance',
                              body={'count': 2, 'atk': 9})
        self.assertEqual(status, 200)
        self.assertEqual(CALLS[-1], ('cheat_enhance', None,
                                     {'count': 2, 'atk': 9, 'hp': None, 'hpul': None, 'npl': None}))
        status, _, _ = http('POST', '/cheat/kill_all', body={'servant_count': 3})
        self.assertEqual(CALLS[-1], ('cheat_kill_all', None,
                                     {'enemy_count': None, 'servant_count': 3}))
        status, _, _ = http('POST', '/cheat/enhance_from_screen', body={})
        self.assertEqual(status, 200)
        self.assertEqual(CALLS[-1][:2], ('cheat_enhance_from_screen', None))  # 缺省当前配置
        status, _, _ = http('POST', '/cheat/clean', body={'cfg': CFG})
        self.assertEqual(CALLS[-1][:2], ('cheat_clean', CFG))

    def test_app_launch_state_gate(self):
        ctx = self._gate_ctx(running=True, paused=False)
        status, _, _ = http('POST', '/app/launch', body={'cfg': CFG})
        self.assertEqual(status, 409)
        ctx.schedule.paused = True
        status, _, _ = http('POST', '/app/launch', body={'cfg': CFG})
        self.assertEqual(status, 200)                       # 暂停后放行

    # ---- task/pause | task/resume（契约 §3.19 介入模型） ----

    def test_task_pause_resume_roundtrip(self):
        ctx = self._gate_ctx(running=True, paused=False)
        status, _, raw = http('POST', '/task/pause', body={'cfg': CFG})
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw), {'paused': True, 'already': False})
        self.assertTrue(ctx.schedule.paused)                # 暂停即静默
        self.assertIsNotNone(ctx.api_paused_at)             # 自动恢复凭据标记
        ev = wait_event(self.bus, 'task.paused')[0]
        self.assertEqual((ev['cfg'], ev['data']), (CFG, {'reason': 'api'}))
        # 状态门随暂停放行
        status, _, _ = http('POST', '/act/tap', body={'pos': [0.5, 0.5]})
        self.assertEqual(status, 200)
        # 重复 pause 幂等
        status, _, raw = http('POST', '/task/pause', body={})
        self.assertEqual(jbody(raw), {'paused': True, 'already': True})
        # resume
        status, _, raw = http('POST', '/task/resume', body={'cfg': CFG})
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw), {'resumed': True, 'already': False})
        self.assertFalse(ctx.schedule.paused)
        self.assertIsNone(ctx.api_paused_at)
        ev = wait_event(self.bus, 'task.resumed')[0]
        self.assertEqual((ev['cfg'], ev['data']), (CFG, {'reason': 'api'}))
        # 幂等 resume
        status, _, raw = http('POST', '/task/resume', body={})
        self.assertEqual(jbody(raw), {'resumed': True, 'already': True})
        # 恢复后状态门复拒（运行中未暂停）
        status, _, _ = http('POST', '/act/tap', body={'pos': [0.5, 0.5]})
        self.assertEqual(status, 409)

    def test_task_pause_idle_config_idempotent(self):
        ctx = self._gate_ctx(running=False)
        status, _, raw = http('POST', '/task/pause', body={})
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw), {'paused': True, 'already': True})
        self.assertEqual(ctx.schedule.calls, [])            # 未运行不触 schedule
        self.assertEqual(self.bus.query(0)[0], [])          # 不发事件

    def test_task_pause_user_paused_not_marked(self):
        ctx = self._gate_ctx(running=True, paused=True)     # 用户手动暂停
        status, _, raw = http('POST', '/task/pause', body={})
        self.assertEqual(jbody(raw), {'paused': True, 'already': True})
        self.assertIsNone(ctx.api_paused_at)                # 手动暂停不归 API 管（自动恢复不误触）

    def test_task_pause_unknown_cfg_404(self):
        status, _, raw = http('POST', '/task/pause', body={'cfg': 'ghost'})
        self.assertEqual(status, 404)
        self.assertEqual(jbody(raw)['error']['code'], 'NOT_FOUND')

    # ---- 令牌名审计（契约 §5.4） ----

    def test_action_audit_log_token_name(self):
        self._gate_ctx(running=True, paused=True)           # 放行路径，走完 handler
        with self.assertLogs('MC.api.server', level='INFO') as cm:
            status, _, _ = http('POST', '/act/tap', body={'pos': [0.5, 0.5]})
        self.assertEqual(status, 200)
        line = ' '.join(cm.output)
        self.assertIn('[API] POST /v1/act/tap', line)
        self.assertIn('token=default', line)                # 命中令牌名（auth.last_auth_name）
        self.assertIn('cfg=c1', line)
        with self.assertNoLogs('MC.api.server', level='INFO'):
            http('GET', '/battle_state')                    # observe 轮询不记审计

    # ---- 截图端点（契约 §3.3/§3.4） ----

    def test_shots_current_headers(self):
        status, headers, raw = http('GET', '/shots/current')
        self.assertEqual(status, 200)
        self.assertTrue(headers['Content-Type'].startswith('image/png'))
        self.assertEqual(raw, PNG)
        self.assertIn('X-Shot-Id', headers)
        self.assertIn('X-Shot-Ts', headers)
        status, _, _ = http('GET', '/shots/current?cfg=c1')
        self.assertEqual(CALLS[-1], ('screenshot', CFG, {}))

    def test_shots_by_id_and_traversal(self):
        status, _, raw = http('GET', '/shots/Fuse_00')
        self.assertEqual(status, 200)
        self.assertEqual(raw, PNG)
        status, _, _ = http('GET', '/shots/Fuse_00.png')    # 容错带后缀
        self.assertEqual(status, 200)
        status, _, _ = http('GET', '/shots/QUEST_STUCK_1/shot_01')
        self.assertEqual(status, 200)
        for bad in ('/shots/..%2F..%2Fpyproject.toml',      # ../.. 编码穿越
                    '/shots/a%5C..%5C..%5Cx',               # 反斜杠穿越
                    '/shots/....//config',                  # 变体（空段/点段）
                    '/shots/..',
                    '/shots/nonexistent'):
            status, _, raw = http('GET', bad)
            self.assertEqual(status, 404, bad)
            self.assertEqual(jbody(raw)['error']['code'], 'NOT_FOUND', bad)

    def test_shots_format_validation(self):
        # format/quality 参数校验：非法值 400 VALIDATION；缺省/format=png 原样 PNG
        for q in ('/shots/current?format=webp',
                  '/shots/current?format=jpeg&quality=0',
                  '/shots/current?format=jpeg&quality=96',
                  '/shots/current?format=jpeg&quality=x',
                  '/shots/Fuse_00?format=jpeg&quality=1.5'):
            status, _, raw = http('GET', q)
            self.assertEqual(status, 400, q)
            self.assertEqual(jbody(raw)['error']['code'], 'VALIDATION', q)
        status, headers, raw = http('GET', '/shots/current?format=png')
        self.assertEqual((status, raw), (200, PNG))
        self.assertTrue(headers['Content-Type'].startswith('image/png'))

    def test_shots_jpeg_roundtrip(self):
        # jpeg 转码往返：真 PNG 存档 → format=jpeg 出 image/jpeg 且体积显著
        # 压缩、cv2 可解码；cv2 不可用则跳过（同 test_quest_region 环境探测约定）
        try:
            import cv2
            import numpy as np
        except Exception as e:
            self.skipTest(f'cv2 环境不可用: {e}')
        # 噪声图（贴近真实游戏帧的复杂度）：PNG 难压、JPEG 显著小；
        # 纯色图不适用——DEFLATE 对平坦区域无损极优，JPEG 反而更大
        rng = np.random.default_rng(42)
        img = rng.integers(0, 256, (720, 1280, 3), dtype=np.uint8)
        real_png = cv2.imencode('.png', img)[1].tobytes()
        probe = type(self).logs / 'JpegProbe.png'
        probe.write_bytes(real_png)
        status, headers, raw = http('GET', '/shots/JpegProbe?format=jpeg')
        self.assertEqual(status, 200)
        self.assertTrue(headers['Content-Type'].startswith('image/jpeg'))
        self.assertLess(len(raw), len(real_png) // 4)        # 数量级压缩（实态 ~1/8）
        decoded = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(decoded.shape, (720, 1280, 3))

    # ---- 模板端点（契约 §3.8） ----

    def test_templates_png(self):
        status, headers, raw = http('GET', '/templates/base/MENU')
        self.assertEqual(status, 200)
        self.assertTrue(headers['Content-Type'].startswith('image/png'))
        self.assertEqual(raw, PNG)
        status, _, _ = http('GET', '/templates/base/NOPE')
        self.assertEqual(status, 404)
        status, _, _ = http('GET', '/templates/unknown/N')
        self.assertEqual(status, 404)                       # 假 invoke 未注册组 → NOT_FOUND

    def test_templates_index(self):
        idx = {'templates': [{'ref': 'base/MENU', 'size': [8, 4],
                              'used_by': ['isMenu'], 'placeholder': False}]}
        with patch.object(server, '_templates_index', lambda: idx):
            status, _, raw = http('GET', '/templates')
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw)['templates'][0]['ref'], 'base/MENU')

    def test_templates_index_builder(self):
        # _templates_index 真实构建逻辑（common.image 桩 + 目录 used_by 反查）
        img_p = _install_common_image_stub()
        img_p.start()
        self.addCleanup(img_p.stop)
        cat_p = patch('api.meta.load_catalog',
                      lambda: {'states': [{'name': 'isMenu',
                                           'meta': {'templates': ['base/MENU']}}]})
        cat_p.start()
        self.addCleanup(cat_p.stop)
        idx = server._templates_index()
        refs = {t['ref']: t for t in idx['templates']}
        self.assertEqual(refs['base/MENU']['size'], [8, 4])
        self.assertEqual(refs['base/MENU']['used_by'], ['isMenu'])
        self.assertFalse(refs['base/MENU']['placeholder'])
        self.assertTrue(refs['reisou/event_ce']['placeholder'])      # 占位条目
        self.assertIsNone(refs['reisou/event_ce']['size'])
        self.assertEqual(refs['reisou/teatime']['size'], [3, 2])
        self.assertIn('grandduel/berserker', refs)

    # ---- task 端点（契约 §3.16-18） ----

    def test_task_stop(self):
        status, _, raw = http('POST', '/task/stop',
                              body={'cfg': CFG, 'reason': 'user requested'})
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw), {'stopped': True})
        self.assertEqual(CALLS[-1], ('task_stop', CFG, {'reason': 'user requested'}))
        status, _, _ = http('POST', '/task/stop', body={})  # cfg/reason 缺省
        self.assertEqual(CALLS[-1], ('task_stop', None, {'reason': 'user requested'}))
        # wait/timeout 仅在 body 显式携带时透传（缺省由工具层取默认）
        http('POST', '/task/stop', body={'cfg': CFG, 'wait': False})
        self.assertEqual(CALLS[-1], ('task_stop', CFG,
                                     {'reason': 'user requested', 'wait': False}))
        http('POST', '/task/stop', body={'cfg': CFG, 'wait': True, 'timeout': 3})
        self.assertEqual(CALLS[-1], ('task_stop', CFG,
                                     {'reason': 'user requested', 'wait': True, 'timeout': 3}))

    def test_status_pending_dialog_exposed(self):
        # 任务停在人工弹窗上时 status.device.pending_dialog 如实暴露
        pend = {'kind': 'process_select', 'cfg': CFG,
                'candidates': [{'pid': 33184, 'start': '21:50:05'}]}
        with patch.object(server, '_pending_dialog',
                          lambda name: dict(pend) if name == CFG else None):
            status, _, raw = http('GET', '/status')
        self.assertEqual(status, 200)
        dev = jbody(raw)['configs'][0]['device']
        self.assertEqual(dev['pending_dialog'], pend)
        # 无待应答弹窗：不带该键（省载荷）
        status, _, raw = http('GET', '/status')
        self.assertNotIn('pending_dialog', jbody(raw)['configs'][0]['device'])

    def test_task_restart_maps_409(self):
        status, _, raw = http('POST', '/task/restart', body={'cfg': CFG})
        self.assertEqual(status, 409)
        err = jbody(raw)['error']
        self.assertEqual((err['code'], err['detail']['cfg']), (TASK_RUNNING, CFG))

    def _patch_api_ctx(self, running=False):
        """task_start 的 ctx 解析桩（task_start 在调用期经 ctxbind 导入）"""
        api_ctx = types.SimpleNamespace(name=CFG, is_running=running)
        p = patch.object(ctxbind, 'resolve_ctx', lambda cfg=None: api_ctx)
        p.start()
        self.addCleanup(p.stop)
        return api_ctx

    def test_task_start_plain_202(self):
        # 显式 wait=false 才是 202 异步受理（缺省为同步等待）
        self._patch_api_ctx()
        with patch.object(confirm, '_submit_task', lambda c, t, a, count=None, quest_pos=None, config_override=None: True):
            status, _, raw = http('POST', '/task/start',
                                  body={'cfg': CFG, 'task': 'battle', 'auto_start': True,
                                        'count': 5, 'quest_pos': 2, 'wait': False})
        self.assertEqual(status, 202)
        self.assertEqual(jbody(raw), {'accepted': True})

    def test_task_start_validation(self):
        status, _, raw = http('POST', '/task/start', body={'task': 'nope'})
        self.assertEqual(status, 400)
        self.assertEqual(jbody(raw)['error']['code'], 'VALIDATION')
        status, _, _ = http('POST', '/task/start', body={})
        self.assertEqual(status, 400)

    def test_task_wait_route_passthrough(self):
        # /v1/task/wait（重挂原语）→ confirm.wait_task，cfg 透传
        captured = {}

        def fake_wait_task(cfg=None):
            captured['cfg'] = cfg
            return {'done': False, 'running': False}

        with patch.object(confirm, 'wait_task', fake_wait_task):
            status, _, raw = http('POST', '/task/wait', body={'cfg': CFG})
        self.assertEqual(status, 200)
        self.assertEqual(jbody(raw), {'done': False, 'running': False})
        self.assertEqual(captured['cfg'], CFG)

    # ---- 请求体与路由兜底 ----

    def test_post_invalid_json(self):
        status, _, raw = http('POST', '/task/stop', raw_body=b'{oops')
        self.assertEqual(status, 400)
        self.assertEqual(jbody(raw)['error']['code'], 'VALIDATION')
        status, _, _ = http('POST', '/task/stop', raw_body=b'[1,2]')
        self.assertEqual(status, 400)                       # 非对象 body

    def test_unknown_route_404(self):
        status, _, raw = http('GET', '/nope')
        self.assertEqual(status, 404)
        self.assertEqual(jbody(raw)['error']['code'], 'NOT_FOUND')
        status, _, _ = http('POST', '/plans')               # 方法不匹配
        self.assertEqual(status, 404)
        try:                                                # 缺 /v1 前缀
            with urllib.request.urlopen(f'http://127.0.0.1:{_PORT}/status', timeout=5) as resp:
                status = resp.status
        except urllib.error.HTTPError as e:
            status = e.code
        self.assertEqual(status, 404)

    def test_device_not_ready_mapping(self):
        def boom(name, cfg=None, **kw):
            CALLS.append((name, cfg, kw))
            raise ApiError(DEVICE_NOT_READY, '设备不可用', detail={'cfg': cfg})

        with patch.object(api.registry, 'invoke', boom):
            status, _, raw = http('GET', '/battle_state?cfg=c1')
        self.assertEqual(status, 409)
        self.assertEqual(jbody(raw)['error']['code'], 'DEVICE_NOT_READY')

    # ---- 服务端加固断言 ----

    def test_handler_socket_timeout_30(self):
        # 套接字读超时 30s：慢/死连接不永久占用请求线程（防回退断言）
        self.assertEqual(server.ApiHandler.timeout, 30)

    # ---- 生命周期（start_server / stop_server） ----

    def test_lifecycle(self):
        probe = socket.socket()
        probe.bind(('127.0.0.1', 0))
        free_port = probe.getsockname()[1]
        probe.close()
        self.cfggui.apiPort.value = free_port               # stub cfgGUI（ensure_api_config 取值）
        self.addCleanup(setattr, self.cfggui.apiPort, 'value', 19999)
        bind_p = patch.object(events, 'bind_task_service', lambda *a: True)
        port_p = patch.object(server, '_api_port', lambda: free_port)
        for p in (bind_p, port_p):
            p.start()
            self.addCleanup(p.stop)
        with patch.object(server, '_api_enabled', lambda: False):
            self.assertFalse(server.start_server())         # apiEnable 关 → 不启动
            self.assertFalse(server.is_running())
        with patch.object(server, '_api_enabled', lambda: True):
            self.assertTrue(server.start_server())
            self.assertTrue(server.is_running())
            self.assertTrue(server.start_server())          # 幂等
            self.assertIsNotNone(server._idle_thread)       # 空闲看护线程随服务拉起
            self.assertTrue(server._idle_thread.is_alive())
            with urllib.request.urlopen(f'http://127.0.0.1:{free_port}/v1/status',
                                        timeout=5) as resp:
                data = json.loads(resp.read())
            self.assertTrue(data['ready'])
            self.assertEqual(data['api']['port'], free_port)
            self.assertTrue(server.stop_server())
            self.assertFalse(server.stop_server())          # 幂等
            self.assertFalse(server.is_running())
            self.assertIsNone(server._idle_thread)          # 看护线程随服务停止
            with self.assertRaises(urllib.error.URLError):
                urllib.request.urlopen(f'http://127.0.0.1:{free_port}/v1/status', timeout=3)


if __name__ == '__main__':
    unittest.main()
