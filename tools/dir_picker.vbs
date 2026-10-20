' Start the local directory picker without a console window.
' Keep this file ASCII-only: Windows Script Host reads .vbs as ANSI.
Option Explicit

Dim fso, shell, here, parent
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

here = fso.GetParentFolderName(WScript.ScriptFullName)
parent = fso.GetParentFolderName(here)
shell.CurrentDirectory = parent
shell.Run "pythonw """ & fso.BuildPath(here, "dir_picker.py") & """", 0, False
