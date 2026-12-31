param(
    [ValidateSet("Start","Reuse","Restore")][string]$Mode,
    [string]$DataDir, [string]$Address,
    [ValidatePattern('^[a-f0-9]{32}$')][string]$Token
)
$ErrorActionPreference = "Stop"
$marker = Join-Path $DataDir "$Token.w32"
$names = @("SmartDoor-$Token-UDP","SmartDoor-$Token-TCP")
if ($Mode -eq "Restore") {
    try {
        foreach ($name in $names) {
            Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
        }
    } finally {
        if (Test-Path -LiteralPath $marker) {
            Start-Service -Name W32Time
            Remove-Item -LiteralPath $marker
        }
    }
    return
}
$nic = @(Get-NetIPAddress -IPAddress $Address -AddressFamily IPv4)
if ($nic.Count -ne 1) { throw "Expected one local interface." }
if ($Mode -eq "Start") {
    $bound = @(Get-NetUDPEndpoint -LocalPort 123 -ErrorAction SilentlyContinue |
        Where-Object { $_.LocalAddress -in @("0.0.0.0","::",$Address) })
    if ($bound.Count) {
        # Avoid Get-CimInstance Win32_Service: WMI can stall for minutes on
        # some machines, which previously timed out backend startup.
        $clock = Get-Service -Name W32Time
        $clockPid = 0
        foreach ($line in (& sc.exe queryex W32Time)) {
            if ($line -match '^\s*PID\s+:\s*(\d+)') { $clockPid = [int]$Matches[1] }
        }
        $foreign = @($bound | Where-Object { $_.OwningProcess -ne $clockPid })
        if ($clock.Status -ne "Running" -or $foreign.Count) {
            throw "UDP 123 busy and no valid NTP response. Check Get-NetUDPEndpoint -LocalPort 123."
        }
        New-Item -ItemType File -Path $marker | Out-Null
        Stop-Service -Name W32Time
    }
}
foreach ($protocol in @("UDP","TCP")) {
    $port = if ($protocol -eq "UDP") { 123 } else { 8443 }
    $name = "SmartDoor-$Token-$protocol"
    $params = @{
        Name=$name; DisplayName=$name; Direction="Inbound"; Action="Allow"; Protocol=$protocol
        LocalPort=$port; LocalAddress=$Address; InterfaceAlias=$nic[0].InterfaceAlias
        RemoteAddress="LocalSubnet"; Profile="Any"
    }
    New-NetFirewallRule @params | Out-Null
}
