Option Explicit
Dim fso, shell, base, target
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
base = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = base
target = base & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(target) Then
  target = "pythonw.exe"
End If
shell.Run """" & target & """ main.py", 0, False
