param(
    [Parameter(Mandatory)][string]$Pacote,
    [string]$Modelos,
    [Parameter(Mandatory)][string]$Destino,
    [string]$Blender = 'C:\Program Files\Blender Foundation\Blender 5.2\blender.exe',
    [ValidateSet('plane','contour','real','capsule','primitiva','montagem','extra','limites')]
    [string[]]$Grupos = @('plane','contour','real','capsule','primitiva','montagem','extra','limites')
)
$ErrorActionPreference = 'Stop'
$Pacote = (Resolve-Path -LiteralPath $Pacote).Path
if ('real' -in $Grupos) {
    if (-not $Modelos) { throw 'Informe a pasta dos STL e OBJ com -Modelos.' }
    $Modelos = (Resolve-Path -LiteralPath $Modelos).Path
}
Get-FileHash -LiteralPath $Pacote -Algorithm SHA256
$Destino = (New-Item -ItemType Directory -Path $Destino -Force).FullName
$Extraido = Join-Path $Destino 'pacote-extraido\chest_part_splitter'
if (Test-Path -LiteralPath $Extraido) {
    throw 'Escolha uma pasta de destino nova para preservar os resultados existentes.'
}
Expand-Archive -LiteralPath $Pacote -DestinationPath $Extraido

$argumentos = @('--background','--factory-startup','--threads','1','--disable-autoexec','--python-exit-code','1')
$dados = Join-Path $Destino 'novos'
$falhas = $false
foreach ($grupo in $Grupos) {
    $opcoes = @()
    if ($grupo -in @('primitiva','montagem')) {
        $programa = Join-Path $PSScriptRoot 'diagnosticos.py'
        $pasta = $dados
    } else {
        $programa = Join-Path $PSScriptRoot 'bateria.py'
        $pasta = $dados
    }
    $opcoes += @('--python',$programa,'--',$Extraido,$pasta,$grupo)
    if ($grupo -eq 'real') {
        $opcoes += $Modelos
    }
    if ($grupo -eq 'contour') {
        $opcoes += '--validar-limites'
    }
    $log = Join-Path $Destino "$grupo.log"
    $ErrorActionPreference = "Continue"
    & $Blender @argumentos @opcoes *> $log
    $ErrorActionPreference = "Stop"
    $code = $LASTEXITCODE
    $resultado = Join-Path $pasta "$grupo.jsonl"
    if ($code -ne 0 -or !(Test-Path -LiteralPath $resultado) -or (Select-String -LiteralPath $resultado -SimpleMatch '"outcome": "failed"' -Quiet)) {
        $falhas = $true
    }
    Write-Host "$grupo finalizado. Registro em $log"
}
if ($falhas) { exit 1 }
