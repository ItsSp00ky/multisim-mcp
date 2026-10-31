$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$inv = [Globalization.CultureInfo]::InvariantCulture
$ascii = [Text.RegularExpressions.MatchEvaluator] { param($m) '\u{0:x4}' -f [int][char]$m.Value }
function Send($o) { $j = $o | ConvertTo-Json -Compress -Depth 6; [Console]::Out.WriteLine([regex]::Replace($j, '[^\x00-\x7f]', $ascii)); [Console]::Out.Flush() }
function Num($x) { ([double]$x).ToString('R', $inv) }
function Names($x) { if ($null -eq $x) { return @() }; return @($x | ForEach-Object { "$_" }) }
function Wait-State($c, $target, $secs) { $w = [Diagnostics.Stopwatch]::StartNew(); while ($w.Elapsed.TotalSeconds -lt $secs) { if ($c.SimulationState -eq $target) { return $true }; [Threading.Thread]::Sleep(100) }; return $false }
function Wait-Ready($c, $name, $secs) { $w = [Diagnostics.Stopwatch]::StartNew(); while ($w.Elapsed.TotalSeconds -lt $secs) { if ($c.OutputReady($name)) { return $true }; [Threading.Thread]::Sleep(100) }; return $false }
function Safe($name) { $name -replace '[^A-Za-z0-9]+', '_' }

function Save-Data($c, $name, $dir, $tag, $cols, $limit = 0) {
  $d = $null; $m = 0
  $c.GetOutputData($name, [ref]$d, [ref]$m)
  if ($null -eq $d) { throw "No data returned for $name" }
  $n = $d.GetLength(1)
  # Multisim returns a few rows past the request, and they hold junk.
  if ($limit -gt 0 -and $n -gt $limit) { $n = $limit }
  $sb = New-Object Text.StringBuilder
  for ($i = 0; $i -lt $n; $i++) {
    if ($cols -eq 3) { [void]$sb.Append((Num $d[0, $i])).Append(',').Append((Num $d[1, $i])).Append(',').AppendLine((Num $d[2, $i])) }
    else { [void]$sb.Append((Num $d[0, $i])).Append(',').AppendLine((Num $d[1, $i])) }
  }
  $path = Join-Path $dir ($tag + '_' + (Safe $name) + '.csv')
  [IO.File]::WriteAllText($path, $sb.ToString())
  return @{ output = $name; csv = $path; points = $n }
}

function Dispatch($q) {
  switch ($q.op) {
    'connect' {
      $script:app = New-Object -ComObject MultisimInterface.MultisimApp
      $script:app.Connect()
      $kids = @(Get-CimInstance Win32_Process -Filter "Name='multisim.exe' AND ParentProcessId=$PID" | ForEach-Object { [int]$_.ProcessId })
      return @{ version = "$($script:app.VersionInfo)"; multisim_pids = $kids }
    }
    'new_file' { $script:c = $script:app.NewFile(); return @{ name = "$($script:c.CircuitName)" } }
    'open' { $script:c = $script:app.OpenFile($q.path); return @{ name = "$($script:c.CircuitName)" } }
    'components' { return @{ components = Names $script:c.EnumComponents(0) } }
    'outputs' { return @{ outputs = Names $script:c.EnumOutputs([int]$q.type) } }
    'get_rlc' { return @{ value = [double]$script:c.RLCValue($q.name) } }
    'image' { return @{ path = "$($script:c.GetCircuitImage(0, $q.path))" } }
    'netlist' { return @{ path = "$($script:c.ReportNetlist($true, 0, $q.path))" } }
    'save_as' { return @{ path = "$($script:c.SaveAs($q.path))" } }
    'transient' {
      $outs = Names $script:c.EnumOutputs(1)
      if ($q.outputs) { $outs = Names $q.outputs }
      if ($outs.Count -eq 0) { throw 'This circuit has no voltage probes. Use prepare_copy to add probes first.' }
      foreach ($o in $outs) { $script:c.SetOutputRequest($o, 2, [double]$q.rate, [int]$q.samples, $false) }
      $w = [Diagnostics.Stopwatch]::StartNew()
      $script:c.RunSimulation((([double]$q.samples / [double]$q.rate) + 0.02), $false)
      if (-not (Wait-State $script:c 0 ([double]$q.wait))) { $script:c.StopSimulation(); throw "Simulation did not finish within $($q.wait) s" }
      $files = @(foreach ($o in $outs) { Save-Data $script:c $o $q.dir 'tran' 2 ([int]$q.samples) })
      return @{ files = $files; wall_seconds = $w.Elapsed.TotalSeconds }
    }
    'ac' {
      $outs = Names $script:c.EnumOutputs(1)
      if ($q.outputs) { $outs = Names $q.outputs }
      if ($outs.Count -eq 0) { throw 'This circuit has no voltage probes. Use prepare_copy to add probes first.' }
      $script:c.DoACSweep([int]$q.sweep, [int]$q.points, [double]$q.fstart, [double]$q.fstop, [string[]]$outs)
      foreach ($o in $outs) { if (-not (Wait-Ready $script:c $o ([double]$q.wait))) { throw "AC data for $o was not ready within $($q.wait) s" } }
      return @{ files = @(foreach ($o in $outs) { Save-Data $script:c $o $q.dir 'ac' 3 }) }
    }
    'dc' {
      $outs = Names $script:c.EnumOutputs(1)
      if ($q.outputs) { $outs = Names $q.outputs }
      if ($outs.Count -eq 0) { throw 'This circuit has no voltage probes. Use prepare_copy to add probes first.' }
      $script:c.DoDCOperatingPoint([string[]]$outs)
      $vals = @{}
      foreach ($o in $outs) {
        if (-not (Wait-Ready $script:c $o ([double]$q.wait))) { throw "DC data for $o was not ready within $($q.wait) s" }
        $d = $null; $m = 0; $script:c.GetOutputData($o, [ref]$d, [ref]$m); $vals[$o] = [double]$d[1, 0]
      }
      return @{ values = $vals }
    }
    default { throw "Unknown operation $($q.op)" }
  }
}

$script:app = $null; $script:c = $null
Send @{ hello = $PID }
try {
  while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $q = $line | ConvertFrom-Json
    if ($q.op -eq 'quit') { Send @{ id = $q.id; ok = $true; result = @{} }; break }
    try { Send @{ id = $q.id; ok = $true; result = (Dispatch $q) } }
    catch {
      $detail = ''
      try { if ($script:c) { $detail = "$($script:c.LastErrorMessage)" } elseif ($script:app) { $detail = "$($script:app.LastErrorMessage)" } } catch {}
      Send @{ id = $q.id; ok = $false; error = $_.Exception.Message; detail = $detail }
    }
  }
}
finally { if ($script:app) { try { $script:app.Disconnect() } catch {} } }
