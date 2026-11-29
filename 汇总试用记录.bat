@echo off
setlocal
chcp 65001 >nul
set "O1_PYTHON=%~dp0运行时\Python\python.exe"
set "O1_MERGER=%~dp0附M选品助手\merge_logs.py"
powershell.exe -NoProfile -STA -Command ^
  "Add-Type -AssemblyName System.Windows.Forms;" ^
  "$pick = New-Object System.Windows.Forms.OpenFileDialog;" ^
  "$pick.Title = '选择一个或多个试用记录'; $pick.Filter = 'JSON (*.json)|*.json'; $pick.Multiselect = $true;" ^
  "if ($pick.ShowDialog() -ne 'OK') { exit 0 }; $selected = $pick.FileNames;" ^
  "$save = New-Object System.Windows.Forms.SaveFileDialog;" ^
  "$save.Title = '保存汇总记录或离线评阅页'; $save.Filter = '汇总记录 (*.json)|*.json|离线评阅页 (*.html)|*.html'; $save.FileName = '检索证据链'; $save.InitialDirectory = [IO.Path]::GetDirectoryName($selected[0]);" ^
  "if ($save.ShowDialog() -ne 'OK') { exit 0 };" ^
  "$formatArgs = @(); $ext = [IO.Path]::GetExtension($save.FileName); if ($ext -in '.html','.htm') { $formatArgs = @('--review-page') } elseif ($ext -ne '.json') { throw '请选择 .json 或 .html 文件' };" ^
  "& $env:O1_PYTHON -B -X utf8 $env:O1_MERGER @selected --out $save.FileName @formatArgs; if ($LASTEXITCODE -ne 0) { exit 1 };" ^
  "[void][System.Windows.Forms.MessageBox]::Show($save.FileName, '已保存');"
if errorlevel 1 pause
