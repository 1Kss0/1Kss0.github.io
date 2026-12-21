Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = "C:\Users\21959\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\pythonw.exe"
If fso.FileExists(pyw) Then
    CreateObject("WScript.Shell").Run """" & pyw & """ """ & base & "\app.py""", 0, False
End If