param(
  [Parameter(Mandatory = $true)]
  [string]$RequestPath
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class ClaimRegistryWin32 {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern uint GetClipboardSequenceNumber();
  [DllImport("user32.dll")] private static extern bool OpenClipboard(IntPtr owner);
  [DllImport("user32.dll")] private static extern bool CloseClipboard();
  [DllImport("user32.dll")] private static extern bool EmptyClipboard();
  [DllImport("user32.dll")] private static extern IntPtr SetClipboardData(uint format, IntPtr data);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] private static extern IntPtr CreateWindowEx(
    uint exStyle, string cls, string title, uint style, int x, int y, int w, int h,
    IntPtr parent, IntPtr menu, IntPtr instance, IntPtr param);
  [DllImport("user32.dll")] private static extern bool DestroyWindow(IntPtr window);
  [DllImport("kernel32.dll")] private static extern IntPtr GlobalAlloc(uint flags, UIntPtr size);
  [DllImport("kernel32.dll")] private static extern IntPtr GlobalLock(IntPtr data);
  [DllImport("kernel32.dll")] private static extern bool GlobalUnlock(IntPtr data);
  [DllImport("kernel32.dll")] private static extern IntPtr GlobalFree(IntPtr data);

  // Compare and restore under the clipboard lock, so a concurrent application cannot be clobbered
  // between a sequence check and replacement. The temporary owner is never shown.
  public static bool RestoreTextIfUnchanged(uint sequence, string text) {
    IntPtr memory = IntPtr.Zero, owner = IntPtr.Zero;
    bool opened = false;
    try {
      if (!String.IsNullOrEmpty(text)) {
        char[] chars = (text + "\0").ToCharArray();
        memory = GlobalAlloc(2, (UIntPtr)(chars.Length * 2));
        if (memory == IntPtr.Zero) return false;
        IntPtr address = GlobalLock(memory);
        if (address == IntPtr.Zero) return false;
        try { Marshal.Copy(chars, 0, address, chars.Length); } finally { GlobalUnlock(memory); }
      }
      owner = CreateWindowEx(0, "STATIC", "Claim Registry clipboard owner", 0, 0, 0, 0, 0,
        IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero);
      if (owner == IntPtr.Zero || !OpenClipboard(owner)) return false;
      opened = true;
      if (GetClipboardSequenceNumber() != sequence) return false;
      if (!EmptyClipboard()) return false;
      if (memory != IntPtr.Zero) {
        if (SetClipboardData(13, memory) == IntPtr.Zero) return false; // CF_UNICODETEXT
        memory = IntPtr.Zero; // clipboard now owns the allocation
      }
      return true;
    } finally {
      if (opened) CloseClipboard();
      if (owner != IntPtr.Zero) DestroyWindow(owner);
      if (memory != IntPtr.Zero) GlobalFree(memory);
    }
  }
}
'@
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class CrChromeFocus {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
}
'@

function Norm([string]$Text) {
  return [regex]::Replace($Text, '\s+', ' ').Trim()
}

function Read-Request([string]$Path) {
  return Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
}

function Find-Window([string]$TitleContains, [long]$WindowHandle = 0) {
  if ([string]::IsNullOrWhiteSpace($TitleContains)) { throw 'window_title is required' }
  $root = [System.Windows.Automation.AutomationElement]::RootElement
  $all = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
  $matches = @()
  foreach ($e in $all) {
    try {
      $classOk = $e.Current.ClassName -eq 'Chrome_WidgetWin_1'
      $titleOk = $e.Current.Name.IndexOf($TitleContains, [System.StringComparison]::OrdinalIgnoreCase) -ge 0
      $handleOk = ($WindowHandle -eq 0) -or ($e.Current.NativeWindowHandle -eq $WindowHandle)
      if ($classOk -and $titleOk -and $handleOk) { $matches += $e }
    } catch {}
  }
  if ($matches.Count -eq 0) {
    if ($WindowHandle -ne 0) { throw "bound Chrome window $WindowHandle is gone or no longer matches '$TitleContains'" }
    throw "no Chrome app window matching '$TitleContains'"
  }
  if ($matches.Count -gt 1) { throw "ambiguous Chrome app window title '$TitleContains' ($($matches.Count) matches)" }
  return $matches[0]
}

