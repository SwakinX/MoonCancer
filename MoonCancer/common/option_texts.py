# coding:utf-8
"""下拉框动态选项的显示翻译。

存储与显示分离：配置里存原名（文件名/标识），显示时经 tr_option 查找译文，
.qm 里没有该条目时自动返回原文——未知选项（用户新增、技术标识）保持原样。

翻译条目来源：devTools/update_i18n.py --update 会把已知静态选项
（苹果/日常任务/御前试炼/配音风格等）与 assets 文件名派生的动态选项
（礼装/决斗关卡图名）注入 .ts 的 OptionTexts 上下文，
之后照常走 translations.json --apply --release 即可翻译。
"""
from PySide6.QtCore import QCoreApplication

OPTION_CONTEXT = 'OptionTexts'


def tr_option(text: str, context: str = OPTION_CONTEXT) -> str:
    """下拉框选项的显示翻译：查得到译文返回译文，查不到原样返回"""
    if not text:
        return text
    return QCoreApplication.translate(context, text)
