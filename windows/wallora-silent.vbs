' Hidden launch for the Windows Run key (no console flash at login).
' Arguments are forwarded to wallora-cli.cmd.
Option Explicit

Dim shell, fso, folder, cmd, i, args
Set shell = CreateObject("Wscript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
folder = fso.GetParentFolderName(WScript.ScriptFullName)

args = ""
For i = 0 To WScript.Arguments.Count - 1
  If i > 0 Then args = args & " "
  args = args & """" & WScript.Arguments(i) & """"
Next

cmd = """" & folder & "\wallora-cli.cmd"" " & args
shell.Run cmd, 0, False
