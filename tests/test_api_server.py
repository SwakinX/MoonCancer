"""使用本机随机端口与临时令牌测试 MCP 协议。"""
import asyncio
import pathlib
import socket
import sys
import threading
import types
from unittest.mock import patch

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))
from api import auth, confirm, events, server
from api.errors import ApiError


@pytest.fixture
def service(tmp_path, monkeypatch):
    cfg = types.SimpleNamespace(apiEnable=types.SimpleNamespace(value=True),
                                apiLan=types.SimpleNamespace(value=False))
    monkeypatch.setitem(sys.modules, 'common.config', types.SimpleNamespace(cfgGUI=cfg))
    monkeypatch.setattr(auth, '_config_dir', lambda: str(tmp_path))
    monkeypatch.setattr(events, 'bind_task_service', lambda: None)
    monkeypatch.setattr(events, 'unbind_task_service', lambda: None)
    monkeypatch.setattr(server, '_logs_dir', lambda: str(tmp_path))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    assert server.start_server(port)
    assert server.start_server(port)
    assert server.is_running()
    yield f'http://127.0.0.1:{port}/mcp'
    server.stop_server()
    assert not server.is_running()


def test_stopping_thread_is_not_a_running_service(monkeypatch):
    thread = types.SimpleNamespace(is_alive=lambda: True)
    srv = types.SimpleNamespace(started=True, should_exit=True)
    monkeypatch.setattr(server, '_thread', thread)
    monkeypatch.setattr(server, '_server', srv)
    assert not server.is_running()
    with pytest.raises(RuntimeError, match='停止中'):
        server.start_server()


def test_access_and_rotation(service):
    async def check():
        transport = httpx.ASGITransport(app=server._app(True), client=('192.168.1.20', 11111))
        async with httpx.AsyncClient(transport=transport) as client:
            url = 'http://192.168.1.2:18765/missing'
            assert (await client.get(url)).status_code == 401
            token = auth.current_token()
            headers = {'Authorization': 'Bearer ' + token}
            assert (await client.get(url, headers=headers)).status_code == 404
            auth.regenerate_token()
            assert (await client.get(url, headers=headers)).status_code == 401
            assert (await client.get(url, headers={'Host': 'untrusted.example'})).status_code == 403
            assert (await client.get(url, headers={'Origin': 'https://untrusted.example'})).status_code == 403
    asyncio.run(check())


def test_lan_requires_token_for_loopback_mcp(service):
    # 同一个本机监听器使用局域网鉴权策略，不对外开放测试端口。
    server.stop_server()
    port = int(service.split(':')[-1].split('/')[0])
    app = server._app(True)
    with patch.object(server, '_app', return_value=app):
        server.start_server(port)
    with httpx.Client(trust_env=False) as client:
        request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}
        headers = {'Accept': 'application/json, text/event-stream'}
        assert client.post(service, json=request, headers=headers).status_code == 401
        headers['Authorization'] = 'Bearer ' + auth.current_token()
        assert client.post(service, json=request, headers=headers).status_code == 200
        auth.regenerate_token()
        assert client.post(service, json=request, headers=headers).status_code == 401


