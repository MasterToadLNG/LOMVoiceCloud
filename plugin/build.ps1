param(
    [Parameter(Mandatory = $true)][string]$GamePath,
    [Parameter(Mandatory = $true)][string]$BepInExCore,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [ValidateSet('bepinex5', 'bepinex6')]
    [string]$Runtime = 'bepinex5'
)

$ErrorActionPreference = 'Stop'

$csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) { throw "csc.exe not found at $csc" }

$src = Join-Path $PSScriptRoot 'LomVoiceSpy.cs'
$managed = Join-Path $GamePath 'Mortal_Data\Managed'
$refs = @(
    (Join-Path $managed 'UnityEngine.dll'),
    (Join-Path $managed 'UnityEngine.CoreModule.dll'),
    (Join-Path $managed 'UnityEngine.UI.dll'),
    (Join-Path $managed 'UnityEngine.UIModule.dll')
)
if ($Runtime -eq 'bepinex6') {
    $refs += @(
        (Join-Path $BepInExCore 'BepInEx.Core.dll'),
        (Join-Path $BepInExCore 'BepInEx.Unity.Mono.dll'),
        (Join-Path $BepInExCore 'BepInEx.Unity.Common.dll'),
        (Join-Path $BepInExCore '0Harmony.dll'),
        (Join-Path $managed 'netstandard.dll')
    )
    $outName = 'LomVoiceSpy.BepInEx6.dll'
} else {
    $refs += @(
        (Join-Path $BepInExCore 'BepInEx.dll'),
        (Join-Path $BepInExCore '0Harmony.dll')
    )
    $outName = 'LomVoiceSpy.dll'
}
foreach ($r in $refs) { if (-not (Test-Path $r)) { throw "missing reference: $r" } }

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$out = Join-Path $OutDir $outName
if (Test-Path $out) { Remove-Item $out -Force }

$compileArgs = @($csc, '/nologo', '/target:library', '/codepage:65001', '/langversion:5', '/optimize+', "/out:$out")
if ($Runtime -eq 'bepinex6') { $compileArgs += '/define:BEPINEX6' }
foreach ($r in $refs) { $compileArgs += "/r:$r" }
$compileArgs += $src

& $compileArgs[0] $compileArgs[1..($compileArgs.Count - 1)] 2>&1 | ForEach-Object { Write-Host $_ }

if (-not (Test-Path $out)) { throw 'build failed (no output dll)' }
Write-Host ("OK -> " + $out) -ForegroundColor Green
