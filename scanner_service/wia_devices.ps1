# Enumerates WIA scanners and returns diagnostics for the local bridge.
# Output is a single JSON object so the Python service can parse it reliably.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Get-WiaPropertyValue($properties, [string]$name) {
    try {
        foreach ($property in $properties) {
            if ($property.Name -eq $name) { return [string]$property.Value }
        }
    } catch { }
    return ''
}

$diagnostics = [ordered]@{
    powershell_bitness = $(if ([Environment]::Is64BitProcess) { '64-bit' } else { '32-bit' })
    wia_service = 'Unknown'
    wia_service_start_type = ''
    wia_service_error = ''
    wia_device_count = 0
    scanner_device_count = 0
    wia_devices = @()
    device_errors = @()
    imaging_devices = @()
    problem_devices = @()
    wia_error = ''
    hint = ''
}

$devices = @()

# --- Windows Image Acquisition service -------------------------------------
try {
    $service = Get-Service -Name stisvc -ErrorAction Stop
    $diagnostics.wia_service = [string]$service.Status
    $diagnostics.wia_service_start_type = [string]$service.StartType
} catch {
    $diagnostics.wia_service = 'Not installed'
    $diagnostics.wia_service_error = $_.Exception.Message
}

# --- WIA COM enumeration ----------------------------------------------------
$wiaOk = $true
$wiaError = ''
try {
    $manager = New-Object -ComObject WIA.DeviceManager
    $allDevices = @()
    foreach ($info in $manager.DeviceInfos) {
        # A disconnected or half-installed device can throw while its properties
        # are read. Skip that entry but keep enumerating the remaining devices.
        try {
            $type = 0
            try { $type = [int]$info.Type } catch { }
            $name = Get-WiaPropertyValue $info.Properties 'Name'
            $description = Get-WiaPropertyValue $info.Properties 'Description'
            $manufacturer = Get-WiaPropertyValue $info.Properties 'Manufacturer'
            $port = Get-WiaPropertyValue $info.Properties 'Port'
            if ([string]::IsNullOrWhiteSpace($name)) { $name = $description }
            $entry = [PSCustomObject]@{
                id = [string]$info.DeviceID
                type = $type
                name = $name
                description = $description
                manufacturer = $manufacturer
                port = $port
            }
            $allDevices += $entry
            # WIA type 1 is ScannerDeviceType. Do not invent a scanner from other types.
            if ($type -eq 1) { $devices += $entry }
        } catch {
            $diagnostics.device_errors += [string]$_.Exception.Message
        }
    }
    $diagnostics.wia_device_count = @($allDevices).Count
    $diagnostics.scanner_device_count = @($devices).Count
    $diagnostics.wia_devices = @($allDevices)
} catch {
    $wiaOk = $false
    $wiaError = $_.Exception.Message
    $diagnostics.wia_error = $wiaError
}

# COM activation normally demand-starts the manual WIA service. Re-check it so
# the reported state reflects what happened during enumeration.
try {
    $serviceAfter = Get-Service -Name stisvc -ErrorAction Stop
    $diagnostics.wia_service = [string]$serviceAfter.Status
    $diagnostics.wia_service_start_type = [string]$serviceAfter.StartType
} catch { }

# --- PnP imaging devices (helps distinguish "no hardware" from "driver/WIA") -
try {
    $imaging = @(
        Get-PnpDevice -Class Image -ErrorAction SilentlyContinue | ForEach-Object {
            [PSCustomObject]@{
                status = [string]$_.Status
                name = [string]$_.FriendlyName
                instance_id = [string]$_.InstanceId
                problem = [string]$_.Problem
                problem_description = [string]$_.ProblemDescription
            }
        }
    )
    $diagnostics.imaging_devices = @($imaging)
    $diagnostics.problem_devices = @($imaging | Where-Object { $_.status -ne 'OK' })
} catch {
    $diagnostics.wia_service_error = (($diagnostics.wia_service_error, $_.Exception.Message) -join '; ').Trim('; ')
}

# --- Actionable diagnosis ---------------------------------------------------
if (-not $wiaOk) {
    if ($diagnostics.wia_service -ne 'Running') {
        $diagnostics.hint = 'The Windows Image Acquisition (WIA) service is not running. Start the service, then refresh the scanner.'
    } else {
        $diagnostics.hint = "Windows WIA could not enumerate scanners: $wiaError"
    }
} elseif (@($devices).Count -gt 0) {
    $diagnostics.hint = 'Scanner ready.'
} elseif (@($diagnostics.imaging_devices).Count -gt 0) {
    $diagnostics.hint = 'Windows sees an imaging device, but WIA exposes no scanner. Install or repair the scanner WIA driver, or check whether the device is TWAIN-only.'
} else {
    $diagnostics.hint = 'Windows WIA is available, but no scanner is visible. Power on the scanner, use a USB data cable, try another USB port, and install its WIA driver.'
}

$result = [PSCustomObject]@{
    ok = $wiaOk
    devices = @($devices)
    diagnostics = [PSCustomObject]$diagnostics
    error = $wiaError
}
Write-Output ($result | ConvertTo-Json -Depth 8 -Compress)
if ($wiaOk) { exit 0 } else { exit 1 }