function Find-Document($Window, [string]$NotebookTitle) {
  $all = $Window.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
  $matches = @()
  foreach ($e in $all) {
    try {
      if ($e.Current.ControlType -eq [System.Windows.Automation.ControlType]::Document -and
          $e.Current.Name -eq $NotebookTitle) { $matches += $e }
    } catch {}
  }
  if ($matches.Count -ne 1) { throw "expected one document named '$NotebookTitle', found $($matches.Count)" }
  return $matches[0]
}

function Find-QueryBox($Document) {
  $all = $Document.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
  $matches = @()
  foreach ($e in $all) {
    try {
      if ($e.Current.ControlType -eq [System.Windows.Automation.ControlType]::Edit -and
          $e.Current.Name -eq 'Query box' -and $e.Current.ClassName -like '*query-box-input*') { $matches += $e }
    } catch {}
  }
  if ($matches.Count -ne 1) { throw "expected one chat Query box, found $($matches.Count)" }
  return $matches[0]
}

function Find-Submit($Document, $QueryBox) {
  $all = $Document.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
  $q = $QueryBox.Current.BoundingRectangle
  $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
  $candidates = @()
  foreach ($e in $all) {
    try {
      if ($e.Current.ControlType -eq [System.Windows.Automation.ControlType]::Button -and $e.Current.Name -eq 'Submit') {
        $parent = $walker.GetParent($e)
        $chatSubmit = $false
        for ($depth = 0; $parent -and $depth -lt 3; $depth++) {
          if ($parent.Current.ClassName -like '*submit-button*') { $chatSubmit = $true; break }
          $parent = $walker.GetParent($parent)
        }
        if ($chatSubmit) {
          $r = $e.Current.BoundingRectangle
          $dx = [math]::Abs(($r.X + $r.Width / 2) - ($q.X + $q.Width / 2))
          $dy = [math]::Abs(($r.Y + $r.Height / 2) - ($q.Y + $q.Height / 2))
          $candidates += [pscustomobject]@{ Element = $e; Distance = $dx + $dy }
        }
      }
    } catch {}
  }
  if ($candidates.Count -eq 0) { throw 'chat Submit button not found' }
  $candidates = $candidates | Sort-Object Distance
  return $candidates[0].Element
}

function Get-DocumentElements($Document) {
  return @($Document.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition))
}

function Find-UserTurns($Elements, [string]$Query) {
  $key = Norm $Query
  $indices = @()
  for ($i = 0; $i -lt $Elements.Count; $i++) {
    try {
      if ($Elements[$i].Current.ControlType -eq [System.Windows.Automation.ControlType]::Text -and
          (Norm $Elements[$i].Current.Name) -eq $key) { $indices += $i }
    } catch {}
  }
  return ,$indices
}

function Find-NextUserTurn($Elements, [int]$AfterIndex) {
  for ($i = $AfterIndex + 1; $i -lt $Elements.Count; $i++) {
    try {
      if ($Elements[$i].Current.ControlType -eq [System.Windows.Automation.ControlType]::Text -and
          $Elements[$i].Current.ClassName -like '*md3-body-text*') { return $i }
    } catch {}
  }
  return -1
}

function Find-CopyAfter($Elements, [int]$AfterIndex, [int]$StopIndex = -1) {
  $limit = if ($StopIndex -ge 0) { $StopIndex } else { $Elements.Count }
  for ($i = $AfterIndex + 1; $i -lt $limit; $i++) {
    try {
      if ($Elements[$i].Current.ControlType -eq [System.Windows.Automation.ControlType]::Button -and
          $Elements[$i].Current.Name -eq 'Copy model response to clipboard') { return $i }
    } catch {}
  }
  return -1
}

