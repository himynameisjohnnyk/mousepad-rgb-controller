@echo off
rem Builds dist\MousePadRGB.exe on a Windows PC that has Python 3.12 installed.
python -m pip install -r requirements.txt || exit /b 1
python -m PyInstaller --noconfirm --clean MousePadRGB.spec || exit /b 1
echo.
echo Built dist\MousePadRGB.exe
