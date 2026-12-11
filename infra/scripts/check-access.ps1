<#
Independent access check for Azure Files (T-SEC-2 / T-SEC-3).

`searchbench audit` writes audit-files-request.csv (persona, doc_id, unc_path). Run this script on a
domain-joined Windows machine *as each persona* (for example: runas /user:CONTOSO\test.minimo powershell),
with the share reachable over SMB (port 445) and Kerberos/AD authentication configured on the account.
It appends one row per file to the results CSV; pass that file to `searchbench audit --files-results`.

  .\check-access.ps1 -Request audit-files-request.csv -Persona minimo -Results access-results.csv
#>
param(
  [Parameter(Mandatory)] [string] $Request,
  [Parameter(Mandatory)] [string] $Persona,
  [Parameter(Mandatory)] [string] $Results
)
$rows = Import-Csv $Request | Where-Object { $_.persona -eq $Persona }
$out = foreach ($r in $rows) {
  $ok = $false
  try {
    $fs = [System.IO.File]::Open($r.unc_path, 'Open', 'Read', 'ReadWrite')
    $fs.Close()
    $ok = $true
  } catch [System.UnauthorizedAccessException] {
    $ok = $false
  } catch {
    Write-Warning "$($r.unc_path): $($_.Exception.Message)"
    continue   # not found / network error: unchecked, not a verdict
  }
  [pscustomobject]@{ persona = $r.persona; doc_id = $r.doc_id; accessible = $ok.ToString().ToLower() }
}
$out | Export-Csv $Results -NoTypeInformation -Append
Write-Host "$($out.Count) of $($rows.Count) files checked for $Persona"