function Find-CopyForTurn($Elements, $Turns) {
  if ($Turns.Count -eq 0) { return -1 }
  $queryIndex = $Turns[-1]
  $stop = Find-NextUserTurn $Elements $queryIndex
  return Find-CopyAfter $Elements $queryIndex $stop
}

function Get-ProxyHash($Elements, [int]$QueryIndex, [int]$CopyIndex) {
  $parts = @()
  for ($i = $QueryIndex + 1; $i -lt $CopyIndex; $i++) {
    try {
      if ($Elements[$i].Current.ControlType -eq [System.Windows.Automation.ControlType]::Text -and
          -not [string]::IsNullOrWhiteSpace($Elements[$i].Current.Name)) {
        $parts += $Elements[$i].Current.Name
      }
    } catch {}
  }
  $text = $parts -join "`n"
  $sha = [System.Security.Cryptography.SHA256]::Create()
  try {
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($text)
    $hash = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '').ToLowerInvariant()
  } finally { $sha.Dispose() }
  return [pscustomobject]@{ Length = $text.Length; Sha256 = $hash; Text = $text }
}

function Get-DocumentTail($Document) {
  try {
    $pattern = $Document.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern)
    return $pattern.DocumentRange.GetText(-1)
  } catch { return '' }
}

function Set-WindowForeground($Window) {
  $handle = [IntPtr]$Window.Current.NativeWindowHandle
  [CrChromeFocus]::ShowWindow($handle, 9) | Out-Null
  [CrChromeFocus]::SetForegroundWindow($handle) | Out-Null
  Start-Sleep -Milliseconds 700
  Assert-WindowForeground $Window
}

function Assert-WindowForeground($Window) {
  if ([long][ClaimRegistryWin32]::GetForegroundWindow() -ne [long]$Window.Current.NativeWindowHandle) {
    throw 'WINDOW_BINDING_LOST: the requested Chrome window is not foreground; no further keys will be sent'
  }
}

function Send-WindowKeys($Window, [string]$Keys) {
  Assert-WindowForeground $Window
  $shell = New-Object -ComObject WScript.Shell
  $shell.SendKeys($Keys)
  Assert-WindowForeground $Window
}

function Navigate-Window($Window, [string]$Url) {
  Set-WindowForeground $Window
  Send-WindowKeys $Window '^l'
  Start-Sleep -Milliseconds 500
  Send-WindowKeys $Window $Url
  Send-WindowKeys $Window '{ENTER}'
}

function Find-WindowByHandle([long]$WindowHandle) {
  $root = [System.Windows.Automation.AutomationElement]::RootElement
  $all = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
  foreach ($e in $all) {
    try {
      if ($e.Current.ClassName -eq 'Chrome_WidgetWin_1' -and $e.Current.NativeWindowHandle -eq $WindowHandle) { return $e }
    } catch {}
  }
  throw "Chrome window $WindowHandle is not available"
}

function Open-UrlInNewTab($Window, [string]$Url) {
  Set-WindowForeground $Window
  Send-WindowKeys $Window '^t'
  Start-Sleep -Milliseconds 700
  Send-WindowKeys $Window $Url
  Send-WindowKeys $Window '{ENTER}'
  Start-Sleep -Milliseconds 1500
  Assert-WindowForeground $Window
  return [long]$Window.Current.NativeWindowHandle
}

function Wait-Document([string]$TitleContains, [string]$NotebookTitle, [int]$Seconds = 60, [long]$WindowHandle = 0) {
  $deadline = (Get-Date).AddSeconds($Seconds)
  while ((Get-Date) -lt $deadline) {
    try {
      $window = Find-Window $TitleContains $WindowHandle
      $document = Find-Document $window $NotebookTitle
      return [pscustomobject]@{ Window = $window; Document = $document }
    } catch { Start-Sleep -Milliseconds 500 }
  }
  throw "timed out waiting for document '$NotebookTitle'"
}

function Get-ProfilePath([string]$Text) {
  $m = [regex]::Match($Text, '(?im)^Profile Path:\s*\r?\n?\s*([^\r\n]+)')
  if (-not $m.Success) { return '' }
  return $m.Groups[1].Value.Trim()
}

