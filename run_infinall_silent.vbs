Set fso = CreateObject("Scripting.FileSystemObject")
Set WshShell = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
WshShell.CurrentDirectory = baseDir
pyw = "pythonw.exe"
If fso.FileExists("C:\Python315\pythonw.exe") Then pyw = "C:\Python315\pythonw.exe"
WshShell.Run """" & pyw & """ """ & baseDir & "\infinall_opencode_bridge.py"" --replace", 0, False