def test_mcp_tools(service, tmp_path):
    (tmp_path / 'Fuse_1.png').write_bytes(b'png')

    async def check():
        async with httpx.AsyncClient(trust_env=False) as client:
            async with streamable_http_client(service, http_client=client) as (read, write, _):
                async with ClientSession(read, write) as session:
                    init = await session.initialize()
                    tools = {t.name: t for t in (await session.list_tools()).tools}
                    assert {'task_run', 'task_wait', 'task_restart', 'task_force_stop_all', 'task_stop',
                            'task_pause', 'task_resume', 'status', 'device_connect', 'device_reconnect'} <= tools.keys()
                    prompts = [init.instructions]
                    for name in ('task_run', 'task_restart', 'task_wait'):
                        prompts.append(tools[name].description)
                        assert 'run_in_background' not in tools[name].inputSchema['properties']
                    for prompt in prompts:
                        assert '宿主后台执行' in prompt
                        assert '只做一次启动确认' in prompt and 'task_wait 跳过确认' in prompt
                        assert '只续等原作业' in prompt
                        for token in ('DSH', 'pwsh', 'job_output', 'run_in_background', '.ps1'):
                            assert token not in prompt
                    assert '宿主后台执行' not in tools['task_stop'].description
                    assert 'cfg' in tools['status'].inputSchema['properties']
                    assert 'keyword' in tools['detect_catalog'].inputSchema['properties']
                    ocr = {'full_text': '强化任务', 'items': [
                        {'text': '强化任务', 'center': [0.123457, 0.25], 'box': [0, 0, 1, 1]}]}
                    with patch.object(server.registry, 'invoke', return_value=ocr) as read_ocr:
                        short = await session.call_tool('ocr', {'cfg': '小号'})
                        assert short.content[0].text == '强化任务 @ (0.123,0.250)'
                        assert short.structuredContent == ocr
                        assert (await session.call_tool('ocr', {'mode': 'text'})).content[0].text == '强化任务'
                        full = await session.call_tool('ocr', {'mode': 'full'})
                        assert '强化任务' in full.content[0].text and '0.123457' in full.content[0].text
                        read_ocr.assert_called_with('ocr')
                    props = tools['task_run'].inputSchema['properties']
                    assert not {'wait', 'count'} & props.keys()
                    for config in (props['config_override'], tools['plan_update'].inputSchema['properties']['updates']):
                        assert {'launch_cmdline', 'device', 'instance_id', 'battle_count'} <= config['properties'].keys()
                    for bad in ({'count': 1}, {'wait': False}, {'config_override': {'battle_count': 201}}):
                        assert (await session.call_tool('task_run', {'task': 'battle', **bad})).isError
                    assert (await session.call_tool('shot_get', {'shot_id': '../x'})).isError
                    image = await session.call_tool('shot_get', {'shot_id': 'Fuse_1'})
                    assert image.content[0].mimeType == 'image/png'
                    cfg = {'launch_cmdline': 'Emulator.exe', 'device': '127.0.0.1:5555', 'instance_id': 2}
                    with patch.object(server.registry, 'invoke', return_value=cfg) as invoke:
                        saved = await session.call_tool('plan_update', {'cfg': 'A', 'updates': cfg})
                        assert saved.structuredContent == cfg
                        invoke.assert_called_once_with('plan_update', cfg='A', updates=cfg)
                    with patch.object(confirm, 'task_start', return_value=(None, None)) as start, \
                            patch.object(confirm, 'wait_task', return_value={'exited': True}) as wait:
                        result = await session.call_tool('task_run', {'task': 'battle', 'config_override': cfg})
                        assert result.structuredContent == {'exited': True}
                        start.assert_called_once_with(task='battle', config_override=cfg)
                        wait.assert_awaited_once()
    asyncio.run(check())


def test_wait_does_not_block_stop(service):
    async def check():
        entered, finished = threading.Event(), threading.Event()

        async def wait(ctx, run):
            entered.set()
            assert await asyncio.to_thread(finished.wait, 10)
            return {'exited': True, 'run_id': run}

        async with httpx.AsyncClient(trust_env=False) as client:
            async with streamable_http_client(service, http_client=client) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    with patch.object(confirm, 'current_run', return_value=('A', 'one')), \
                            patch.object(confirm, 'wait_task', wait), \
                            patch.object(server.registry, 'invoke', return_value={'stopped': True}) as stop:
                        pending = asyncio.create_task(session.call_tool('task_wait', {'cfg': 'A'}))
                        try:
                            assert await asyncio.to_thread(entered.wait, 5)
                            result = await asyncio.wait_for(session.call_tool('task_stop', {'cfg': 'A'}), 5)
                            assert result.structuredContent['stopped']
                            stop.assert_called_once_with('task_stop', cfg='A')
                            assert not pending.done()
                        finally:
                            finished.set()
                        assert (await asyncio.wait_for(pending, 5)).structuredContent['run_id'] == 'one'

    asyncio.run(check())


