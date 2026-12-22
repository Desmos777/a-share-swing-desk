param(
    [switch]$Clean
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$vs = 'C:\Program Files\Microsoft Visual Studio\2022\Community'
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
$source = Join-Path $PSScriptRoot 'quant_core.cpp'
$object = Join-Path $PSScriptRoot 'quant_core.obj'
$implib = Join-Path $PSScriptRoot 'quant_core.lib'
$exp = Join-Path $PSScriptRoot 'quant_core.exp'
$target = Join-Path $root 'swing\quant_core.dll'

if (-not (Test-Path -LiteralPath $vcvars)) {
    throw "Visual Studio C++ toolchain not found: $vcvars"
}

if ($Clean) {
    foreach ($path in @($object, $implib, $exp, $target)) {
        if (Test-Path -LiteralPath $path) {
            Remove-Item -LiteralPath $path -Force
        }
    }
}

$command = "`"$vcvars`" >nul && cl.exe /nologo /LD /O2 /Ob3 /MT /std:c++20 /EHsc /arch:AVX2 /fp:precise /W4 /D_CRT_SECURE_NO_WARNINGS `"$source`" /Fo:`"$object`" /Fe:`"$target`" /link /IMPLIB:`"$implib`""
& cmd.exe /d /s /c $command
if ($LASTEXITCODE -ne 0) {
    throw "C++ build failed with exit code $LASTEXITCODE"
}
if (-not (Test-Path -LiteralPath $target)) {
    throw "Build did not produce $target"
}
$info = Get-Item -LiteralPath $target
Write-Output ("Built {0} ({1} bytes)" -f $info.FullName, $info.Length)
