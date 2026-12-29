param(
    [Parameter(Mandatory=$true)][string]$Folder,
    [Parameter(Mandatory=$true)][string]$OutputFile,
    [string]$Language = "en"
)
# Optional Windows OCR. No network access or changes to language settings.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime]
$converter = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
function Wait-OcrOperation($Operation, [type]$ResultType) {
    $task = $converter.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    return $task.GetAwaiter().GetResult()
}
$langs = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
$lang = $langs | Where-Object { $_.LanguageTag.Split('-')[0] -eq $Language } | Select-Object -First 1
if (-not $lang) { $lang = $langs | Select-Object -First 1 }
if (-not $lang) { throw 'No OCR language available' }
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
$files = Get-ChildItem -LiteralPath $Folder -File | Where-Object {
    $_.Name -match '^(image|frame-[0-9]+)\.jpg$'
} | Sort-Object Name
$rows = foreach ($item in $files) {
    $stream = $null
    $bitmap = $null
    try {
        $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream([IO.File]::OpenRead($item.FullName))
        $decoder = Wait-OcrOperation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Wait-OcrOperation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Wait-OcrOperation ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        [ordered]@{file=$item.Name; text=($result.Lines.Text -join "`n")}
    } finally {
        if ($bitmap) { $bitmap.Dispose() }
        if ($stream) { $stream.Dispose() }
    }
}
$data = [ordered]@{language=$lang.LanguageTag; frames=@($rows)}
[IO.File]::WriteAllText($OutputFile, ($data | ConvertTo-Json -Depth 4), [Text.UTF8Encoding]::new($false))