function Assert-ProfileText([string]$Text, [string]$ExpectedProfilePath) {
  $path = Get-ProfilePath $Text
  if (-not $path) { throw 'chrome://version did not expose Profile Path' }
  if (-not [IO.Path]::IsPathRooted($path) -or -not [IO.Path]::IsPathRooted($ExpectedProfilePath)) {
    throw 'PROFILE_PATH_MISMATCH: profile verification requires full absolute paths'
  }
  $actual = [IO.Path]::GetFullPath($path).TrimEnd('\')
  $expected = [IO.Path]::GetFullPath($ExpectedProfilePath).TrimEnd('\')
  if (-not [string]::Equals($actual, $expected, [StringComparison]::OrdinalIgnoreCase)) {
    throw "PROFILE_PATH_MISMATCH: bound Chrome window is not using expected profile path '$expected'"
  }
}

function Assert-Profile($Window, [string]$ExpectedProfilePath) {
  $originalHandle = [long]$Window.Current.NativeWindowHandle
  $versionHandle = Open-UrlInNewTab $Window 'chrome://version'
  try {
    $deadline = (Get-Date).AddSeconds(30)
    $text = ''
    while ((Get-Date) -lt $deadline) {
      try {
        $versionWin = Find-WindowByHandle $versionHandle
        if ($versionWin.Current.Name -notmatch '(?i)version') { throw 'chrome://version tab did not become active' }
        $docs = $versionWin.FindAll([System.Windows.Automation.TreeScope]::Descendants,
          [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Document))
        foreach ($doc in $docs) {
          $candidate = Get-DocumentTail $doc
          if ($candidate -match '(?i)Profile\s*Path') { $text = $candidate; break }
        }
        if ($text -match '(?i)Profile\s*Path') { break }
      } catch {}
      Start-Sleep -Milliseconds 500
    }
    Assert-ProfileText $text $ExpectedProfilePath
  } finally {
    try {
      $versionWin = Find-WindowByHandle $versionHandle
      if ($versionWin.Current.Name -match '(?i)version') { Close-ActiveTab $versionWin }
    } catch {}
    try { Set-WindowForeground (Find-WindowByHandle $originalHandle) } catch {}
  }
}

function Close-ActiveTab($Window) {
  Set-WindowForeground $Window
  Send-WindowKeys $Window '^w'
  Start-Sleep -Milliseconds 700
}

function Enable-Accessibility($Window, [long]$WindowHandle) {
  $deadline = (Get-Date).AddSeconds(60)
  $access = $null
  while ((Get-Date) -lt $deadline) {
    try { $access = Wait-Document 'Accessibility Internals' 'Accessibility Internals' 2 $WindowHandle; break } catch {}
  }
  if ($null -eq $access) { throw 'Accessibility Internals did not open' }
  $all = Get-DocumentElements $access.Document
  foreach ($name in @('Native accessibility API support', 'Web accessibility')) {
    $boxes = @()
    foreach ($e in $all) {
      try {
        if ($e.Current.ControlType -eq [System.Windows.Automation.ControlType]::CheckBox -and
            $e.Current.Name -like "*$name*") { $boxes += $e }
      } catch {}
    }
    if ($boxes.Count -eq 0) { throw "accessibility checkbox '$name' not found" }
    $toggle = $boxes[0].GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
    if ($toggle.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::On) { $toggle.Toggle() }
  }
}

function Ensure-Accessibility($Request) {
  $appWindow = Find-Window $Request.window_title
  $originalHandle = [long]$appWindow.Current.NativeWindowHandle
  # Enable Chrome's UIA tree first so chrome://version exposes its text consistently.
  $accessHandle = Open-UrlInNewTab $appWindow 'chrome://accessibility'
  try {
    $accessWindow = Find-WindowByHandle $accessHandle
    Enable-Accessibility $accessWindow $accessHandle
  } finally {
    try {
      $accessWindow = Find-WindowByHandle $accessHandle
      if ($accessWindow.Current.Name -match '(?i)Accessibility Internals') { Close-ActiveTab $accessWindow }
    } catch {}
    try { Set-WindowForeground (Find-WindowByHandle $originalHandle) } catch {}
  }
  Assert-Profile $appWindow $Request.profile_path
  $handle = Open-UrlInNewTab $appWindow $Request.notebook_url
  $found = Wait-Document $Request.window_title $Request.notebook_title 60 $handle
  return [pscustomobject]@{ Window = $found.Window; Document = $found.Document; WindowHandle = $handle }
}

function Test-ClipboardSafe {
  if ([System.Windows.Forms.Clipboard]::ContainsImage()) { return $false }
  if ([System.Windows.Forms.Clipboard]::ContainsFileDropList()) { return $false }
  if ([System.Windows.Forms.Clipboard]::ContainsAudio()) { return $false }
  return $true
}

function Assert-CaptureProvenance([string]$Proxy, [string]$Captured, [string]$Sentinel) {
  if ([string]::IsNullOrWhiteSpace($Captured) -or $Captured -eq $Sentinel) {
    throw 'response Copy control did not replace the clipboard sentinel'
  }
  $proxyWords = @([regex]::Matches($Proxy.ToLowerInvariant(), '[\p{L}\p{N}]{2,}') | ForEach-Object { $_.Value })
  $capturedWords = @([regex]::Matches($Captured.ToLowerInvariant(), '[\p{L}\p{N}]{2,}') | ForEach-Object { $_.Value })
  if ($proxyWords.Count -lt 20) { throw 'CAPTURE_CONTENT_MISMATCH: matched response is too short to verify' }
  $index = 0; $matched = 0
  foreach ($word in $capturedWords) {
    if ($index -lt $proxyWords.Count -and $word -eq $proxyWords[$index]) { $matched++; $index++ }
  }
  if ($matched -lt [Math]::Ceiling($proxyWords.Count * 0.9)) {
    throw 'CAPTURE_CONTENT_MISMATCH: clipboard text does not correspond to the matched response'
  }
}

function Invoke-CopyCapture($Elements, [int]$QueryIndex, [int]$CopyIndex, [string]$ExpectedHash) {
  $proxy = Get-ProxyHash $Elements $QueryIndex $CopyIndex
  if ($ExpectedHash -and $proxy.Sha256 -ne $ExpectedHash) { throw 'answer text changed between stability check and capture' }
  if (-not (Test-ClipboardSafe)) { throw 'CLIPBOARD_UNSAFE: non-text clipboard content would be overwritten' }
  $previous = $null
  $previous = [System.Windows.Forms.Clipboard]::GetText()
  $sentinel = 'CLAIM_REGISTRY_CLIPBOARD_SENTINEL:' + [guid]::NewGuid().ToString('N')
  [System.Windows.Forms.Clipboard]::SetText($sentinel)
  $sentinelSequence = [ClaimRegistryWin32]::GetClipboardSequenceNumber()
  $verifiedSequence = $null
  $text = ''
  $restoreSkipped = $false
  $result = $null
  try {
    $invoke = $Elements[$CopyIndex].GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
    $invoke.Invoke()
    $deadline = (Get-Date).AddSeconds(8)
    while ((Get-Date) -lt $deadline) {
      Start-Sleep -Milliseconds 250
      $sequence = [ClaimRegistryWin32]::GetClipboardSequenceNumber()
      try { $text = [System.Windows.Forms.Clipboard]::GetText() } catch { continue }
      if ($sequence -ne [ClaimRegistryWin32]::GetClipboardSequenceNumber()) { continue }
      if (-not [string]::IsNullOrWhiteSpace($text) -and $text -ne $sentinel) { break }
    }
    Assert-CaptureProvenance $proxy.Text $text $sentinel
    $verifiedSequence = $sequence
    $result = [pscustomobject]@{ Answer = $text; ClipboardRestoreSkipped = $false }
  } finally {
    try {
      $current = [System.Windows.Forms.Clipboard]::GetText()
      if ($current -eq $sentinel) {
        $restoreSkipped = -not [ClaimRegistryWin32]::RestoreTextIfUnchanged($sentinelSequence, $previous)
      } elseif ($null -ne $verifiedSequence -and $current -eq $text) {
        $restoreSkipped = -not [ClaimRegistryWin32]::RestoreTextIfUnchanged($verifiedSequence, $previous)
      } else {
        $restoreSkipped = $true
      }
    } catch { $restoreSkipped = $true }
  }
  if ($null -eq $result) { throw 'response Copy control did not produce a verified answer' }
  $result.ClipboardRestoreSkipped = $restoreSkipped
  return $result
}

function Invoke-Action($Request) {
  $handle = 0
  if ($Request.window_handle) { $handle = [long]$Request.window_handle }
  $window = Find-Window $Request.window_title $handle
  $document = Find-Document $window $Request.notebook_title
  switch ($Request.action) {
    'inspect' {
      $query = Find-QueryBox $document
      $submit = Find-Submit $document $query
      $value = $query.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
      $elements = Get-DocumentElements $document
      $turns = Find-UserTurns $elements $Request.query
      $copy = Find-CopyForTurn $elements $turns
      $tail = Get-DocumentTail $document
      return [pscustomobject]@{
        ok = $true; window_title = $window.Current.Name; notebook_title = $document.Current.Name
        query_value = $value; submit_enabled = $submit.Current.IsEnabled
        matching_turns = $turns.Count; copy_available = ($copy -ge 0)
        thinking = ($tail -match 'Thinking\.\.\.'); reading = ($tail -match 'Reading full chapters')
        reply_ready = ($tail -match 'Reply ready')
      }
    }
    'set_query' {
      $query = Find-QueryBox $document
      $pattern = $query.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
      $pattern.SetValue([string]$Request.query)
      Start-Sleep -Milliseconds 500
      $value = $query.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
      return [pscustomobject]@{
        ok = ((Norm $value) -eq (Norm $Request.query)); query_value = $value
        query_matches = ((Norm $value) -eq (Norm $Request.query))
      }
    }
    'submit' {
      $query = Find-QueryBox $document
      $value = $query.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
      if ((Norm $value) -ne (Norm $Request.query)) { throw 'query readback does not match the queued question' }
      $submit = Find-Submit $document $query
      if (-not $submit.Current.IsEnabled) { throw 'chat Submit button is disabled' }
      $submit.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
      return [pscustomobject]@{ ok = $true; submitted = $true }
    }
    'snapshot' {
      $elements = Get-DocumentElements $document
      $turns = Find-UserTurns $elements $Request.query
      $copy = Find-CopyForTurn $elements $turns
      $proxy = $null
      if ($copy -ge 0) { $proxy = Get-ProxyHash $elements $turns[-1] $copy }
      $tail = Get-DocumentTail $document
      return [pscustomobject]@{
        ok = $true; matching_turns = $turns.Count; copy_available = ($copy -ge 0)
        proxy_length = $(if ($proxy) { $proxy.Length } else { 0 })
        proxy_sha256 = $(if ($proxy) { $proxy.Sha256 } else { '' })
        thinking = ($tail -match 'Thinking\.\.\.'); reading = ($tail -match 'Reading full chapters')
        reply_ready = ($tail -match 'Reply ready')
      }
    }
    'capture' {
      $elements = Get-DocumentElements $document
      $turns = Find-UserTurns $elements $Request.query
      if ($turns.Count -le [int]$Request.baseline_matches) { throw 'submitted user turn is not visible yet' }
      $queryIndex = $turns[-1]
      $copy = Find-CopyForTurn $elements $turns
      if ($copy -lt 0) { throw 'response completion/copy control is not visible within this question boundary' }
      $captured = Invoke-CopyCapture $elements $queryIndex $copy ([string]$Request.expected_proxy_hash)
      $answer = [string]$captured.Answer
      return [pscustomobject]@{
        ok = $true; answer = $answer; answer_chars = $answer.Length
        query_seen_in_user_message = $true; matching_turns = $turns.Count
        clipboard_restore_skipped = [bool]$captured.ClipboardRestoreSkipped
      }
    }
    default { throw "unknown action '$($Request.action)'" }
  }
}

try {
  $request = Read-Request $RequestPath
  if ($request.action -eq 'self_test') {
    $textType = [System.Windows.Automation.ControlType]::Text
    $buttonType = [System.Windows.Automation.ControlType]::Button
    $defs = @(
      @{ Name = 'Question one'; Type = $textType; Class = 'md3-body-text' },
      @{ Name = 'Answer one'; Type = $textType; Class = 'message-text-content' },
      @{ Name = 'Copy model response to clipboard'; Type = $buttonType; Class = 'copy' },
      @{ Name = 'Question two'; Type = $textType; Class = 'md3-body-text' },
      @{ Name = 'Answer two'; Type = $textType; Class = 'message-text-content' },
      @{ Name = 'Copy model response to clipboard'; Type = $buttonType; Class = 'copy' }
    )
    $elements = @()
    foreach ($d in $defs) {
      $elements += [pscustomobject]@{ Current = [pscustomobject]@{
        ControlType = $d.Type; Name = $d.Name; ClassName = $d.Class } }
    }
    $copyOne = Find-CopyForTurn $elements @(0)
    $copyTwo = Find-CopyForTurn $elements @(3)
    $refusedCrossBoundary = Find-CopyAfter $elements 0 2
    $proxy = 'This is the matched response text with enough substantive content to verify capture provenance safely. It includes a second sentence so the ordered token coverage check has ample words to compare.'
    $sentinel = 'CLAIM_REGISTRY_CLIPBOARD_SENTINEL:test'
    $sentinelRejected = $false; try { Assert-CaptureProvenance $proxy $sentinel $sentinel } catch { $sentinelRejected = $true }
    $mismatchRejected = $false; try { Assert-CaptureProvenance $proxy 'Unrelated stale clipboard text from another application.' $sentinel } catch { $mismatchRejected = $true }
    $matchingAccepted = $false; $matchingError = ''
    try { Assert-CaptureProvenance $proxy ('## ' + $proxy) $sentinel; $matchingAccepted = $true } catch { $matchingError = $_.Exception.Message }
    $versionText = "Google Chrome`r`nProfile Path:`r`nC:\Users\test\AppData\Local\Google\Chrome\User Data\Profile 11`r`n"
    $profilePath = 'C:\Users\test\AppData\Local\Google\Chrome\User Data\Profile 11'
    $profileAccepted = $false; try { Assert-ProfileText $versionText $profilePath; $profileAccepted = $true } catch {}
    $profileMismatchRejected = $false; try { Assert-ProfileText $versionText ($profilePath + '0') } catch { $profileMismatchRejected = $true }
    $result = [pscustomobject]@{
      ok = ($copyOne -eq 2 -and $copyTwo -eq 5 -and $refusedCrossBoundary -eq -1 -and
            $sentinelRejected -and $mismatchRejected -and $matchingAccepted -and
            $profileAccepted -and $profileMismatchRejected)
      copy_one = $copyOne; copy_two = $copyTwo; refused_cross_boundary = $refusedCrossBoundary
      sentinel_rejected = $sentinelRejected; mismatch_rejected = $mismatchRejected
      matching_accepted = $matchingAccepted; matching_error = $matchingError
      profile_accepted = $profileAccepted; profile_mismatch_rejected = $profileMismatchRejected
    }
  } elseif ($request.action -eq 'ensure_accessibility') {
    $found = Ensure-Accessibility $request
    $result = [pscustomobject]@{
      ok = $true; window_title = $found.Window.Current.Name; notebook_title = $found.Document.Current.Name
      window_handle = $found.WindowHandle
    }
  } else {
    $result = Invoke-Action $request
  }
  $result | ConvertTo-Json -Depth 8 -Compress
  exit 0
} catch {
  [pscustomobject]@{ ok = $false; error = $_.Exception.Message;
    fatal = ($_.Exception.Message -match 'WINDOW_BINDING_LOST|PROFILE_PATH_MISMATCH') } | ConvertTo-Json -Depth 4 -Compress
  exit 2
}
