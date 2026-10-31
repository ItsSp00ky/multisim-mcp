$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$ascii = [Text.RegularExpressions.MatchEvaluator] { param($m) '\u{0:x4}' -f [int][char]$m.Value }
function Send($o) { $j = $o | ConvertTo-Json -Compress -Depth 6; [Console]::Out.WriteLine([regex]::Replace($j, '[^\x00-\x7f]', $ascii)); [Console]::Out.Flush() }
Add-Type -ReferencedAssemblies System.Drawing -TypeDefinition @'
using System; using System.Text; using System.Drawing; using System.Drawing.Imaging; using System.Collections.Generic; using System.Runtime.InteropServices;
public static class Win {
  delegate bool P(IntPtr h, IntPtr l);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
  [DllImport("user32")] static extern bool EnumWindows(P p, IntPtr l);
  [DllImport("user32")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32", CharSet=CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32")] static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32")] static extern bool PrintWindow(IntPtr h, IntPtr dc, uint f);
  [DllImport("user32")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
  [DllImport("user32")] static extern bool ScreenToClient(IntPtr h, ref POINT p);
  [DllImport("user32")] static extern IntPtr ChildWindowFromPointEx(IntPtr h, POINT p, uint f);
  [DllImport("user32", CharSet=CharSet.Auto)] static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, IntPtr l, uint f, uint ms, out IntPtr r);
  static List<IntPtr> Tops(uint pid) { var o = new List<IntPtr>(); EnumWindows((h, l) => { uint p; GetWindowThreadProcessId(h, out p); if (p == pid && IsWindowVisible(h)) o.Add(h); return true; }, IntPtr.Zero); return o; }
  public static string Title(IntPtr h) { var s = new StringBuilder(256); GetWindowText(h, s, 256); return s.ToString(); }
  static bool Responds(IntPtr h) { IntPtr r; return SendMessageTimeout(h, 0, IntPtr.Zero, IntPtr.Zero, 2, 3000, out r) != IntPtr.Zero; }
  public static string[] Titles(uint pid) { var o = new List<string>(); foreach (var h in Tops(pid)) { RECT r; GetWindowRect(h, out r); if (r.R - r.L >= 60) o.Add(Title(h)); } return o.ToArray(); }
  public static IntPtr Find(uint pid, string contains) { foreach (var h in Tops(pid)) if (Title(h).IndexOf(contains, StringComparison.OrdinalIgnoreCase) >= 0) return h; throw new Exception("No visible window with title containing " + contains); }
  public static void Key(IntPtr w, int vk) { PostMessage(w, 0x100, new IntPtr(vk), new IntPtr(1)); PostMessage(w, 0x101, new IntPtr(vk), new IntPtr(unchecked((int)0xC0000001))); }
  public static void Click(IntPtr top, int x, int y, bool twice) {
    var cur = top; RECT r; GetWindowRect(cur, out r);
    POINT scr; scr.X = r.L + x; scr.Y = r.T + y;
    for (int i = 0; i < 12; i++) { POINT c = scr; ScreenToClient(cur, ref c); var next = ChildWindowFromPointEx(cur, c, 1); if (next == IntPtr.Zero || next == cur) break; cur = next; }
    POINT t = scr; ScreenToClient(cur, ref t);
    var lp = new IntPtr(((t.Y & 0xFFFF) << 16) | (t.X & 0xFFFF));
    PostMessage(cur, 0x200, IntPtr.Zero, lp); PostMessage(cur, 0x201, new IntPtr(1), lp); PostMessage(cur, 0x202, IntPtr.Zero, lp);
    if (twice) { PostMessage(cur, 0x203, new IntPtr(1), lp); PostMessage(cur, 0x202, IntPtr.Zero, lp); }
  }
  public static void Shot(IntPtr h, string path) {
    if (!Responds(h)) throw new Exception("Window is not responding: " + Title(h));
    RECT q; GetWindowRect(h, out q); int w = q.R - q.L, t = q.B - q.T;
    using (var b = new Bitmap(w, t)) using (var g = Graphics.FromImage(b)) { var dc = g.GetHdc(); bool ok = PrintWindow(h, dc, 2); g.ReleaseHdc(dc); if (!ok) throw new Exception("PrintWindow failed"); b.Save(path, ImageFormat.Png); }
  }
}
'@
$exe = 'C:\Program Files (x86)\National Instruments\Circuit Design Suite 14.0\multisim.exe'
$script:pid_ = [uint32]0
function Dispatch($q) {
  switch ($q.op) {
    'launch' {
      if (@(Get-Process multisim -ErrorAction SilentlyContinue).Count) { throw 'Multisim is already open. Close it first: a file launch would join that window.' }
      [void](Start-Process $exe -ArgumentList ('"' + $q.path + '"') -PassThru)
      $w = [Diagnostics.Stopwatch]::StartNew()
      while ($w.Elapsed.TotalSeconds -lt 15 -and -not $script:pid_) { $n = @(Get-Process multisim -ErrorAction SilentlyContinue); if ($n.Count) { $script:pid_ = [uint32]$n[0].Id } else { [Threading.Thread]::Sleep(200) } }
      if (-not $script:pid_) { throw 'Multisim did not start' }
      $w.Restart()
      while ($w.Elapsed.TotalSeconds -lt 60) { try { [void][Win]::Find($script:pid_, $q.title); return @{ pid = $script:pid_ } } catch { [Threading.Thread]::Sleep(250) } }
      throw "Multisim started but no window titled $($q.title) appeared"
    }
    'titles' { return @{ titles = @([Win]::Titles($script:pid_)) } }
    'shot' { [Win]::Shot([Win]::Find($script:pid_, $q.title), $q.path); return @{ path = $q.path } }
    'key' { [Win]::Key([Win]::Find($script:pid_, $q.title), [int]$q.vk); return @{} }
    'click' { [Win]::Click([Win]::Find($script:pid_, $q.title), [int]$q.x, [int]$q.y, [bool]$q.twice); return @{} }
    'stop' { if ($script:pid_) { Stop-Process -Id $script:pid_ -Force -ErrorAction SilentlyContinue; $script:pid_ = [uint32]0 }; return @{} }
    default { throw "Unknown operation $($q.op)" }
  }
}
Send @{ hello = $PID }
try {
  while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $q = $line | ConvertFrom-Json
    if ($q.op -eq 'quit') { Send @{ id = $q.id; ok = $true; result = @{} }; break }
    try { Send @{ id = $q.id; ok = $true; result = (Dispatch $q) } }
    catch { Send @{ id = $q.id; ok = $false; error = $_.Exception.Message } }
  }
}
finally { if ($script:pid_) { Stop-Process -Id $script:pid_ -Force -ErrorAction SilentlyContinue } }
