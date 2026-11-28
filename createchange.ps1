$uri = 'http://127.0.0.1:8000/changes'

$headers = @{
    'accept' = '*/*'
}

$body = [ordered]@{
    CHANGETYPE1                      = 'NORMAL'
    CHANGETYPE2                      = 'BAU'
    CHANGETYPE3                      = 'MAINTENENACE'
    CHANGE_CATEGORY                  = 'INFRASTRUCTURE'
    CHANGEIMPACT                     = 'LOW'
    CHANGESUMMARY                    = 'Automated hygiene server reboots change'
    CHANGEDESCRIPTION                = 'Automated hygiene server reboots change to reboot servers which are not restart for more than 120 days'
    SCHEDULESTARTDATETIME            = '2026-12-03 08:30:00'
    SCHEDULEENDDATETIME              = '2026-12-03 20:30:00'
    UATSIGNOFF                       = 'NO'
    REGRESSIONSIGNOFF                = 'NO'
    PERFORMANCESIGNOFF               = 'NO'
    ROLLBACKSIGNOFF                  = 'NO'
    UATNAJUSTIFICATION               = 'Restart Servers/Services'
    REGRESSIONNAJUSTIFICATION        = 'Restart Servers/Services'
    PERFORMANCENAJUSTIFICATION       = 'Restart Servers/Services'
    ROLLBACKNAJUSTIFICATION          = 'Restart Servers/Services'
    IMPLEMENTATIONPLAN               = 'Automated hygiene server reboots change to reboot servers which are not restart for more than 120 days'
    POSTIMPLEMENTATIONVALIDATIONPLAN = 'Once reboot is completed check servers are reachable and check uptime -s and ensure netprobes are up'
    ROLLBACKPLAN                     = 'NA'
    POSTROLLBACKVALIDATIONPLAN       = 'NA'
    SERVERLIST                       = 'ukserver01,ukserver02'
    IMPACTED_COUNTRY                 = @('UNITED KINGDOM')
    ENVIRONMENT                      = 'PRODUCTION'
    STATUS                           = 'DRAFT'
}

$json = $body | ConvertTo-Json -Depth 5

try {
    $response = Invoke-RestMethod -Uri $uri -Method Post -Headers $headers `
        -ContentType 'application/json' -Body $json
    $response | ConvertTo-Json -Depth 10
}
catch {
    Write-Error "Request failed: $($_.Exception.Message)"
    if ($_.ErrorDetails.Message) { Write-Host $_.ErrorDetails.Message }
}