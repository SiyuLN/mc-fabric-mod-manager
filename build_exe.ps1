# exe 빌드: dist\MCFabricModManager.exe 하나로 만듭니다.
# 사용법 (이 폴더에서):  powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

.\Scripts\python.exe -m pip install -q -r requirements.txt pyinstaller

.\Scripts\python.exe -m PyInstaller `
    --noconfirm --clean `
    --onefile `
    --windowed `
    --name MCFabricModManager `
    --icon assets\app.ico `
    --add-data "assets;assets" `
    --add-data "Lib\site-packages\PySide6\translations\qtbase_ko.qm;assets\translations" `
    --exclude-module PySide6.QtWebEngineCore `
    --exclude-module PySide6.QtWebEngineWidgets `
    --exclude-module PySide6.QtQml `
    --exclude-module PySide6.QtQuick `
    --exclude-module PySide6.QtPdf `
    --exclude-module PySide6.QtMultimedia `
    --exclude-module PySide6.Qt3DCore `
    --exclude-module tkinter `
    main.py

Write-Host "Done: $PSScriptRoot\dist\MCFabricModManager.exe"
