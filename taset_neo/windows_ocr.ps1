# Local OCR of one image file with the Windows.Media.Ocr WinRT engine.
# Runs under Windows PowerShell 5.1 (powershell.exe). No network, no cloud.
# Prints one JSON document on stdout: {"kind":"image","spans":[{"text","bounds"}]}
# bounds = [x, y, width, height], normalized 0..1, origin bottom-left (matches macOS helper).
param([string]$Path, [switch]$FromInput)

$ErrorActionPreference = 'Stop'
$MaxFileBytes = 32MB
$MaxLines = 2000
$MaxChars = 200000

function Fail([string]$message) {
    [Console]::Error.WriteLine($message)
    exit 2
}

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType = WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
    $null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
    $null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
    $null = [Windows.Storage.Streams.DataWriter, Windows.Storage.Streams, ContentType = WindowsRuntime]

    $asTaskGeneric = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    $asTaskAction = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
    } | Select-Object -First 1

    function Await($operation, [Type]$resultType) {
        $task = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($operation))
        if (-not $task.Wait(60000)) { throw 'Windows OCR step timed out' }
        $task.Result
    }
    function AwaitAction($action) {
        $task = $asTaskAction.Invoke($null, @($action))
        if (-not $task.Wait(60000)) { throw 'Windows OCR step timed out' }
    }

    if ($FromInput) {
        $memory = New-Object System.IO.MemoryStream
        $reader = [Console]::OpenStandardInput()
        $buffer = New-Object byte[] 65536
        while (($count = $reader.Read($buffer, 0, $buffer.Length)) -gt 0) {
            if ($memory.Length + $count -gt $MaxFileBytes) { Fail 'image is larger than 32 MiB' }
            $memory.Write($buffer, 0, $count)
        }
        $bytes = $memory.ToArray()
        $memory.Dispose()
    } else {
        $info = New-Object System.IO.FileInfo -ArgumentList $Path
        if (-not $info.Exists) { Fail 'image file not found' }
        if ($info.Length -gt $MaxFileBytes) { Fail 'image is larger than 32 MiB' }
        $bytes = [System.IO.File]::ReadAllBytes($info.FullName)
    }

    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if ($null -eq $engine) {
        Fail 'Windows OCR is unavailable: no OCR language pack is installed for your user profile languages (Settings > Time & language > Language & region)'
    }

    $stream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
    $writer = New-Object Windows.Storage.Streams.DataWriter -ArgumentList $stream
    $writer.WriteBytes($bytes)
    $null = Await ($writer.StoreAsync()) ([uint32])
    $stream.Seek(0)

    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $width = [double]$decoder.PixelWidth
    $height = [double]$decoder.PixelHeight
    $limit = [double][Windows.Media.Ocr.OcrEngine]::MaxImageDimension
    $scale = [Math]::Min(1.0, $limit / [Math]::Max($width, $height))
    if ($scale -lt 1.0) {
        $transform = New-Object Windows.Graphics.Imaging.BitmapTransform
        $transform.ScaledWidth = [uint32][Math]::Max(1, [Math]::Floor($width * $scale))
        $transform.ScaledHeight = [uint32][Math]::Max(1, [Math]::Floor($height * $scale))
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync(
            [Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8,
            [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied,
            $transform,
            [Windows.Graphics.Imaging.ExifOrientationMode]::RespectExifOrientation,
            [Windows.Graphics.Imaging.ColorManagementMode]::DoNotColorManage)) ([Windows.Graphics.Imaging.SoftwareBitmap])
    } else {
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    }

    $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $w = [double]$bitmap.PixelWidth
    $h = [double]$bitmap.PixelHeight

    $spans = New-Object System.Collections.ArrayList
    $chars = 0
    foreach ($line in $result.Lines) {
        $text = ([string]$line.Text).Trim()
        if ($text.Length -eq 0) { continue }
        if ($spans.Count -ge $MaxLines -or ($chars + $text.Length) -gt $MaxChars) { break }
        $chars += $text.Length
        $minX = [double]::MaxValue; $minY = [double]::MaxValue; $maxX = 0.0; $maxY = 0.0
        foreach ($word in $line.Words) {
            $r = $word.BoundingRect
            $minX = [Math]::Min($minX, $r.X); $minY = [Math]::Min($minY, $r.Y)
            $maxX = [Math]::Max($maxX, $r.X + $r.Width); $maxY = [Math]::Max($maxY, $r.Y + $r.Height)
        }
        $entry = [ordered]@{ text = $text }
        if ($maxX -gt $minX -and $maxY -gt $minY) {
            $entry['bounds'] = @(
                [Math]::Round($minX / $w, 5),
                [Math]::Round(1 - ($maxY / $h), 5),
                [Math]::Round(($maxX - $minX) / $w, 5),
                [Math]::Round(($maxY - $minY) / $h, 5))
        }
        $null = $spans.Add($entry)
    }

    $json = ConvertTo-Json -InputObject ([ordered]@{ kind = 'image'; spans = @($spans) }) -Depth 5 -Compress
    $out = [Console]::OpenStandardOutput()
    $payload = (New-Object System.Text.UTF8Encoding($false)).GetBytes($json)
    $out.Write($payload, 0, $payload.Length)
    $out.Flush()
    exit 0
} catch {
    Fail ('Windows OCR failed: ' + $_.Exception.Message)
}
