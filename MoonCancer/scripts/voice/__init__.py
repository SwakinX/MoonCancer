# coding: utf-8
"""剧情朗读层：TTS(tts)、语音引擎(engine)、角色表(roles)、
Atlas Academy 文本源(atlas)、脚本解析(script_parser)与文本对齐(aligner)。"""


def voice_worker(target, name):
    """让检索和预合成线程沿用发起朗读的任务配置。"""
    import threading
    from common.hooks import get_current_ctx

    ctx = get_current_ctx()
    if ctx is not None:
        return ctx.spawn(target, name=name)
    return threading.Thread(target=target, name=name, daemon=True)
