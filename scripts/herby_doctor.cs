// HerbyDoctor.exe — local Windows GUI for the HERBY full self-test / debug.
//
// It is a thin, honest front-end for the Python diagnostics engine
// (`python -m app.bot.services.doctor`): it runs the doctor (health of the app
// server, database, local Ollama, Eitaa bridge, PV chat/downloader and core
// feature modules, plus the optional offline pytest suite) and streams the real
// output into a colour-coded console.  It never fakes a result: what you see is
// exactly what the engine reported.
//
// Build (no external packages, uses the built-in .NET Framework compiler):
//   %WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe /nologo /target:winexe ^
//     /codepage:65001 /optimize+ /out:HerbyDoctor.exe ^
//     /r:System.Windows.Forms.dll /r:System.Drawing.dll ^
//     /r:System.Web.Extensions.dll scripts\herby_doctor.cs
//   (or run: scripts\build_doctor.cmd)
//
// Modes:
//   HerbyDoctor.exe                          -> open the GUI panel
//   HerbyDoctor.exe --run [--tests] [--offline] [--root <dir>] [--out <dir>]
//                                            -> run the doctor and exit (headless)
//   HerbyDoctor.exe --version                -> print version and exit
//   HerbyDoctor.exe --help                   -> print usage and exit

using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Text;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace HerbyDoctor
{
    internal static class Theme
    {
        public static readonly Color Bg      = Rgb(6, 10, 26);
        public static readonly Color Card    = Rgb(16, 23, 58);
        public static readonly Color Console = Rgb(8, 12, 30);
        public static readonly Color Text    = Rgb(233, 237, 255);
        public static readonly Color Muted   = Rgb(151, 163, 201);
        public static readonly Color Primary = Rgb(124, 108, 255);
        public static readonly Color Accent  = Rgb(34, 211, 238);
        public static readonly Color Success = Rgb(52, 211, 153);
        public static readonly Color Danger  = Rgb(251, 113, 133);
        public static readonly Color Warn    = Rgb(251, 191, 36);
        public static readonly Color Info    = Rgb(96, 165, 250);

        public static readonly string Family;
        public static readonly Font Base, Small, Bold, H1, H2, Mono;

        static Theme()
        {
            Family = ResolveFamily("Vazirmatn", "Segoe UI", "Tahoma");
            Base  = new Font(Family, 10f,   FontStyle.Regular, GraphicsUnit.Point);
            Small = new Font(Family, 8.5f,  FontStyle.Regular, GraphicsUnit.Point);
            Bold  = new Font(Family, 10f,   FontStyle.Bold,    GraphicsUnit.Point);
            H1    = new Font(Family, 16f,   FontStyle.Bold,    GraphicsUnit.Point);
            H2    = new Font(Family, 11f,   FontStyle.Bold,    GraphicsUnit.Point);
            Mono  = new Font("Consolas", 9.5f, FontStyle.Regular, GraphicsUnit.Point);
        }

        private static string ResolveFamily(params string[] names)
        {
            try
            {
                var have = new System.Collections.Generic.HashSet<string>(StringComparer.OrdinalIgnoreCase);
                using (var col = new InstalledFontCollection())
                    foreach (FontFamily f in col.Families) have.Add(f.Name);
                foreach (string n in names) if (have.Contains(n)) return n;
            }
            catch { }
            return "Segoe UI";
        }

        public static Color Rgb(int r, int g, int b) { return Color.FromArgb(255, r, g, b); }
    }

    internal static class Locator
    {
        public static string Root()
        {
            try { return AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\'); }
            catch { return Directory.GetCurrentDirectory(); }
        }

        public static string Python(string root)
        {
            string venv = Path.Combine(root, ".venv", "Scripts", "python.exe");
            if (File.Exists(venv)) return venv;
            return "python";
        }
    }

    internal sealed class DoctorForm : Form
    {
        private readonly string _root;
        private readonly RichTextBox _log;
        private readonly Button _full, _quick, _offline, _open, _copy, _clear;
        private readonly CheckBox _offlineToggle;
        private readonly ProgressBar _bar;
        private readonly Label _status;

        public DoctorForm()
        {
            _root = FindRoot();
            Text = "دکتر هربی — تست و دیباگ کامل (HERBY Doctor)";
            StartPosition = FormStartPosition.CenterScreen;
            MinimumSize = new Size(820, 560);
            Size = new Size(940, 660);
            BackColor = Theme.Bg;
            ForeColor = Theme.Text;
            Font = Theme.Base;
            RightToLeft = RightToLeft.Yes;
            RightToLeftLayout = true;

            var header = new Panel { Dock = DockStyle.Top, Height = 74, BackColor = Theme.Card };
            var title = new Label
            {
                Text = "🧪  دکتر هربی — تست و دیباگ کامل",
                Font = Theme.H1,
                ForeColor = Theme.Text,
                AutoSize = true,
                Location = new Point(20, 14),
            };
            var sub = new Label
            {
                Text = "سلامت سرور، دیتابیس، Ollama و پل + بررسی قابلیت‌ها + اجرای اختیاری تست‌ها",
                Font = Theme.Small,
                ForeColor = Theme.Muted,
                AutoSize = true,
                Location = new Point(22, 46),
                Anchor = AnchorStyles.Top | AnchorStyles.Right,
            };
            header.Controls.Add(title);
            header.Controls.Add(sub);

            var bar = new Panel { Dock = DockStyle.Top, Height = 58, BackColor = Theme.Bg, Padding = new Padding(16, 10, 16, 8) };
            _full = MakeButton("🚀 تست کامل (سلامت + قابلیت‌ها + تست‌ها)", Theme.Primary, 300);
            _quick = MakeButton("⚡ تست سریع (بدون pytest)", Theme.Accent, 220);
            _open = MakeButton("📂 پوشهٔ گزارش‌ها", Theme.Rgb(40, 52, 110), 160);
            _copy = MakeButton("📋 کپی", Theme.Rgb(40, 52, 110), 90);
            _clear = MakeButton("🧹 پاک کردن", Theme.Rgb(40, 52, 110), 110);
            _offline = MakeButton("🔌 آفلاین", Theme.Rgb(40, 52, 110), 100);
            _offlineToggle = new CheckBox
            {
                Text = "حالت آفلاین",
                ForeColor = Theme.Muted,
                AutoSize = true,
                Font = Theme.Small,
                Location = new Point(-100, 22),
                Anchor = AnchorStyles.Top | AnchorStyles.Left,
            };

            int x = 16;
            foreach (var b in new[] { _full, _quick, _offline, _open, _copy, _clear })
            {
                b.Left = x;
                b.Top = 12;
                bar.Controls.Add(b);
                x += b.Width + 8;
            }
            bar.Controls.Add(_offlineToggle);
            _offlineToggle.Top = 18;

            _full.Click += (s, e) => RunDoctor(false);
            _quick.Click += (s, e) => RunDoctor(false, offlineOnly: true);
            _offline.Click += (s, e) =>
            {
                _offlineToggle.Checked = !_offlineToggle.Checked;
                AppendLine(_offlineToggle.Checked
                    ? "🔌 حالت آفلاین روشن شد: پروب‌های شبکهٔ محلی (سرور/Ollama) رد می‌شوند."
                    : "🌐 حالت آفلاین خاموش شد: سرور و Ollama بررسی می‌شوند.", Theme.Info);
            };
            _open.Click += (s, e) => OpenReports();
            _copy.Click += (s, e) =>
            {
                try { if (_log.TextLength > 0) Clipboard.SetText(_log.Text); } catch { }
            };
            _clear.Click += (s, e) => _log.Clear();

            var mid = new Panel { Dock = DockStyle.Top, Height = 34, BackColor = Theme.Bg, Padding = new Padding(18, 0, 18, 0) };
            _bar = new ProgressBar { Style = ProgressBarStyle.Marquee, MarqueeAnimationSpeed = 0, Dock = DockStyle.Left, Width = 180, Height = 14, Top = 10 };
            _status = new Label { Text = "آماده.", ForeColor = Theme.Muted, AutoSize = true, Location = new Point(210, 8), Font = Theme.Small };
            mid.Controls.Add(_status);
            mid.Controls.Add(_bar);

            _log = new RichTextBox
            {
                Dock = DockStyle.Fill,
                BackColor = Theme.Console,
                ForeColor = Theme.Text,
                Font = Theme.Mono,
                ReadOnly = true,
                BorderStyle = BorderStyle.None,
                WordWrap = false,
                ScrollBars = RichTextBoxScrollBars.Both,
                RightToLeft = RightToLeft.No,
                DetectUrls = false,
            };

            var logHost = new Panel { Dock = DockStyle.Fill, Padding = new Padding(14, 8, 14, 14), BackColor = Theme.Bg };
            logHost.Controls.Add(_log);

            Controls.Add(logHost);
            Controls.Add(mid);
            Controls.Add(bar);
            Controls.Add(header);

            AppendLine("به دکتر هربی خوش آمدید.", Theme.Accent);
            AppendLine("«تست سریع» سلامت سرور، دیتابیس، Ollama، پل و قابلیت‌ها را می‌سنجد.", Theme.Muted);
            AppendLine("«تست کامل» علاوه بر آن، مجموعهٔ تست‌های آفلاین pytest را هم اجرا می‌کند.", Theme.Muted);
            AppendLine(" هیچ نتیجه‌ای ساختگی نیست؛ هر خروجی واقعی است.", Theme.Muted);
            AppendLine("ریشهٔ پروژه: " + _root, Theme.Muted);
        }

        private static Button MakeButton(string text, Color back, int width)
        {
            return new Button
            {
                Text = text,
                Width = width,
                Height = 34,
                FlatStyle = FlatStyle.Flat,
                BackColor = back,
                ForeColor = Color.White,
                Font = Theme.Bold,
                Cursor = Cursors.Hand,
                TextAlign = ContentAlignment.MiddleCenter,
            };
        }

        private static string FindRoot()
        {
            string dir = Locator.Root();
            // The exe sits at the repo root; walk up until run_herby.py/.venv is found.
            var probe = new DirectoryInfo(dir);
            for (int i = 0; i < 3 && probe != null; i++)
            {
                if (File.Exists(Path.Combine(probe.FullName, "run_herby.py")) ||
                    Directory.Exists(Path.Combine(probe.FullName, ".venv")))
                    return probe.FullName;
                probe = probe.Parent;
            }
            return dir;
        }

        private void SetBusy(bool busy, string status)
        {
            _bar.MarqueeAnimationSpeed = busy ? 40 : 0;
            _status.Text = status;
            foreach (var c in new Control[] { _full, _quick, _offline, _open, _copy, _clear }) c.Enabled = !busy;
        }

        private void AppendLine(string text, Color color)
        {
            if (_log.InvokeRequired) { _log.BeginInvoke(new Action(() => AppendLine(text, color))); return; }
            _log.SelectionStart = _log.TextLength;
            _log.SelectionLength = 0;
            _log.SelectionColor = color;
            _log.AppendText(text + Environment.NewLine);
            _log.SelectionColor = _log.ForeColor;
            _log.ScrollToCaret();
        }

        private void OpenReports()
        {
            try
            {
                string logs = Path.Combine(_root, "logs");
                Directory.CreateDirectory(logs);
                Process.Start(new ProcessStartInfo { FileName = logs, UseShellExecute = true });
            }
            catch (Exception ex) { AppendLine("باز کردن پوشهٔ گزارش‌ها ناموفق بود: " + ex.Message, Theme.Danger); }
        }

        private void RunDoctor(bool _unused, bool offlineOnly = false)
        {
            bool full = !offlineOnly;
            bool offline = _offlineToggle.Checked;
            string python = Locator.Python(_root);
            var args = new StringBuilder("-X utf8 -m app.bot.services.doctor --no-write");
            if (full) args.Append(" --tests");
            if (offline) args.Append(" --offline");

            SetBusy(true, full ? "در حال اجرای تست کامل… (ممکن است چند دقیقه طول بکشد)" : "در حال اجرای تست سریع…");
            AppendLine("", Theme.Text);
            AppendLine("────── " + (full ? "تست کامل" : "تست سریع") + (offline ? " (آفلاین)" : "") + " ──────", Theme.Accent);
            AppendLine(python + " " + args, Theme.Muted);

            Task.Run(() =>
            {
                try
                {
                    var psi = new ProcessStartInfo
                    {
                        FileName = python,
                        Arguments = args.ToString(),
                        WorkingDirectory = _root,
                        UseShellExecute = false,
                        RedirectStandardOutput = true,
                        RedirectStandardError = true,
                        CreateNoWindow = true,
                        StandardOutputEncoding = Encoding.UTF8,
                        StandardErrorEncoding = Encoding.UTF8,
                    };
                    using (var proc = new Process { StartInfo = psi, EnableRaisingEvents = true })
                    {
                        proc.OutputDataReceived += (s, e) => { if (e.Data != null) AppendLine(e.Data, ColorFor(e.Data)); };
                        proc.ErrorDataReceived += (s, e) => { if (e.Data != null) AppendLine(e.Data, Theme.Danger); };
                        proc.Start();
                        proc.BeginOutputReadLine();
                        proc.BeginErrorReadLine();
                        proc.WaitForExit();
                        int code = proc.ExitCode;
                        BeginInvoke(new Action(() =>
                        {
                            SetBusy(false, code == 0 ? "تست تمام شد (سالم/هشدار)." : "تست تمام شد (خطا دیده شد).");
                            AppendLine(code == 0 ? "✔ پایان — کد خروج 0" : "✖ پایان — کد خروج " + code,
                                code == 0 ? Theme.Success : Theme.Danger);
                        }));
                    }
                }
                catch (Exception ex)
                {
                    BeginInvoke(new Action(() =>
                    {
                        SetBusy(false, "اجرا ناموفق بود.");
                        AppendLine("اجرای دکتر ناموفق بود: " + ex.Message, Theme.Danger);
                        AppendLine("مطمئن شو پایتون پروژه (.venv) نصب است.", Theme.Muted);
                    }));
                }
            });
        }

        private static Color ColorFor(string line)
        {
            if (line.Contains("✅") || line.Contains("سالم")) return Theme.Success;
            if (line.Contains("❌") || line.Contains("خطا")) return Theme.Danger;
            if (line.Contains("⚠️") || line.Contains("هشدار")) return Theme.Warn;
            if (line.Contains("⏭️")) return Theme.Muted;
            if (line.StartsWith("===") || line.StartsWith("─")) return Theme.Accent;
            return Theme.Text;
        }
    }

    internal static class Program
    {
        public const string Version = "1.0.0";

        [STAThread]
        private static int Main(string[] args)
        {
            foreach (string a in args)
            {
                if (a == "--version")
                {
                    Console.WriteLine("HerbyDoctor " + Version);
                    return 0;
                }
                if (a == "--help" || a == "-h")
                {
                    PrintHelp();
                    return 0;
                }
            }
            if (Array.IndexOf(args, "--run") >= 0)
                return RunHeadless(args);

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new DoctorForm());
            return 0;
        }

        private static void PrintHelp()
        {
            Console.WriteLine("HerbyDoctor " + Version + " — تست و دیباگ کامل هربی");
            Console.WriteLine("  HerbyDoctor.exe                          باز کردن پنل گرافیکی");
            Console.WriteLine("  HerbyDoctor.exe --run [--tests] [--offline] [--root <dir>] [--out <dir>]");
            Console.WriteLine("  HerbyDoctor.exe --version");
            Console.WriteLine("  HerbyDoctor.exe --help");
        }

        private static int RunHeadless(string[] args)
        {
            string root = ArgValue(args, "--root") ?? Locator.Root();
            bool tests = Array.IndexOf(args, "--tests") >= 0;
            bool offline = Array.IndexOf(args, "--offline") >= 0;
            string python = Locator.Python(root);

            var sb = new StringBuilder("-X utf8 -m app.bot.services.doctor");
            if (tests) sb.Append(" --tests");
            if (offline) sb.Append(" --offline");
            string outDir = ArgValue(args, "--out");
            if (outDir != null) sb.Append(" --out \"" + outDir + "\"");

            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = python,
                    Arguments = sb.ToString(),
                    WorkingDirectory = root,
                    UseShellExecute = false,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    StandardOutputEncoding = Encoding.UTF8,
                    StandardErrorEncoding = Encoding.UTF8,
                };
                using (var proc = Process.Start(psi))
                {
                    string outText = proc.StandardOutput.ReadToEnd();
                    string errText = proc.StandardError.ReadToEnd();
                    proc.WaitForExit();
                    Console.Write(outText);
                    if (!string.IsNullOrEmpty(errText)) Console.Error.Write(errText);
                    return proc.ExitCode;
                }
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine("اجرای دکتر ناموفق بود: " + ex.Message);
                return 2;
            }
        }

        private static string ArgValue(string[] args, string name)
        {
            for (int i = 0; i < args.Length - 1; i++)
                if (args[i] == name) return args[i + 1];
            return null;
        }
    }
}