@pytest.mark.parametrize('tool', ['battle_tap_card', 'tap', 'launch_app', 'cheat_status'])
def test_state_gate(tool):
    ctx = types.SimpleNamespace(name='A', is_running=True, schedule=types.SimpleNamespace(isPaused=lambda: False))
    with patch.object(server, '_get_context', return_value=ctx), patch.object(server, '_config_names', return_value=['A']):
        with pytest.raises(ApiError):
            server._dispatch(tool, {'cfg': 'A'})
        ctx.is_running = False
        with patch.object(server.registry, 'invoke') as invoke:
            server._dispatch(tool, {'cfg': 'A'})
            invoke.assert_called_once_with(tool, cfg='A')


def test_targeted_status_rejects_corrupt_config(monkeypatch, tmp_path):
    from common import config
    monkeypatch.setattr(config, 'config_dir', str(tmp_path))
    (tmp_path / 'A').mkdir()
    (tmp_path / 'A' / 'config.json').write_text('{', encoding='utf-8')
    monkeypatch.setattr(server, '_config_names', lambda: ['A'])
    monkeypatch.setattr(server, '_get_context', lambda name: None)
    with pytest.raises(ApiError, match='无法读取配置'):
        server._configs_snapshot('A')


def test_targeted_status_does_not_probe_other_instances(monkeypatch):
    from scripts.task import context
    cfg = types.SimpleNamespace(**{s.attr: types.SimpleNamespace(value=1) for s in server.plans.FIELD_SPECS})
    cfg.simulatorType.value = 'mumu'
    cfg.eatApple.value = '金苹果'
    cfg.fuseFrames.value = 600
    target = types.SimpleNamespace(name='小号', cfg=cfg, is_running=False, device=None,
                                   fuse=types.SimpleNamespace(max=450))
    peer = types.SimpleNamespace(name='日常', cfg=cfg, is_running=True)
    from common import config
    monkeypatch.setattr(config, 'build_config', lambda _, *, strict: cfg)
    monkeypatch.setattr(context, 'all_contexts', lambda: [target, peer])
    monkeypatch.setattr(server, '_config_names', lambda: ['小号', '日常'])
    monkeypatch.setattr(server, '_pending_dialog', lambda _: None)
    with patch.object(server, '_get_context', return_value=target) as lookup, \
            patch.object(server, '_emulator_state', return_value={}) as probe:
        rows = server._configs_snapshot('小号')
        lookup.assert_called_once_with('小号')
        probe.assert_called_once_with('小号', cfg)
        assert rows[0]['plan']['eat_apple'] == '金苹果'
        assert rows[0]['fuse']['max'] == 450
        assert rows[0]['plan']['fuse_frames'] == 600
        assert rows[0]['active_peers'][0]['name'] == '日常'
        assert '金苹果' in server._display('status', {'configs': rows}, 'compact')
        lookup.return_value = None
        assert server._configs_snapshot('小号')[0]['fuse']['max'] == 600
        with pytest.raises(ApiError):
            server._configs_snapshot('无此方案')


def test_filtered_logs_and_catalog(tmp_path, monkeypatch):
    from api import tools
    from common import logger
    monkeypatch.setattr(logger, 'log_dir', str(tmp_path))
    (tmp_path / 'log.log').write_text('[t][INFO] AP 1\n[t][DEBUG] AP 2\n[t][WARNING] AP 3\n[t][ERROR] other\n',
                                      encoding='utf8')
    assert tools._tool_log_tail(None, source='main', keyword='ap', n=1) == {
        'lines': ['[t][WARNING] AP 3'], 'truncated': True}
    assert len(tools._tool_log_tail(None, source='main', level='DEBUG')['lines']) == 4
    catalog = {'states': [{'name': 'isAP', 'meta': {'type': 'ocr', 'desc': '体力'}},
                          {'name': 'other', 'meta': {'type': 'template'}}]}
    monkeypatch.setattr(tools.meta, 'load_catalog', lambda: catalog)
    result = tools._tool_detect_catalog(None, keyword='体力', category='ocr')
    assert result['states'] == catalog['states'][:1]
    assert '体力' in server._display('detect_catalog', result, 'compact')
    assert len(catalog['states']) == 2


