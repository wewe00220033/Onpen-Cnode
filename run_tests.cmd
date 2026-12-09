@echo off
setlocal
cd /d "%~dp0"
set "PYEXE=python.exe"
where python.exe >nul 2>&1 || set "PYEXE=C:\Python315\python.exe"

"%PYEXE%" -m py_compile infinall_create.py infinall_refresh.py infinall_chat.py infinall_opencode_bridge.py infinall_runtime\__init__.py infinall_runtime\config.py infinall_runtime\contracts.py infinall_runtime\classify.py infinall_runtime\telemetry.py infinall_runtime\transport.py infinall_runtime\accounts.py infinall_runtime\prompting.py infinall_runtime\toolcall.py infinall_runtime\council.py infinall_runtime\sessions.py infinall_runtime\shield.py infinall_runtime\chat_engine.py tests\test_infinall_suite.py || exit /b 1
"%PYEXE%" -m unittest -v tests.test_infinall_suite || exit /b 1
node --test tests\plugin.test.mjs || exit /b 1
echo ALL SUITE CHECKS PASSED
endlocal
