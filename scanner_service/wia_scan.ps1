# Acquires one page from a WIA scanner and saves it as an image file.
# Parameters are supplied by the local Python bridge; output is JSON only.
param(
    [Parameter(Mandatory = $true)][string]$DeviceId,
    [Parameter(Mandatory = $true)][string]$OutputPath,
    [int]$Dpi = 300
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$device = $null
$item = $null
$image = $null
$savedPath = ''
$savedFormat = ''

function Set-WiaProperty($properties, [int]$id, $value) {
    try {
        $property = $properties.Item($id)
        if ($null -ne $property) { $property.Value = $value }
    } catch { }
}

try {
    if ($Dpi -lt 150) { $Dpi = 150 }
    if ($Dpi -gt 600) { $Dpi = 600 }

    $manager = New-Object -ComObject WIA.DeviceManager
    $info = $null
    foreach ($candidate in $manager.DeviceInfos) {
        if ([string]$candidate.DeviceID -eq $DeviceId) { $info = $candidate; break }
    }
    if ($null -eq $info) {
        throw "The selected scanner is no longer available. Check the USB cable and driver."
    }

    $device = $info.Connect()
    if ($null -eq $device) { throw "Windows could not open the scanner." }

    # Prefer the flatbed for identity cards (WIA_DPS_DOCUMENT_HANDLING_SELECT = 3088).
    Set-WiaProperty $device.Properties 3088 2

    if ($device.Items.Count -lt 1) {
        throw "The scanner does not expose a scannable item. Check its WIA driver."
    }
    $item = $device.Items.Item(1)

    # Colour intent, 300 DPI by default. Unsupported values are ignored safely.
    Set-WiaProperty $item.Properties 6146 1
    Set-WiaProperty $item.Properties 6147 $Dpi
    Set-WiaProperty $item.Properties 6148 $Dpi

    $directory = Split-Path -Parent $OutputPath
    if (-not (Test-Path $directory)) { New-Item -ItemType Directory -Force -Path $directory | Out-Null }
    $basePath = [System.IO.Path]::Combine($directory, [System.IO.Path]::GetFileNameWithoutExtension($OutputPath))

    $formats = @(
        @{ Guid = '{B96B3CAF-0728-11D3-9D7B-0000F81EF32E}'; Extension = '.png'; Name = 'PNG' },
        @{ Guid = '{B96B3CAE-0728-11D3-9D7B-0000F81EF32E}'; Extension = '.jpg'; Name = 'JPEG' },
        @{ Guid = '{B96B3CAB-0728-11D3-9D7B-0000F81EF32E}'; Extension = '.bmp'; Name = 'BMP' }
    )
    $lastError = $null
    foreach ($format in $formats) {
        try {
            $image = $item.Transfer($format.Guid)
            if ($null -eq $image) { throw "The scanner returned no image." }
            $savedPath = $basePath + $format.Extension
            if (Test-Path $savedPath) { Remove-Item $savedPath -Force }
            $image.SaveFile($savedPath)
            $savedFormat = $format.Name
            break
        }
        catch {
            $lastError = $_.Exception.Message
            $image = $null
        }
    }
    if ([string]::IsNullOrWhiteSpace($savedPath) -or -not (Test-Path $savedPath)) {
        throw "The scanner did not return an image. $lastError"
    }
    $fileInfo = Get-Item $savedPath
    if ($fileInfo.Length -lt 1000) {
        throw "The scanner returned an empty image. Place the ID card on the flatbed and try again."
    }

    $result = [PSCustomObject]@{
        ok = $true
        path = $savedPath
        format = $savedFormat
        width = [int]$image.Width
        height = [int]$image.Height
        bytes = [long]$fileInfo.Length
        error = ''
    }
    Write-Output ($result | ConvertTo-Json -Compress)
    exit 0
}
catch {
    $result = [PSCustomObject]@{
        ok = $false
        path = ''
        format = ''
        width = 0
        height = 0
        bytes = 0
        error = $_.Exception.Message
    }
    Write-Output ($result | ConvertTo-Json -Compress)
    exit 1
}
finally {
    if ($null -ne $image) { try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($image) } catch { } }
    if ($null -ne $item) { try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($item) } catch { } }
    if ($null -ne $device) { try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($device) } catch { } }
}