@pytest.mark.parametrize('kind,code,expected', [(None, 2, 'AP_EXHAUSTED'), ('USER_STOP', 2, 'USER_STOP'), (None, 3, None)])
def test_battle_summary_is_per_run(kind, code, expected, monkeypatch):
    from scripts.task.service import TaskRun
    run = TaskRun(threading.Thread(), 'battle', code=code, stop={'kind': kind},
                  summary={'battles_completed': 7, 'ap_exhausted': True, 'refill_confirmations': 0})
    ctx = types.SimpleNamespace(name='小号', run=run)
    monkeypatch.setattr(confirm, '_collect_shots', lambda *a: [])
    monkeypatch.setattr(confirm, '_battle_state_safe', lambda _: {'ap': [7, 146]})
    result = confirm._terminal_payload(ctx, run)
    assert result['kind'] == expected and result['code'] == code
    assert (result['status'] == 'completed') == (expected == 'AP_EXHAUSTED')
    ctx.run = None
    assert confirm._terminal_payload(ctx, run)['summary']['ap_after'] == 7


@pytest.mark.parametrize('settled,bond,expected', [(True, 15, 1), (True, 9, 1), (False, 9, 0)])
def test_count_settled_battle_even_when_bond_full(settled, bond, expected):
    from scripts.battle import core
    from unittest.mock import Mock

    battle = object.__new__(core.Battle)
    battle.servantCount = battle.battleAmount = battle.battleCount = 1
    battle.drop = battle._reported_battles = battle._reported_drops = 0
    battle.summary = {'battles_completed': 0}
    battle.checkCrash = Mock()
    frame = Mock()
    frame.isTurnBegin.return_value = frame.isSpecialDropRainbowBox.return_value = False
    frame.isBattleFinished.return_value = frame.isNext.return_value = settled
    frame.isCompleteDirectly.return_value = frame.getEventPoint.return_value = False
    frame.isBattleDefeated.return_value = not settled
    frame.getKizunaLevel.return_value = bond
    with patch.object(core, 'Detect', return_value=frame, cache=frame), patch.object(core, 'schedule'), \
            patch.object(core, 'notify_set_content'), patch.object(core, 'update_battle_result') as report, \
            patch.object(core, 'current_device'):
        assert battle.battleProc() is (True if settled and bond < 10 else None)
        assert battle.summary['battles_completed'] == expected
        assert report.call_count == expected
        battle.report_progress()
        assert report.call_count == expected
    assert battle.summary['battles_completed'] == expected


def test_battle_progress_and_natural_ap_stop(monkeypatch):
    from scripts.battle import core

    battle = object.__new__(core.Battle)
    battle._cfg = types.SimpleNamespace(useUpAP=types.SimpleNamespace(value=True))
    battle.summary = {'battles_completed': 0, 'refill_confirmations': 0, 'ap_exhausted': False}
    battle.battleAmount, battle.battleCount = 1, -6
    battle.drop = battle._reported_battles = battle._reported_drops = 0
    monkeypatch.setattr(core, 'update_battle_result', lambda delta: None)
    monkeypatch.setattr(core, 'get_plan_type', lambda: core.PlanType.NONE)
    with patch.object(core, 'current_device') as device:
        battle.report_progress()
        battle.report_progress()
        assert battle.eatApple() is False
        device.return_value.press.assert_called_once_with('Z')
    assert battle.summary == {'battles_completed': 7, 'refill_confirmations': 0, 'ap_exhausted': True}
