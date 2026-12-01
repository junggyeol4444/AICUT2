param(
    [string]$Python = 'C:\Program Files\Blackmagic Design\DaVinci Resolve\ResolvePython\ResolvePython.exe',
    [string]$Options = '',
    [switch]$Install
)
$ErrorActionPreference='Stop'
$projectRoot=(Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$source=Join-Path $projectRoot 'editor_plugins\resolve_workflow'
$sdk=Join-Path $env:PROGRAMDATA 'Blackmagic Design\DaVinci Resolve\Support\Developer\Workflow Integrations\Examples\SamplePlugin\WorkflowIntegration.node'
if (!(Test-Path -LiteralPath $sdk)) {throw 'Resolve SDK WorkflowIntegration.node not found'}
if (!(Test-Path -LiteralPath $Python -PathType Leaf)) {throw 'Python executable not found'}
if ($Options -and !(Test-Path -LiteralPath $Options -PathType Leaf)) {throw 'Analysis options not found'}
$output=Join-Path $projectRoot 'release\resolve-workflow\com.aicut.resolve.workflow'
New-Item -ItemType Directory -Path $output -Force | Out-Null
Get-ChildItem -LiteralPath $source -File | Copy-Item -Destination $output -Force
Copy-Item -LiteralPath $sdk -Destination (Join-Path $output 'WorkflowIntegration.node') -Force
$config=@{root=$projectRoot;python=$Python;options=$Options} | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $output 'config.json'),$config,[Text.UTF8Encoding]::new($false))
Write-Output "Package: $output"
if($Install){
    $target=Join-Path $env:PROGRAMDATA 'Blackmagic Design\DaVinci Resolve\Support\Workflow Integration Plugins\com.aicut.resolve.workflow'
    if(Test-Path -LiteralPath $target){throw "Plugin directory already exists. Review it before replacing: $target"}
    New-Item -ItemType Directory -Path $target -Force | Out-Null
    Get-ChildItem -LiteralPath $output -File | Copy-Item -Destination $target
    Write-Output 'Installed. Restart DaVinci Resolve Studio > Workspace > Workflow Integrations > AICUT.'
}
