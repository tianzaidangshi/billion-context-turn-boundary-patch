@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"

if not defined PY (
  echo [!] 没有找到 Python。请先安装 Python 3.8 以上版本，并在安装时勾选 Add python.exe to PATH。
  echo.
  pause
  exit /b 1
)

echo 正在给 billion-context 打「轮末豁免」补丁……
echo.
%PY% "%~dp0apply.py" %*
if errorlevel 1 (
  echo.
  echo [!] 没打成功，上面的输出请原样贴到 issue 里。
) else (
  echo [!] 打完要完全退出 DSH 再打开，才生效。
)
echo.
pause
