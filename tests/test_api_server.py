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
                    assert 'run_in_background=true' in init.instructions
                    tools = {t.name: t for t in (await session.list_tools()).tools}
                    assert {'task_run', 'task_wait', 'task_restart', 'task_force_stop_all', 'task_stop',
                            'task_pause', 'task_resume', 'status', 'device_connect', 'device_reconnect'} <= tools.keys()
                    for name in ('task_run', 'task_restart', 'task_wait'):
                        assert 'run_in_background=true' in tools[name].description
                        assert 'Invoke-MoonCancerTask.ps1' in tools[name].description
                        assert 'run_in_background' not in tools[name].inputSchema['properties']
                    assert 'run_in_background' not in tools['task_stop'].description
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
