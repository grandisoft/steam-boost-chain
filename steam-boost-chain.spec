# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（onedir）。

onedir 而不是 onefile：onefile 每次启动都要把几十 MB 的 Qt 运行库解包到临时
目录，冷启动要好几秒——这与"界面响应要快"的初衷相悖。onedir 直接运行，启动
几乎与原生程序一致，代价是目录里多了 _internal。
"""

from PyInstaller.utils.hooks import collect_submodules

a = Analysis(
    ['app/main.py'],
    pathex=['app'],
    binaries=[],
    datas=[('assets', 'assets')],
    hiddenimports=collect_submodules('sbs'),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'PySide6.QtWebEngineCore',
        'PySide6.QtWebEngineWidgets',
        'PySide6.QtWebEngineQuick',
        'PySide6.QtWebChannel',
        'PySide6.QtQml',
        'PySide6.QtQuick',
        'PySide6.QtQuickWidgets',
        'PySide6.QtQuick3D',
        'PySide6.Qt3DCore',
        'PySide6.Qt3DRender',
        'PySide6.Qt3DInput',
        'PySide6.Qt3DLogic',
        'PySide6.Qt3DAnimation',
        'PySide6.Qt3DExtras',
        'PySide6.QtCharts',
        'PySide6.QtDataVisualization',
        'PySide6.QtMultimedia',
        'PySide6.QtMultimediaWidgets',
        'PySide6.QtPdf',
        'PySide6.QtPdfWidgets',
        'PySide6.QtNetworkAuth',
        'PySide6.QtSql',
        'PySide6.QtTest',
        'PySide6.QtDesigner',
        'PySide6.QtHelp',
        'PySide6.QtBluetooth',
        'PySide6.QtNfc',
        'PySide6.QtPositioning',
        'PySide6.QtSerialPort',
        'PySide6.QtWebSockets',
        'PySide6.QtRemoteObjects',
        'PySide6.QtScxml',
        'PySide6.QtSensors',
        'PySide6.QtStateMachine',
        'PySide6.QtTextToSpeech',
        'PySide6.QtUiTools',
        'PySide6.QtXml',
        'tkinter',
        'unittest',
        'pydoc_data',
        'numpy',
        'PIL',
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

# 只保留 Widgets 真正用到的 Qt 组件：Quick/Qml/Pdf/虚拟键盘与软件 OpenGL 回退
# 都是纯 QWidget 程序用不到的，去掉它们能省下近 30 MB。
_DROP_BINARIES = (
    'Qt6Pdf',
    'Qt6Qml',
    'Qt6Quick',
    'Qt6VirtualKeyboard',
    'opengl32sw',
    'd3dcompiler',
)
a.binaries = [b for b in a.binaries if not any(k in b[0] for k in _DROP_BINARIES)]
a.datas = [d for d in a.datas if 'PySide6/translations' not in d[0].replace('\\', '/')]

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='steam-boost-chain',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    # 链式热点已下线，不再需要 WinDivert 的管理员令牌：恢复默认清单权限，
    # 启动时不再弹 UAC。日后若恢复热点插件，这里要重新加回 uac_admin=True。
    uac_admin=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/icon.ico'],
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='steam-boost-chain',
)
