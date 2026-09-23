@echo off
setlocal
set "WPSCLI=D:\Program Files\WPS Office\12.1.0.28505\office6\wpscli.exe"
set "IN=%TEMP%\wps_tool_test.pdf"
set "OUT=%TEMP%\wps_tool_test.docx"
if exist "%OUT%" del /f /q "%OUT%"
"%WPSCLI%" pdf2word "%IN%" -o "%OUT%" --engine basic
echo EXIT=%ERRORLEVEL%
if exist "%OUT%" (
  echo OUT_OK
  dir "%OUT%"
) else (
  echo OUT_MISSING
)
endlocal
