$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$vs = 'C:\Program Files\Microsoft Visual Studio\2022\Community'
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
if (!(Test-Path -LiteralPath $vcvars)) {
    throw 'Missing Visual Studio 2022 C++ x64 toolchain'
}
$source = Join-Path $PSScriptRoot 'strategy_rows.cpp'
$object = Join-Path $PSScriptRoot 'strategy_rows.obj'
$implib = Join-Path $PSScriptRoot 'strategy_rows.lib'
$target = Join-Path $root 'swing\strategy_rows.dll'
$command = "`"$vcvars`" >nul && cl.exe /nologo /LD /O2 /MT /std:c++20 /EHsc /fp:precise /W4 `"$source`" /Fo:`"$object`" /Fe:`"$target`" /link /IMPLIB:`"$implib`""
& cmd.exe /d /s /c $command
if ($LASTEXITCODE -ne 0) { throw "C++ build failed with exit code $LASTEXITCODE" }
Get-Item -LiteralPath $target | Select-Object FullName,Length
