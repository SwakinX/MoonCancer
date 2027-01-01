$OutputEncoding = [System.Text.Encoding]::UTF8
# 定义常量
$buildDir = "build"
$MoonCancerDistPath = "$buildDir\MoonCancer.dist"
$MoonCancerPyPath = "MoonCancer\main.py"
$assetsPath = "assets"
$iconPath = "MoonCancer\resource\imagesUI\BB.ico"
$toastPath = ".venv\Lib\site-packages\pyqttoast"
$openvinoLibsPath = ".venv\Lib\site-packages\openvino\libs"
$rapidocrYamlPath = ".venv\Lib\site-packages\rapidocr\*.yaml"

# --- Nuitka 包含/排除配置（--include-module / --nofollow-import-to），修改此处即可 ---
# 强制包含：rapidocr 为 PEP 562 懒加载包，需显式包含 rapidocr.main 等入口，否则运行时 import_module 报 ModuleNotFoundError
$includeModules = @(
        'uvicorn.protocols.http.h11_impl', 'uvicorn.lifespan.on', 'uvicorn.loops.asyncio',
        'asyncio', 'PIL', 'PySide6', 'cv2', 'edge_tts', 'numpy', 'qfluentwidgets',
        'requests', 'shapely', 'sounddevice', 'soundfile', 'tqdm', 'yaml', 'regex', 'idna',
        'rapidocr', 'rapidocr.main', 'rapidocr.inference_engine.onnxruntime', 'rapidocr.inference_engine.openvino'
) -join ','
# MCP 使用自身的 Bearer 校验，requests 使用 Python 自带的 TLS，不需要 JWT、PyOpenSSL 或 HTTPX 命令行。
$nofollowMcp = 'jwt,cryptography,urllib3.contrib.pyopenssl,httpx._main'
# 第三方界面、协议和封装层保留字节码，应用本身仍编译为 C，原生计算扩展照常打包。
$bytecodeOptions = @(
        'mcp', 'pydantic', 'pydantic_settings', 'jsonschema', 'referencing', 'anyio',
        'httpx', 'httpcore', 'h11', 'starlette', 'sse_starlette', 'uvicorn', 'click', 'python_multipart',
        'qfluentwidgets', 'qframelesswindow', 'pyqttoast', 'PIL', 'numpy',
        'requests', 'urllib3', 'aiohttp', 'edge_tts', 'yaml', 'omegaconf', 'antlr4'
) | ForEach-Object { "--noinclude-custom-mode=${_}:bytecode" }
# 仅使用 Qt Widgets 和 SVG，截图、OCR 和界面资源不使用 AVIF。
$nofollowGraphics = @(
        'PySide6.QtDataVisualization', 'PySide6.QtNetwork', 'PySide6.QtOpenGL',
        'PySide6.QtOpenGLWidgets', 'PIL.AvifImagePlugin', 'PIL._avif'
) -join ','
$nativeOptions = @(
        # Windows CPU wheel 的 Python 绑定内置推理核心，保留 pybind11 和 providers_shared。
        '--noinclude-dlls=onnxruntime/capi/onnxruntime.dll',
        '--noinclude-dlls=cv2/opencv_videoio_ffmpeg*.dll',
        '--noinclude-qt-plugins=tls',
        '--noinclude-dlls=PySide6/qt-plugins/imageformats/qpdf.dll'
)
# 排除-rapidocr：未安装且不会用到的推理后端
$nofollowRapidocr = @(
        'rapidocr.inference_engine.paddle', 'rapidocr.inference_engine.pytorch',
        'rapidocr.inference_engine.tensorrt', 'rapidocr.inference_engine.mnn', 'rapidocr._version'
) -join ','
# 排除-通用：测试/文档/示例、pywin32 事件日志
$nofollowMisc = @(
        'tests', 'docs', 'examples', 'demos', '__pycache__', '*.tests', '*.docs', '*.examples',
        'win32evtlogutil', 'pydantic.mypy', 'mypy'
) -join ','
# 排除-aiohttp：只保留客户端能力，去掉 web 服务端子模块
$nofollowAiohttp = @(
        'aiohttp.web', 'aiohttp.web_app', 'aiohttp.web_exceptions', 'aiohttp.web_fileresponse',
        'aiohttp.web_log', 'aiohttp.web_middlewares', 'aiohttp.web_protocol', 'aiohttp.web_request',
        'aiohttp.web_response', 'aiohttp.web_routedef', 'aiohttp.web_runner', 'aiohttp.web_server',
        'aiohttp.web_urldispatcher', 'aiohttp.web_ws', 'aiohttp.worker'
) -join ','
# 排除-OpenVINO：应用只使用推理 Core，不包含模型转换工具链（避免跟随 TensorFlow 等可选后端）
$nofollowOpenvino = 'openvino.tools.ovc'

