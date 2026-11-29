# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_all, collect_data_files

block_cipher = None

# Pillow 含 C 扩展与资源文件，需整体收集，避免打包后 WebP 压缩失败
pil_datas, pil_binaries, pil_hiddenimports = collect_all('PIL')

# ReportLab 含字体/编码资源与 C 扩展，整体收集以保证打包后中文 PDF 可生成
reportlab_datas, reportlab_binaries, reportlab_hiddenimports = collect_all('reportlab')

# certifi 的 cacert.pem 必须随包分发，否则 requests 的证书校验路径失效
certifi_datas = collect_data_files('certifi')


a = Analysis(
    ['../main.py'],
    pathex=['..'],
    binaries=pil_binaries + reportlab_binaries,
    datas=pil_datas + reportlab_datas + certifi_datas,
    hiddenimports=[
        'uvicorn.logging',
        'uvicorn.loops',
        'uvicorn.loops.auto',
        'uvicorn.protocols',
        'uvicorn.protocols.http',
        'uvicorn.protocols.http.auto',
        'uvicorn.protocols.websockets',
        'uvicorn.protocols.websockets.auto',
        'uvicorn.lifespan',
        'uvicorn.lifespan.on',
        'fastapi',
        'starlette',
        'pydantic',
        'loguru',
        'requests',
        'tomli',
        'backend',
        'backend.main',
        'backend.zsxq_interactive_crawler',
        'backend.zsxq_database',
        'backend.zsxq_file_database',
        'backend.db_path_manager',
        'backend.accounts_sql_manager',
        'backend.account_info_db',
        'backend.image_cache_manager',
        'backend.image_blob_store',
        'PIL',
        'PIL.Image',
        'PIL.ImageOps',
        'backend.zsxq_columns_database',
        'backend.logger_config',
        'backend.zsxq_retry',
        'backend.zsxq_request_profiles',
        'backend.zsxq_markdown_exporter',
        'backend.zsxq_pdf_exporter',
        'backend.license_manager',
        'backend.zsxq_file_downloader',
        'backend.packaged_path',
        'backend.task_params_store',
        'backend.download_paths',
        'backend.zsxq_docx_exporter',
        'backend.crawl_pacing',
        'backend.schedule_manager',
        'backend.db_unique_index',
        'backend.import_merge',
    ] + pil_hiddenimports + reportlab_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='zsxq-backend',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
