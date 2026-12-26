# Makes .env from .env.example, or fills in what is missing in the one you have. The same as setup.py, for
# Windows. What is already there is never changed: a new MASTER_KEY could not open what the old one locked.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$target = Join-Path $root '.env'
$example = Join-Path $root '.env.example'

# Notepad can save a file as .env.txt, where nothing looks for it.
if (-not (Test-Path -LiteralPath $target) -and (Test-Path -LiteralPath "$target.txt")) {
    Move-Item -LiteralPath "$target.txt" -Destination $target
}
$source = $example
if (Test-Path -LiteralPath $target) { $source = $target }
$text = [IO.File]::ReadAllText($source).Replace("`r`n", "`n")

function New-Secret {
    $bytes = New-Object byte[] 32
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    $random.GetBytes($bytes)
    [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_')
}

$wanted = @{ 'MASTER_KEY' = '[\w-]{43}='; 'INTERNAL_TOKEN' = '[\w-]{16,}=*' }
foreach ($name in $wanted.Keys) {
    if ($text -match "(?m)^$name=[ \t]*$($wanted[$name])[ \t]*$") { continue }
    $line = "$name=" + (New-Secret)
    if ($text -match "(?m)^$name=") { $text = $text -replace "(?m)^$name=.*$", $line }
    else { $text = $text + "`n" + $line + "`n" }
}
foreach ($new in [regex]::Matches([IO.File]::ReadAllText($example).Replace("`r`n", "`n"), '(?m)^([A-Z_]+)=.*$')) {
    # settings that are newer than this .env
    if ($text -notmatch "(?m)^$($new.Groups[1].Value)=") { $text = $text.TrimEnd() + "`n" + $new.Value + "`n" }
}
[IO.File]::WriteAllText($target, $text)
Write-Host '.env is ready. Open it in Notepad, put one AI key in it, then run: .\desk.bat up'
