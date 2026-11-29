param(
    [Parameter(Mandatory = $true, Position = 0, HelpMessage = "Change number, e.g. CHG0000001")]
    [ValidatePattern('^CHG\d{7}$')]
    [string]$ChangeNumber,

    [string]$BaseUrl = 'http://127.0.0.1:8000'
)

$ErrorActionPreference = 'Stop'

$changeUri  = "$BaseUrl/changes/$ChangeNumber"
$statusUri  = "$changeUri/status"
$headers    = @{ accept = '*/*' }

function Set-ChangeStatus {
    param(
        [string]$Status,
        [string]$Comment
    )
    $body = @{ STATUS = $Status; COMMENT = $Comment } | ConvertTo-Json -Compress
    Invoke-RestMethod -Method Patch -Uri $statusUri -Headers $headers -ContentType 'application/json' -Body $body
}

Write-Host "[TASK 1] FETCH CHANGE DETAILS ($ChangeNumber)"
Invoke-RestMethod -Method Get -Uri $changeUri -Headers $headers

Write-Host "[TASK 2] CHANGE STATUS FROM DRAFT TO SUBMITTED"
Set-ChangeStatus -Status 'SUBMITTED' -Comment 'Ready for review'

Write-Host "[TASK 3] CHANGE STATUS FROM SUBMITTED TO APPROVED"
Set-ChangeStatus -Status 'APPROVED' -Comment 'Approved Changes'

Write-Host "[TASK 4] CHANGE STATUS FROM APPROVED TO SCHEDULED"
Set-ChangeStatus -Status 'SCHEDULED' -Comment 'Post Approval System moved to Scheduled status'

Write-Host "[TASK 5] CHANGE STATUS FROM SCHEDULED TO IMPLEMENT"
Set-ChangeStatus -Status 'IMPLEMENT' -Comment 'Change request available for implementation'
