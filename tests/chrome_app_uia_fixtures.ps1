param([ValidateSet('clipboard','focus','profile')][string]$Case)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -TypeDefinition @'
public static class FixtureClipboard {
  public static string Value = "PREVIOUS TEXT";
  public static uint Sequence = 1;
  public static bool Image = false;
  public static string GetText() { return Value; }
  public static void SetText(string text) { Value = text; Sequence++; }
  public static bool ContainsImage() { return Image; }
  public static bool ContainsFileDropList() { return false; }
  public static bool ContainsAudio() { return false; }
}
public static class FixtureWin32 {
  public static long Foreground = 12345;
  public static bool RaceOnRestore = false;
  public static long GetForegroundWindow() { return Foreground; }
  public static uint GetClipboardSequenceNumber() { return FixtureClipboard.Sequence; }
  public static bool RestoreTextIfUnchanged(uint seq, string previous) {
    if (RaceOnRestore) FixtureClipboard.SetText("CONCURRENT UPDATE");
    if (seq != FixtureClipboard.Sequence) return false;
    FixtureClipboard.SetText(previous); return true;
  }
}
'@
$tokens = $null; $errors = $null
$source = Join-Path $PSScriptRoot '../claimreg/notebooklm/chrome_app_uia.ps1'
$ast = [System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path $source), [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'helper parse failed' }
foreach ($name in @('Get-ProxyHash','Test-ClipboardSafe','Assert-CaptureProvenance','Invoke-CopyCapture',
                    'Get-ProfilePath','Assert-ProfileText','Assert-WindowForeground','Send-WindowKeys','Open-UrlInNewTab')) {
  $fn = $ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name}, $true)
  $code = $fn.Extent.Text.Replace('[ClaimRegistryWin32]', '[FixtureWin32]').Replace('[System.Windows.Forms.Clipboard]', '[FixtureClipboard]')
  $code = $code.Replace('New-Object -ComObject WScript.Shell', '$script:Shell')
  Invoke-Expression $code
}
$script:Now = [datetime]'2026-12-01T00:00:00'
function Get-Date { return $script:Now }
function Start-Sleep { param($Milliseconds) $script:Now = $script:Now.AddMilliseconds($Milliseconds) }
function Set-WindowForeground($Window) { Assert-WindowForeground $Window }
function Require($Condition, $Message) { if (-not $Condition) { throw $Message } }
$script:Keys = @()
$script:ChangeFocus = $false
$script:Shell = [pscustomobject]@{}
$script:Shell | Add-Member ScriptMethod SendKeys {
  param($Keys)
  $script:Keys += $Keys
  if ($script:ChangeFocus) { [FixtureWin32]::Foreground = 98765 }
}
if ($Case -eq 'focus') {
  $window = [pscustomobject]@{Current = [pscustomobject]@{NativeWindowHandle = 12345}}
  [FixtureWin32]::Foreground = 98765
  $failed = $false; try { Open-UrlInNewTab $window 'chrome://version' } catch { $failed = $true }
  Require ($failed -and $script:Keys.Count -eq 0) 'failed focus sent keys'
  [FixtureWin32]::Foreground = 12345; $script:ChangeFocus = $true
  $failed = $false; try { Open-UrlInNewTab $window 'chrome://version' } catch { $failed = $true }
  Require ($failed -and $script:Keys.Count -eq 1 -and $script:Keys[0] -eq '^t') 'focus change after Ctrl+T was not rejected'
  $script:Keys = @(); $script:ChangeFocus = $false; [FixtureWin32]::Foreground = 12345
  $handle = Open-UrlInNewTab $window 'chrome://version'
  Require ($handle -eq 12345 -and $script:Keys.Count -eq 3) 'same-window navigation failed'
} elseif ($Case -eq 'profile') {
  $expected = 'C:\Users\test\AppData\Local\Google\Chrome\User Data\Profile 11'
  Assert-ProfileText ("Profile Path:`n" + $expected) $expected
  Assert-ProfileText ("Profile Path:`n" + $expected.ToUpperInvariant() + '\') $expected
  foreach ($path in @('C:\UNRELATED\Profile 11', ($expected + '0'), 'Profile 11')) {
    $failed = $false; try { Assert-ProfileText ("Profile Path:`n" + $path) $expected } catch { $failed = $true }
    Require $failed "accepted wrong path $path"
  }
} else {
  $script:Answer = 'This is a substantive matched response with more than twenty ordinary words describing study design population results limitations and the actual numeric observations with meaningful qualifiers.'
  $copy = [pscustomobject]@{Current = [pscustomobject]@{ControlType = [System.Windows.Automation.ControlType]::Button; Name = 'Copy model response to clipboard'}}
  $copy | Add-Member ScriptMethod GetCurrentPattern {
    $p = [pscustomobject]@{}
    $p | Add-Member ScriptMethod Invoke {
      switch ($script:Mode) {
        'foreign' { [FixtureClipboard]::SetText('NEW TEXT FROM ANOTHER APPLICATION') }
        'empty' { [FixtureClipboard]::SetText('') }
        'image' { [FixtureClipboard]::SetText(''); [FixtureClipboard]::Image = $true }
        'valid' { [FixtureClipboard]::SetText($script:Answer) }
      }
    }
    return $p
  }
  $elements = @([pscustomobject]@{Current = [pscustomobject]@{ControlType = [System.Windows.Automation.ControlType]::Text; Name = 'Question'}},
                [pscustomobject]@{Current = [pscustomobject]@{ControlType = [System.Windows.Automation.ControlType]::Text; Name = $script:Answer}}, $copy)
  foreach ($mode in @('foreign','empty','image')) {
    [FixtureClipboard]::SetText('PREVIOUS TEXT'); [FixtureClipboard]::Image = $false; $script:Mode = $mode
    $failed = $false; try { Invoke-CopyCapture $elements 0 2 '' | Out-Null } catch { $failed = $true }
    Require $failed "accepted unverified $mode capture"
    $expected = if ($mode -eq 'foreign') { 'NEW TEXT FROM ANOTHER APPLICATION' } else { '' }
    Require ([FixtureClipboard]::Value -eq $expected) "overwrote $mode clipboard update"
  }
  [FixtureClipboard]::Image = $false; [FixtureClipboard]::SetText('PREVIOUS TEXT'); $script:Mode = 'none'
  try { Invoke-CopyCapture $elements 0 2 '' | Out-Null } catch {}
  Require ([FixtureClipboard]::Value -eq 'PREVIOUS TEXT') 'sentinel-only failure did not restore text'
  [FixtureClipboard]::SetText('PREVIOUS TEXT'); $script:Mode = 'valid'
  $captured = Invoke-CopyCapture $elements 0 2 ''
  Require ($captured.Answer -eq $script:Answer -and [FixtureClipboard]::Value -eq 'PREVIOUS TEXT') 'valid copy/restore failed'
  [FixtureWin32]::RaceOnRestore = $true
  $captured = Invoke-CopyCapture $elements 0 2 ''
  Require ($captured.ClipboardRestoreSkipped -and [FixtureClipboard]::Value -eq 'CONCURRENT UPDATE') 'restoration clobbered concurrent copy'
}
[pscustomobject]@{ok = $true; case = $Case; real_clipboard_or_browser_accessed = $false} | ConvertTo-Json -Compress
