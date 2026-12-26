# Adds RZGit to the current user's Start menu, with its icon. Run it again to reinstall (for
# example after moving the checkout or changing the icons); -Uninstall removes what it added.
#
#   powershell -ExecutionPolicy Bypass -File packaging\windows\install-shortcut.ps1 [-Uninstall]
#
#   <Start menu>\Programs\RZGit.lnk   starts this checkout's .venv\Scripts\rzgitw.exe
#   %LOCALAPPDATA%\RZGit\rzgit.ico    the app's icon PNGs, as one Windows icon
#
# The shortcut carries the app's AppUserModelID (src/rzgit/app.py sets the same one), so a
# pinned shortcut and the running windows are one button on the taskbar.
param(
    [switch]$Uninstall,
    [string]$Target,     # what the shortcut starts (default: this checkout's rzgitw.exe)
    [string]$StartMenu = [Environment]::GetFolderPath('Programs'),
    [string]$IconFolder = (Join-Path $env:LOCALAPPDATA 'RZGit')
)
$ErrorActionPreference = 'Stop'

$root = Split-Path (Split-Path $PSScriptRoot)
$shortcut = Join-Path $StartMenu 'RZGit.lnk'
$icon = Join-Path $IconFolder 'rzgit.ico'

foreach ($file in $shortcut, $icon) {
    if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file -Confirm:$false }
}

if ($Uninstall) {
    Write-Output 'Removed RZGit from the Start menu.'
    exit 0
}

if (-not $Target) { $Target = Join-Path $root '.venv\Scripts\rzgitw.exe' }

if (-not (Test-Path -LiteralPath $Target)) {
    Write-Output "install-shortcut: there is no $Target. Set the checkout up first (README, Setup)."
    exit 1
}

# An .ico is a header, a 16-byte entry for each image, then the PNG files as they are.
$images = foreach ($size in 16, 20, 24, 32, 48, 64, 128, 256) {
    $png = Join-Path $root "src\rzgit\ui\assets\icon\rzgit-$size.png"
    [pscustomobject]@{ Size = $size; Data = [IO.File]::ReadAllBytes($png) }
}
$out = New-Object IO.MemoryStream
$writer = New-Object IO.BinaryWriter $out
foreach ($n in 0, 1, $images.Count) { $writer.Write([uint16]$n) }
$offset = 6 + 16 * $images.Count
foreach ($image in $images) {
    foreach ($n in ($image.Size % 256), ($image.Size % 256), 0, 0) { $writer.Write([byte]$n) }  # 0 is 256
    foreach ($n in 1, 32) { $writer.Write([uint16]$n) }
    foreach ($n in $image.Data.Length, $offset) { $writer.Write([uint32]$n) }
    $offset += $image.Data.Length
}
foreach ($image in $images) { $writer.Write([byte[]]$image.Data) }
[void](New-Item -ItemType Directory -Force -Path $IconFolder)
[IO.File]::WriteAllBytes($icon, $out.ToArray())

# WScript.Shell can't set the AppUserModelID, so the shortcut is made with the shell's own API.
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

public static class RZGitShortcut {
    [ComImport, Guid("00021401-0000-0000-C000-000000000046")] class ShellLink { }

    [ComImport, Guid("000214F9-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellLinkW {
        void GetPath(IntPtr a, int b, IntPtr c, uint d);
        void GetIDList(out IntPtr a);
        void SetIDList(IntPtr a);
        void GetDescription(IntPtr a, int b);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetWorkingDirectory(IntPtr a, int b);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string folder);
        void GetArguments(IntPtr a, int b);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string args);
        void GetHotkey(out short a);
        void SetHotkey(short a);
        void GetShowCmd(out int a);
        void SetShowCmd(int a);
        void GetIconLocation(IntPtr a, int b, out int c);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string file, int index);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string a, uint b);
        void Resolve(IntPtr a, uint b);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string file);
    }

    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    struct PropertyKey { public Guid Format; public uint Id; }

    [StructLayout(LayoutKind.Sequential)]
    struct PropVariant { public ushort Type; ushort a, b, c; public IntPtr Value; IntPtr d; }

    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore {
        void GetCount(out uint a);
        void GetAt(uint a, out PropertyKey b);
        void GetValue(ref PropertyKey key, out PropVariant value);
        void SetValue(ref PropertyKey key, ref PropVariant value);
        void Commit();
    }

    public static void Save(string file, string target, string icon, string folder, string text, string id) {
        var link = (IShellLinkW)new ShellLink();
        link.SetPath(target);
        link.SetIconLocation(icon, 0);
        link.SetWorkingDirectory(folder);
        link.SetDescription(text);
        var key = new PropertyKey { Format = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), Id = 5 };
        var value = new PropVariant { Type = 31, Value = Marshal.StringToCoTaskMemUni(id) };  // VT_LPWSTR
        var store = (IPropertyStore)link;
        store.SetValue(ref key, ref value);
        store.Commit();
        Marshal.FreeCoTaskMem(value.Value);
        ((IPersistFile)link).Save(file, true);
    }
}
'@
[RZGitShortcut]::Save($shortcut, $Target, $icon, $env:USERPROFILE, 'A git client', 'RZGit.RZGit')
Write-Output "Added RZGit to the Start menu. It starts $Target."