try {
        # 读取版本号
        # 版本唯一权威源：MoonCancer/common/const.py 的 __semver__（version.ini 由构建生成，不入库）
        $constContent = Get-Content -Path "MoonCancer\common\const.py" -Raw
        if ($constContent -match '(?m)^\s*__semver__ = "([\d\.]+)"\s*$') {
                $versionNumber = $Matches[1]
        }
        else {
                throw "未找到有效的版本号。"
        }
        
        # 生成 Qt 资源：先编译翻译，再由 qrc 生成 resource.py（resource.py 不入库）
        Write-Output "编译翻译资源..."
        uv run --no-dev python devTools\update_i18n.py --release
        if ($LASTEXITCODE -ne 0) {
                throw "翻译编译失败。"
        }
        Write-Output "生成 Qt 资源..."
        uv run --no-dev python devTools\generate_resource.py
        if ($LASTEXITCODE -ne 0) {
                throw "Qt 资源生成失败。"
        }

        # 使用 Nuitka 编译 Python 脚本（包含/排除列表见文件开头的变量定义）
        Write-Output "开始编译"
        $nuitkaOptions = @(
                '--msvc=latest', '--standalone', '--include-windows-runtime-dlls=yes',
                '--windows-console-mode=attach', '--remove-output', "--windows-icon-from-ico=$iconPath",
                "--output-dir=$buildDir", '--output-folder-name=MoonCancer', '--output-filename=MoonCancer.exe',
                "--include-data-files=$rapidocrYamlPath=rapidocr/", '--assume-yes-for-downloads',
                '--windows-uac-admin', '--enable-plugin=pyside6', "--include-module=$includeModules",
                "--nofollow-import-to=$nofollowMcp", "--nofollow-import-to=$nofollowGraphics",
                "--nofollow-import-to=$nofollowRapidocr", "--nofollow-import-to=$nofollowMisc",
                "--nofollow-import-to=$nofollowAiohttp", "--nofollow-import-to=$nofollowOpenvino",
                '--company-name=SwakinX', '--product-name=MoonCancer', '--file-description=MoonCancer BB亲小助手',
                "--file-version=$versionNumber", "--product-version=$versionNumber", '--copyright=Swakin',
                '--trademarks=SwakinX', "--main=$MoonCancerPyPath"
        )
        uv run --no-dev --group build -m nuitka @nuitkaOptions @bytecodeOptions @nativeOptions
        if ($LASTEXITCODE -ne 0) {
                Copy-Item -Path nuitka-crash-report.xml -Destination $buildDir -Force 
                throw "Nuitka 编译失败。"
        }
        # 如果成功编译，继续执行后续操作
        Write-Output "编译成功，开始清理文件..."
        # Nuitka 4.5 仍会复制已排除的 qpdf.dll 的间接依赖，QtNetwork 绑定也已排除。
        foreach ($name in 'qt6pdf.dll', 'qt6network.dll') {
                $path = Join-Path $MoonCancerDistPath $name
                if (Test-Path -LiteralPath $path) {
                        Remove-Item -LiteralPath $path -Force -ErrorAction Stop
                }
        }
        # 创建 openvino 目录清理
        Write-Output "开始清理 openvino 目录..."
        $openvinoLibsDistPath = Join-Path -Path $MoonCancerDistPath -ChildPath "openvino\libs"
        $openvinoFrontendDistPath = Join-Path -Path $MoonCancerDistPath -ChildPath "openvino\frontend"
        $openvinoFiles = @(
                'openvino.dll',
                'openvino_intel_cpu_plugin.dll',
                'openvino_onnx_frontend.dll',
                'tbb12.dll',
                'tbbbind_2_5.dll',
                'tbbmalloc.dll'
        )
        # 清理并重新创建 libs 目录，只保留指定文件
        if (Test-Path $openvinoLibsDistPath) {
                Remove-Item -Path $openvinoLibsDistPath -Recurse -Force
        }
        New-Item -ItemType Directory -Path $openvinoLibsDistPath -Force | Out-Null
        foreach ($file in $openvinoFiles) {
                $sourceFilePath = Join-Path -Path $openvinoLibsPath -ChildPath $file
                $destinationFilePath = Join-Path -Path $openvinoLibsDistPath -ChildPath $file
                Copy-Item -Path $sourceFilePath -Destination $destinationFilePath -Force 
        }
        # 删除不需要的 OpenVINO frontend 目录
        if (Test-Path $openvinoFrontendDistPath) {
                Remove-Item -Path $openvinoFrontendDistPath -Recurse -Force
        }

        # Write-Output "开始复制文件..."
        
        # FastMCP 导入时读取包版本，字节码模式下 Nuitka 不会内联此值。
        $mcpMetadata = Get-Item '.venv\Lib\site-packages\mcp-*.dist-info\METADATA' -ErrorAction Stop
        $mcpInfo = New-Item -ItemType Directory -Path "$MoonCancerDistPath\$($mcpMetadata.Directory.Name)" -Force
        Copy-Item -LiteralPath $mcpMetadata.FullName -Destination $mcpInfo -ErrorAction Stop

        # 复制 pyqttoast 目录
        Write-Output "开始复制 pyqttoast 目录..."
        New-Item -ItemType Directory -Path "$MoonCancerDistPath\pyqttoast" -Force 
        Copy-Item -Path "$toastPath\css" -Destination "$MoonCancerDistPath\pyqttoast\css" -Recurse -Force 
        Copy-Item -Path "$toastPath\icons" -Destination "$MoonCancerDistPath\pyqttoast\icons" -Recurse -Force 

        # 构建流程生成 version.ini（updater 运行时读取；派生自 const.__semver__，不入库）
        Set-Content -Path (Join-Path $buildDir "version.ini") -Value "version=$versionNumber" -Encoding ascii

        # 复制 assets 文件夹（便携版随包分发，首次启动无需逐个下载资源）
        Write-Output "开始复制 assets 文件夹..."
        Copy-Item -Path $assetsPath -Destination $buildDir -Recurse -Force

        # 重命名目录
        Write-Output "开始重命名目录..."
        $exeSize = (Get-Item "$MoonCancerDistPath\MoonCancer.exe" -ErrorAction Stop).Length
        $appSize = (Get-ChildItem $MoonCancerDistPath -File -Recurse | Measure-Object Length -Sum).Sum
        Write-Output ("MoonCancer.exe {0:N2} MiB，app 合计 {1:N2} MiB" -f ($exeSize / 1MB), ($appSize / 1MB))
        Rename-Item -Path $MoonCancerDistPath -NewName "app" 

        # 可选：生成本地安装版（ISCC 定位由 build_installer.ps1 统一负责；CI 在下载启动器/更新器后单独生成）
        $launcherExe = Join-Path $buildDir "MoonCancer.exe"
        $updaterExe = Join-Path $buildDir "Updater.exe"
        if ((Test-Path $launcherExe) -and (Test-Path $updaterExe)) {
                Write-Output "开始生成安装版..."
                try {
                        & (Join-Path $PSScriptRoot "installer\build_installer.ps1") -Version $versionNumber -BuildDir (Join-Path $PSScriptRoot $buildDir) | Out-Host
                }
                catch {
                        Write-Warning "安装版生成失败: $_"
                }
        }
        else {
                Write-Output "跳过安装版：缺少 MoonCancer.exe / Updater.exe。"
        }

        Write-Output "构建完成。"
}
catch {
        Write-Output "编译或构建过程中发生错误: $_"
        exit 1
}
