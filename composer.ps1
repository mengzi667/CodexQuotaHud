# Reads accessibility rectangles from the supplied Codex window. No text or values are read.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$editorType = [System.Windows.Automation.ControlType]::Edit
$buttonType = [System.Windows.Automation.ControlType]::Button
$typeProperty = [System.Windows.Automation.AutomationElement]::ControlTypeProperty
$editorFilter = New-Object System.Windows.Automation.PropertyCondition ($typeProperty, $editorType)
$buttonFilter = New-Object System.Windows.Automation.PropertyCondition ($typeProperty, $buttonType)
$imageFilter = New-Object System.Windows.Automation.PropertyCondition ($typeProperty, [System.Windows.Automation.ControlType]::Image)
$progressFilter = New-Object System.Windows.Automation.PropertyCondition ($typeProperty, [System.Windows.Automation.ControlType]::ProgressBar)
$controlFilter = [System.Windows.Automation.OrCondition]::new([System.Windows.Automation.Condition[]]@($buttonFilter, $imageFilter, $progressFilter))
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$descendants = [System.Windows.Automation.TreeScope]::Descendants

function Get-Rect($rect) {
    return @(
        [int][Math]::Floor($rect.Left), [int][Math]::Floor($rect.Top),
        [int][Math]::Ceiling($rect.Right), [int][Math]::Ceiling($rect.Bottom)
    )
}

function Find-Composer([long]$handle) {
    $root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]::new($handle))
    $frame = $root.Current.BoundingRectangle
    $candidates = @()
    foreach ($edit in $root.FindAll($descendants, $editorFilter)) {
        $editor = $edit.Current
        $box = $editor.BoundingRectangle
        if ($editor.IsOffscreen -or $box.IsEmpty -or $box.Width -lt 180 -or
            $editor.ClassName -notmatch '(?:^|\s)ProseMirror(?:\s|$)') {
            continue
        }
        $group = $walker.GetParent($edit)
        if (-not $group) { continue }
        $surface = $group.Current.BoundingRectangle
        if ($surface.IsEmpty -or $surface.Width -gt $box.Width + 140 -or
            -not $frame.Contains($surface) -or -not $surface.Contains($box) -or
            $surface.Bottom - $box.Bottom -gt 110) {
            continue
        }
        $visible = @()
        $toolbar = @()
        foreach ($control in $group.FindAll($descendants, $controlFilter)) {
            $item = $control.Current
            $rect = $item.BoundingRectangle
            if ($item.IsOffscreen -or $rect.IsEmpty -or $rect.Width -le 0 -or $rect.Height -le 0 -or
                -not $surface.IntersectsWith($rect)) {
                continue
            }
            $visible += ,(Get-Rect $rect)
            if ($item.ControlType -eq $buttonType -and $item.ClassName -match 'token-button-composer' -and $rect.Top -ge $box.Bottom - 3) {
                $toolbar += $rect
            }
        }
        if ($toolbar.Count -lt 2) { continue }
        $lower = ($toolbar | Measure-Object -Property Bottom -Maximum).Maximum
        $bottomRow = @($toolbar | Where-Object { [Math]::Abs($_.Bottom - $lower) -le 3 })
        if ($bottomRow.Count -lt 2) { continue }
        $upper = ($bottomRow | Measure-Object -Property Top -Maximum).Maximum
        if ($lower - $upper -lt 20) { continue }
        $candidates += [pscustomobject]@{
            composer = @(Get-Rect $surface)
            row = @([int][Math]::Ceiling($surface.Left), [int][Math]::Ceiling($upper), [int][Math]::Floor($surface.Right), [int][Math]::Floor($lower))
            controls = $visible
            focused = $editor.HasKeyboardFocus
        }
    }
    if ($candidates.Count -eq 1) { return $candidates[0] }
    $focused = @($candidates | Where-Object { $_.focused })
    if ($focused.Count -eq 1) { return $focused[0] }
    return $null
}

while ($null -ne ($line = [Console]::ReadLine())) {
    $handle = 0L
    if (-not [long]::TryParse($line, [ref]$handle) -or $handle -le 0) { continue }
    $position = $null
    try { $position = Find-Composer $handle } catch { }
    $json = ConvertTo-Json -InputObject @{ window = $handle; anchor = $position } -Compress -Depth 5
    [Console]::WriteLine($json)
}
