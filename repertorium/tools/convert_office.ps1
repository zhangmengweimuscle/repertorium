param(
    [Parameter(Mandatory = $true)][string]$InputPath,
    [Parameter(Mandatory = $true)][string]$OutputPath,
    [Parameter(Mandatory = $true)][ValidateSet('docx', 'xlsx', 'pptx')][string]$Kind
)

$ErrorActionPreference = 'Stop'

function Release-Com($obj) {
    if ($null -ne $obj) {
        try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($obj) } catch {}
    }
}

$app = $null
try {
    if ($Kind -eq 'docx') {
        $doc = $null
        try { $app = New-Object -ComObject KWps.Application } catch { $app = $null }
        if ($null -eq $app) { $app = New-Object -ComObject Word.Application }
        try { $app.Visible = $false } catch {}
        try { $app.DisplayAlerts = 0 } catch {}
        $doc = $app.Documents.Open($InputPath, $false, $true)
        if ($null -eq $doc) { throw 'open failed' }
        try { $doc.SaveAs2($OutputPath, 16) } catch { $doc.SaveAs($OutputPath, 16) }
        $doc.Close(0)
    } elseif ($Kind -eq 'xlsx') {
        $book = $null
        try { $app = New-Object -ComObject Ket.Application } catch { $app = $null }
        if ($null -eq $app) { $app = New-Object -ComObject Excel.Application }
        try { $app.Visible = $false } catch {}
        try { $app.DisplayAlerts = 0 } catch {}
        $book = $app.Workbooks.Open($InputPath, 0, $true)
        if ($null -eq $book) { throw 'open failed' }
        $book.SaveAs($OutputPath, 51)
        $book.Close($false)
    } else {
        $pres = $null
        try { $app = New-Object -ComObject KWpp.Application } catch { $app = $null }
        if ($null -eq $app) { $app = New-Object -ComObject PowerPoint.Application }
        $pres = $app.Presentations.Open($InputPath, $true, $false, $false)
        if ($null -eq $pres) { throw 'open failed' }
        $pres.SaveAs($OutputPath, 24)
        $pres.Close()
    }
    if (-not (Test-Path -LiteralPath $OutputPath)) { throw 'no output produced' }
    Write-Output 'ok'
}
finally {
    try { if ($null -ne $app) { $app.Quit() } } catch {}
    Release-Com $app
}
