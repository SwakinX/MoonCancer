# coding: utf-8
"""fastcap：自 Airtest（https://github.com/AirtestProject/Airtest，Apache-2.0）抽离的安卓控制核心。

组成：adb.py（纯 Python adb 客户端）+ capture（minicap/javacap/adbcap）+
touch（maxtouch/minitouch/touch_proxy）+ rotation/yosemite（方向与设备端服务）。
设备端产物在仓库 assets/static（adb/apks/stf_libs），constant.py 按包位置定位。

行为与上游等价（原样移植、仅改 import 与资源定位）；上游 airtest 已停止维护，
本目录自此为唯一维护点。
"""
