// HerbyControl.exe — local Windows control panel for Herby (H.E.R.B.I.E).
//
// Redesigned 2026-12-28: dark "glass + glow" theme matching the web dashboard
// (palette: primary #7c6cff, accent #22d3ee, background #060a1a), animated
// status orbs, vector icons, a styled colour-coded operations console and a
// richer read-only self-test. No new dependencies: it uses only the built-in
// .NET Framework compiler and System.Windows.Forms / System.Drawing.
//
// Build (no external packages, uses the built-in .NET Framework compiler):
//   %WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe /nologo /target:winexe ^
//     /codepage:65001 /out:HerbyControl.exe ^
//     /r:System.Windows.Forms.dll /r:System.Drawing.dll ^
//     /r:System.Management.dll /r:System.Web.Extensions.dll scripts\herby_control.cs
//   (or just run: scripts\build_control.cmd)
//
// Modes:
//   HerbyControl.exe                 -> open the control panel
//   HerbyControl.exe --selftest      -> read-only checks, writes logs\herby_control_selftest.{txt,json}
//   HerbyControl.exe --selftest --offline   -> no network probes (filesystem/env only)
//        extra: --root <dir>  override project root
//               --out <dir>   where to write the self-test files
//   HerbyControl.exe --version       -> print version and exit
//   HerbyControl.exe --help          -> print usage and exit
//
// Controls:
//   Start   : starts run_herby.py (watchdog + uvicorn) and the Eitaa bridge if needed
//   Stop    : stops the Eitaa bridge via app helper and kills Herby python processes
//   Test    : GET /health, GET Ollama /api/tags and checks bridge state/PID
//   Reload  : stop + start; Test can auto-reload when the server/bridge is unhealthy

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Text;
using System.IO;
using System.Linq;
using System.Management;
using System.Net;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace HerbyControl
{
    // =====================================================================
    //  Palette + fonts (mirrors web/css/herbie.css)
    // =====================================================================
    internal static class Theme
    {
        public static readonly Color Bg        = Rgb(6, 10, 26);
        public static readonly Color Bg2       = Rgb(10, 16, 48);
        public static readonly Color Card      = Rgb(16, 23, 58);
        public static readonly Color CardTop   = Rgb(26, 34, 80);
        public static readonly Color Console   = Rgb(8, 12, 30);
        public static readonly Color Text      = Rgb(233, 237, 255);
        public static readonly Color Muted     = Rgb(151, 163, 201);
        public static readonly Color Muted2    = Rgb(107, 118, 153);
        public static readonly Color Primary   = Rgb(124, 108, 255);
        public static readonly Color PrimaryDk = Rgb(91, 72, 240);
        public static readonly Color Accent    = Rgb(34, 211, 238);
        public static readonly Color Accent2   = Rgb(244, 113, 181);
        public static readonly Color Success   = Rgb(52, 211, 153);
        public static readonly Color Danger    = Rgb(251, 113, 133);
        public static readonly Color Warn      = Rgb(251, 191, 36);
        public static readonly Color Info      = Rgb(96, 165, 250);

        public static readonly string Family;
        public static readonly Font Base;
        public static readonly Font Small;
        public static readonly Font Bold;
        public static readonly Font H1;
        public static readonly Font H2;
        public static readonly Font Mono;
        public static readonly Font MonoBold;

        static Theme()
        {
            Family = ResolveFamily("Vazirmatn", "Segoe UI", "Tahoma");
            Base     = new Font(Family, 10f,   FontStyle.Regular, GraphicsUnit.Point);
            Small    = new Font(Family, 8.5f,  FontStyle.Regular, GraphicsUnit.Point);
            Bold     = new Font(Family, 10f,   FontStyle.Bold,    GraphicsUnit.Point);
            H1       = new Font(Family, 17f,   FontStyle.Bold,    GraphicsUnit.Point);
            H2       = new Font(Family, 11.5f, FontStyle.Bold,    GraphicsUnit.Point);
            Mono     = new Font("Consolas", 9.5f, FontStyle.Regular, GraphicsUnit.Point);
            MonoBold = new Font("Consolas", 9.5f, FontStyle.Bold,    GraphicsUnit.Point);
        }

        private static string ResolveFamily(params string[] names)
        {
            try
            {
                var have = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                using (var col = new InstalledFontCollection())
                    foreach (FontFamily f in col.Families) have.Add(f.Name);
                foreach (string n in names) if (have.Contains(n)) return n;
            }
            catch { }
            return "Segoe UI";
        }

        public static Color Rgb(int r, int g, int b) { return Color.FromArgb(255, r, g, b); }
    }

    // Animation phase shared by all animated controls (driven by the form timer).
    internal static class Anim
    {
        public static double Phase;
        public static void Advance() { Phase += 0.06; if (Phase > 1e6) Phase = 0; }
    }

    internal interface IAnimatable { void Advance(); }

    // =====================================================================
    //  Drawing helpers
    // =====================================================================
    internal static class Gx
    {
        public static GraphicsPath Rounded(Rectangle r, int radius)
        {
            var p = new GraphicsPath();
            int d = Math.Min(radius * 2, Math.Min(r.Width, r.Height));
            if (d <= 1) { p.AddRectangle(r); return p; }
            p.AddArc(r.X, r.Y, d, d, 180, 90);
            p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }

        public static void Fill(Graphics g, Rectangle r, int radius, Color c)
        {
            using (var p = Rounded(r, radius))
            using (var b = new SolidBrush(c)) g.FillPath(b, p);
        }

        public static void FillGrad(Graphics g, Rectangle r, int radius, Color c1, Color c2, LinearGradientMode mode)
        {
            using (var p = Rounded(r, radius))
            using (var b = new LinearGradientBrush(r, c1, c2, mode)) g.FillPath(b, p);
        }

        public static void FillGradAngle(Graphics g, Rectangle r, int radius, Color c1, Color c2, float angle)
        {
            using (var p = Rounded(r, radius))
            using (var b = new LinearGradientBrush(r, c1, c2, angle)) g.FillPath(b, p);
        }

        public static void Stroke(Graphics g, Rectangle r, int radius, Color c, float w)
        {
            using (var p = Rounded(r, radius))
            using (var pen = new Pen(c, w)) { pen.Alignment = PenAlignment.Inset; g.DrawPath(pen, p); }
        }

        public static void Shadow(Graphics g, Rectangle r, int radius, int spread, int alpha)
        {
            for (int i = spread; i >= 1; i--)
            {
                int a = (int)(alpha * (1.0 - (double)i / (spread + 1.0)));
                if (a <= 0) continue;
                var rr = new Rectangle(r.X - i, r.Y + i, r.Width + i * 2, r.Height + i * 2);
                Fill(g, rr, radius + i, Color.FromArgb(a, 2, 6, 23));
            }
        }

        public static Color Mix(Color a, Color b, double t)
        {
            if (t < 0) t = 0; if (t > 1) t = 1;
            return Color.FromArgb(
                (int)(a.A + (b.A - a.A) * t),
                (int)(a.R + (b.R - a.R) * t),
                (int)(a.G + (b.G - a.G) * t),
                (int)(a.B + (b.B - a.B) * t));
        }

        public static Color Light(Color c, double t) { return Mix(c, Color.White, t); }
        public static Color Dark(Color c, double t)  { return Mix(c, Color.Black, t); }
        public static Color A(Color c, int alpha)    { return Color.FromArgb(alpha, c.R, c.G, c.B); }

        public static void Str(Graphics g, string s, Font f, Color c, Rectangle r, TextFormatFlags flags)
        {
            TextRenderer.DrawText(g, s == null ? "" : s, f, r, c, flags);
        }

        // A diagonal "sheen" highlight across the top of a rounded shape.
        public static void Sheen(Graphics g, Rectangle r, int radius)
        {
            using (var p = Rounded(r, radius))
            {
                var st = g.Save();
                g.SetClip(p);
                var hr = new Rectangle(r.X, r.Y, r.Width, Math.Max(6, r.Height / 2));
                using (var b = new LinearGradientBrush(hr, Color.FromArgb(48, 255, 255, 255), Color.FromArgb(0, 255, 255, 255), LinearGradientMode.Vertical))
                    g.FillRectangle(b, hr);
                g.Restore(st);
            }
        }
    }

    internal enum Ico { None, Play, Stop, Reload, Check, Dashboard, Trash, Copy, Save }

    internal static class Icons
    {
        public static void Draw(Graphics g, Rectangle b, Ico icon, Color c)
        {
            if (icon == Ico.None) return;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            float s = Math.Min(b.Width, b.Height);
            float cx = b.X + b.Width / 2f, cy = b.Y + b.Height / 2f;
            float r = s / 2f;
            using (var pen = new Pen(c, Math.Max(2f, s / 9f)))
            {
                pen.StartCap = LineCap.Round;
                pen.EndCap = LineCap.Round;
                pen.LineJoin = LineJoin.Round;
                using (var br = new SolidBrush(c))
                {
                    switch (icon)
                    {
                        case Ico.Play:
                            {
                                var pts = new PointF[] {
                                    new PointF(cx - r * 0.45f, cy - r * 0.72f),
                                    new PointF(cx + r * 0.72f, cy),
                                    new PointF(cx - r * 0.45f, cy + r * 0.72f) };
                                g.FillPolygon(br, pts);
                                break;
                            }
                        case Ico.Stop:
                            {
                                float h = r * 0.72f;
                                using (var p = Gx.Rounded(new Rectangle((int)(cx - h), (int)(cy - h), (int)(h * 2), (int)(h * 2)), 3))
                                    g.FillPath(br, p);
                                break;
                            }
                        case Ico.Check:
                            {
                                g.DrawLines(pen, new PointF[] {
                                    new PointF(cx - r * 0.7f, cy + r * 0.05f),
                                    new PointF(cx - r * 0.15f, cy + r * 0.6f),
                                    new PointF(cx + r * 0.75f, cy - r * 0.6f) });
                                break;
                            }
                        case Ico.Reload:
                            {
                                g.DrawArc(pen, cx - r * 0.72f, cy - r * 0.72f, r * 1.44f, r * 1.44f, 40, 280);
                                var t = new PointF(cx + r * 0.72f * (float)Math.Cos(-40 * Math.PI / 180.0),
                                                   cy + r * 0.72f * (float)Math.Sin(-40 * Math.PI / 180.0));
                                g.FillPolygon(br, new PointF[] {
                                    new PointF(t.X + r*0.1f, t.Y - r*0.55f),
                                    new PointF(t.X + r*0.62f, t.Y + r*0.12f),
                                    new PointF(t.X - r*0.28f, t.Y + r*0.34f) });
                                break;
                            }
                        case Ico.Dashboard:
                            {
                                float w = r * 0.8f;
                                Gx.Fill(g, new Rectangle((int)(cx - w), (int)(cy - w), (int)(w * 0.9f), (int)(w * 0.9f)), 2, c);
                                Gx.Fill(g, new Rectangle((int)(cx + w * 0.12f), (int)(cy - w), (int)(w * 0.9f), (int)(w * 0.9f)), 2, c);
                                Gx.Fill(g, new Rectangle((int)(cx - w), (int)(cy + w * 0.12f), (int)(w * 0.9f), (int)(w * 0.9f)), 2, c);
                                Gx.Fill(g, new Rectangle((int)(cx + w * 0.12f), (int)(cy + w * 0.12f), (int)(w * 0.9f), (int)(w * 0.9f)), 2, c);
                                break;
                            }
                        case Ico.Trash:
                            {
                                g.DrawLine(pen, cx - r * 0.75f, cy - r * 0.45f, cx + r * 0.75f, cy - r * 0.45f);
                                g.DrawLine(pen, cx - r * 0.3f, cy - r * 0.45f, cx - r * 0.3f, cy - r * 0.78f);
                                g.DrawLine(pen, cx + r * 0.3f, cy - r * 0.45f, cx + r * 0.3f, cy - r * 0.78f);
                                g.DrawLine(pen, cx - r * 0.3f, cy - r * 0.78f, cx + r * 0.3f, cy - r * 0.78f);
                                g.DrawLines(pen, new PointF[] {
                                    new PointF(cx - r * 0.55f, cy - r * 0.45f),
                                    new PointF(cx - r * 0.4f, cy + r * 0.8f),
                                    new PointF(cx + r * 0.4f, cy + r * 0.8f),
                                    new PointF(cx + r * 0.55f, cy - r * 0.45f) });
                                break;
                            }
                        case Ico.Copy:
                            {
                                Gx.Stroke(g, new Rectangle((int)(cx - r * 0.75f), (int)(cy - r * 0.75f), (int)(r * 1.05f), (int)(r * 1.05f)), 2, c, Math.Max(2f, s / 10f));
                                Gx.Stroke(g, new Rectangle((int)(cx - r * 0.3f), (int)(cy - r * 0.3f), (int)(r * 1.05f), (int)(r * 1.05f)), 2, c, Math.Max(2f, s / 10f));
                                break;
                            }
                        case Ico.Save:
                            {
                                g.DrawRectangle(pen, cx - r * 0.72f, cy - r * 0.72f, r * 1.44f, r * 1.44f);
                                g.DrawLine(pen, cx - r * 0.4f, cy - r * 0.72f, cx - r * 0.4f, cy - r * 0.2f);
                                g.DrawLine(pen, cx + r * 0.4f, cy - r * 0.72f, cx + r * 0.4f, cy - r * 0.2f);
                                g.DrawLine(pen, cx - r * 0.4f, cy - r * 0.2f, cx + r * 0.4f, cy - r * 0.2f);
                                g.DrawRectangle(pen, cx - r * 0.45f, cy + r * 0.15f, r * 0.9f, r * 0.55f);
                                break;
                            }
                    }
                }
            }
        }
    }

    // =====================================================================
    //  NeonButton — rounded gradient button with 3D depth, glow and icon
    // =====================================================================
    internal enum BtnKind { Primary, Success, Danger, Warn, Info, Ghost }

    internal class NeonButton : Control
    {
        private BtnKind _kind;
        private bool _hover;
        private bool _press;
        public Ico Icon = Ico.None;
        public bool Compact;

        public NeonButton(string text, BtnKind kind)
        {
            Text = text;
            _kind = kind;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint |
                     ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw |
                     ControlStyles.SupportsTransparentBackColor, true);
            BackColor = Color.Transparent;
            DoubleBuffered = true;
            Cursor = Cursors.Hand;
            Font = Theme.Bold;
        }

        public void SetKind(BtnKind k) { _kind = k; Invalidate(); }

        protected override void OnTextChanged(EventArgs e) { base.OnTextChanged(e); Invalidate(); }
        protected override void OnEnabledChanged(EventArgs e) { base.OnEnabledChanged(e); Invalidate(); }
        protected override void OnMouseEnter(EventArgs e) { _hover = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { _hover = false; _press = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnMouseDown(MouseEventArgs e) { if (e.Button == MouseButtons.Left) { _press = true; Invalidate(); } base.OnMouseDown(e); }
        protected override void OnMouseUp(MouseEventArgs e) { _press = false; Invalidate(); base.OnMouseUp(e); }

        private void FaceColors(out Color c1, out Color c2, out Color glow, out Color txt)
        {
            switch (_kind)
            {
                case BtnKind.Success: c1 = Theme.Rgb(12, 150, 104); c2 = Theme.Rgb(16, 185, 129); glow = Theme.Success; txt = Color.White; break;
                case BtnKind.Danger:  c1 = Theme.Rgb(225, 29, 72);  c2 = Theme.Rgb(251, 113, 133); glow = Theme.Danger;  txt = Color.White; break;
                case BtnKind.Warn:    c1 = Theme.Rgb(180, 83, 9);   c2 = Theme.Rgb(251, 191, 36);  glow = Theme.Warn;    txt = Theme.Rgb(20, 14, 0); break;
                case BtnKind.Info:    c1 = Theme.Rgb(37, 99, 235);  c2 = Theme.Rgb(96, 165, 250);  glow = Theme.Info;    txt = Color.White; break;
                case BtnKind.Ghost:   c1 = Gx.A(Theme.CardTop, 200); c2 = Gx.A(Theme.Card, 200); glow = Theme.Accent; txt = Theme.Text; break;
                default:              c1 = Theme.Primary;           c2 = Theme.Accent;             glow = Theme.Accent;  txt = Color.White; break;
            }
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;

            Color c1, c2, glow, txt;
            FaceColors(out c1, out c2, out glow, out txt);
            bool en = Enabled;
            if (!en) { c1 = Gx.Dark(c1, 0.45); c2 = Gx.Dark(c2, 0.45); glow = Theme.Muted2; txt = Theme.Muted2; }

            int rad = Compact ? 8 : 12;
            int depth = _press && en ? 1 : 3;
            var face = new Rectangle(2, 2, Width - 5, Height - 5 - depth);
            var baseR = new Rectangle(2, 2 + depth, Width - 5, Height - 5 - depth);

            Gx.Shadow(g, baseR, rad, Compact ? 2 : 3, 70);
            Gx.Fill(g, baseR, rad, Gx.Dark(c2, 0.6));
            if (_kind == BtnKind.Ghost)
                Gx.FillGrad(g, face, rad, c1, c2, LinearGradientMode.Vertical);
            else
                Gx.FillGradAngle(g, face, rad, c1, c2, 115f);
            Gx.Sheen(g, face, rad);
            Gx.Stroke(g, face, rad, _hover && en ? Gx.A(Gx.Light(c2, 0.4), 170) : Gx.A(Color.White, 26), 1f);

            if (_hover && en)
                Gx.Stroke(g, new Rectangle(face.X - 2, face.Y - 2, face.Width + 4, face.Height + 4), rad + 2, Gx.A(glow, 80), 2f);

            // content (label + icon) laid out centered as one group; RTL => icon on the right
            string label = Text ?? "";
            int iconSize = Compact ? 15 : 17;
            int gap = 8;
            bool hasIcon = Icon != Ico.None;
            Size textSize = string.IsNullOrEmpty(label)
                ? Size.Empty
                : TextRenderer.MeasureText(label, Font, new Size(4000, 100), TextFormatFlags.NoPadding);
            int groupW = textSize.Width + (hasIcon ? iconSize + gap : 0);
            int startX = face.X + Math.Max(2, (face.Width - groupW) / 2);
            int midY = face.Y + (face.Height - iconSize) / 2;

            if (hasIcon)
                Icons.Draw(g, new Rectangle(startX + textSize.Width + gap, midY, iconSize, iconSize), Icon, txt);
            if (!string.IsNullOrEmpty(label))
                Gx.Str(g, label, Font, txt, new Rectangle(startX, face.Y, textSize.Width, face.Height),
                    TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter |
                    TextFormatFlags.RightToLeft | TextFormatFlags.NoPadding);
        }
    }

    // =====================================================================
    //  StatusCard — animated status orb + title + detail
    // =====================================================================
    internal class StatusCard : Control, IAnimatable
    {
        public string Title = "";
        public string Detail = "در حال بررسی...";
        public Color State = Theme.Muted2;
        public int PulseMode; // 0 none, 1 ok, 2 warn, 3 error

        public StatusCard()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint |
                     ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw |
                     ControlStyles.SupportsTransparentBackColor, true);
            BackColor = Color.Transparent;
            DoubleBuffered = true;
        }

        public void Advance() { Invalidate(); }

        public void SetState(int mode, string detail)
        {
            PulseMode = mode;
            Detail = detail;
            State = mode == 1 ? Theme.Success : mode == 2 ? Theme.Warn : mode == 3 ? Theme.Danger : Theme.Muted2;
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;

            var r = new Rectangle(0, 0, Width - 1, Height - 1);
            Gx.Shadow(g, r, 18, 4, 60);
            Gx.FillGrad(g, r, 18, Gx.Mix(Theme.CardTop, State, 0.10), Theme.Card, LinearGradientMode.Vertical);
            Gx.Stroke(g, r, 18, Gx.A(State, 95), 1.3f);

            int od = 44;
            int ox = Width - 18 - od;
            int oy = (Height - od) / 2;
            var orb = new Rectangle(ox, oy, od, od);
            double t = Anim.Phase;
            double pulse = PulseMode == 1 ? (0.5 + 0.5 * Math.Sin(t))
                         : PulseMode == 2 ? (0.4 + 0.6 * Math.Sin(t * 2.2))
                         : PulseMode == 3 ? (0.6 + 0.4 * Math.Sin(t * 3.0))
                         : 0.25;

            var center = new Point(orb.X + od / 2, orb.Y + od / 2);
            int glowR = (int)(od * (0.65 + 0.45 * pulse)) / 2;
            using (var gp = new GraphicsPath())
            {
                gp.AddEllipse(center.X - glowR, center.Y - glowR, glowR * 2, glowR * 2);
                using (var pg = new PathGradientBrush(gp))
                {
                    pg.CenterColor = Gx.A(State, (int)(70 + 100 * pulse));
                    pg.SurroundColors = new Color[] { Gx.A(State, 0) };
                    g.FillPath(pg, gp);
                }
            }
            using (var gp = new GraphicsPath())
            {
                gp.AddEllipse(orb);
                using (var pg = new PathGradientBrush(gp))
                {
                    pg.CenterColor = Gx.Light(State, 0.55);
                    pg.SurroundColors = new Color[] { Gx.Dark(State, 0.30) };
                    g.FillPath(pg, gp);
                }
            }
            using (var pen = new Pen(Gx.A(Color.White, 70), 1.4f)) g.DrawEllipse(pen, orb);

            int textRight = ox - 14;
            int textLeft = 16;
            int textW = Math.Max(10, textRight - textLeft);
            using (var b = new SolidBrush(State))
                g.FillEllipse(b, textRight - 8, 21, 8, 8);
            var titleRect = new Rectangle(textLeft, 14, Math.Max(10, textW - 14), 26);
            Gx.Str(g, Title, Theme.H2, Theme.Text, titleRect,
                TextFormatFlags.Right | TextFormatFlags.VerticalCenter | TextFormatFlags.RightToLeft | TextFormatFlags.NoPadding);

            var detailRect = new Rectangle(textLeft, 42, textW, Height - 42 - 10);
            Gx.Str(g, Detail, Theme.Small, Theme.Muted, detailRect,
                TextFormatFlags.Right | TextFormatFlags.Top | TextFormatFlags.RightToLeft |
                TextFormatFlags.WordBreak | TextFormatFlags.NoPadding);
        }
    }

    // =====================================================================
    //  HeaderBar — brand, title, health pill / busy spinner
    // =====================================================================
    internal class HeaderBar : Control, IAnimatable
    {
        public bool Busy;
        public Color HealthColor = Theme.Muted2;
        public string HealthText = "در حال بررسی";

        public HeaderBar()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint |
                     ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw |
                     ControlStyles.SupportsTransparentBackColor, true);
            BackColor = Color.Transparent;
            DoubleBuffered = true;
        }

        public void Advance() { if (Busy) Invalidate(); }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;

            var r = new Rectangle(0, 0, Width - 1, Height - 1);
            Gx.Shadow(g, r, 20, 5, 80);
            Gx.FillGradAngle(g, r, 20, Gx.Mix(Theme.PrimaryDk, Theme.Bg2, 0.35), Theme.CardTop, 20f);
            Gx.Sheen(g, r, 20);
            Gx.Stroke(g, r, 20, Gx.A(Theme.Primary, 90), 1.2f);

            // brand tile
            int ts = 62, tx = Width - 20 - ts, ty = (Height - ts) / 2;
            var tile = new Rectangle(tx, ty, ts, ts);
            Gx.FillGradAngle(g, tile, 16, Theme.Primary, Theme.Accent, 120f);
            Gx.Sheen(g, tile, 16);
            Gx.Stroke(g, tile, 16, Gx.A(Color.White, 60), 1f);
            Gx.Str(g, "H", new Font(Theme.Family, 26f, FontStyle.Bold), Color.White,
                tile, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPadding);

            // title / subtitle (RTL, right aligned next to the tile)
            int txtRight = tx - 18;
            var tRect = new Rectangle(20, 20, Math.Max(10, txtRight - 20), 30);
            Gx.Str(g, "کنترل هربی — H.E.R.B.I.E", Theme.H1, Theme.Text, tRect,
                TextFormatFlags.Right | TextFormatFlags.VerticalCenter | TextFormatFlags.RightToLeft | TextFormatFlags.NoPadding);
            var sRect = new Rectangle(20, 52, Math.Max(10, txtRight - 20), 24);
            Gx.Str(g, "پنل محلی: روشن/خاموش، تست اتصال، ریلود و کنسول عملیات",
                Theme.Small, Theme.Muted, sRect,
                TextFormatFlags.Right | TextFormatFlags.VerticalCenter | TextFormatFlags.RightToLeft | TextFormatFlags.NoPadding);

            // health pill on the left edge
            string pill = Busy ? "در حال اجرا..." : HealthText;
            Color pc = Busy ? Theme.Accent : HealthColor;
            Size ps = TextRenderer.MeasureText(pill, Theme.Bold, new Size(4000, 100), TextFormatFlags.NoPadding);
            int pw = ps.Width + 40;
            var pr = new Rectangle(20, (Height - 34) / 2, pw, 34);
            Gx.Fill(g, pr, 17, Gx.A(Theme.Bg, 180));
            Gx.Stroke(g, pr, 17, Gx.A(pc, 150), 1.3f);
            using (var b = new SolidBrush(pc)) g.FillEllipse(b, pr.X + 14, pr.Y + 12, 10, 10);
            if (Busy)
            {
                float cx = pr.X + 19, cy = pr.Y + 17, rr = 11;
                double a0 = (Anim.Phase * 40) % 360;
                using (var pen = new Pen(Theme.Accent, 2.4f))
                {
                    pen.StartCap = LineCap.Round;
                    pen.EndCap = LineCap.Round;
                    g.DrawArc(pen, cx - rr, cy - rr, rr * 2, rr * 2, (float)a0, 250);
                }
            }
            else
            {
                using (var pen = new Pen(Gx.A(pc, 90), 4f))
                    g.DrawArc(pen, pr.X + 12, pr.Y + 10, 14, 14, 0, 360);
            }
            var ptr = new Rectangle(pr.X + 30, pr.Y, pr.Width - 34, pr.Height);
            Gx.Str(g, pill, Theme.Bold, Gx.Light(pc, 0.4), ptr,
                TextFormatFlags.Right | TextFormatFlags.VerticalCenter | TextFormatFlags.RightToLeft | TextFormatFlags.NoPadding);
        }
    }

    // =====================================================================
    //  SwitchToggle — iOS-style animated switch with a label
    // =====================================================================
    internal class SwitchToggle : Control, IAnimatable
    {
        public string Label = "";
        public Color OnColor = Theme.Success;
        private bool _checked;
        private float _pos;

        public event EventHandler CheckedChanged;

        public SwitchToggle()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint |
                     ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw |
                     ControlStyles.SupportsTransparentBackColor, true);
            BackColor = Color.Transparent;
            DoubleBuffered = true;
            Cursor = Cursors.Hand;
        }

        public bool Checked
        {
            get { return _checked; }
            set { if (_checked != value) { _checked = value; Invalidate(); if (CheckedChanged != null) CheckedChanged(this, EventArgs.Empty); } }
        }

        public void Snap() { _pos = _checked ? 1f : 0f; }

        public void Advance()
        {
            float target = _checked ? 1f : 0f;
            if (Math.Abs(_pos - target) > 0.01f)
            {
                _pos += (target - _pos) * 0.22f;
                Invalidate();
            }
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            if (e.Button == MouseButtons.Left) Checked = !Checked;
            base.OnMouseUp(e);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;

            int tw = 50, th = 26;
            int tx = Width - 6 - tw;
            int ty = (Height - th) / 2;
            var track = new Rectangle(tx, ty, tw, th);
            Color off = Theme.Rgb(30, 38, 66);
            Color on = OnColor;
            Color tc = Gx.Mix(off, on, _pos);
            Gx.FillGrad(g, track, th / 2, Gx.Light(tc, 0.12), Gx.Dark(tc, 0.12), LinearGradientMode.Vertical);
            Gx.Stroke(g, track, th / 2, Gx.A(Color.White, 40), 1f);

            int kd = th - 6;
            int kx = (int)(ty == 0 ? 0 : track.X + 3 + _pos * (tw - kd - 6));
            var knob = new Rectangle(kx, track.Y + 3, kd, kd);
            using (var gp = new GraphicsPath())
            {
                gp.AddEllipse(knob);
                using (var pg = new PathGradientBrush(gp))
                {
                    pg.CenterColor = Color.White;
                    pg.SurroundColors = new Color[] { Theme.Rgb(210, 216, 235) };
                    g.FillPath(pg, gp);
                }
            }

            int lr = Width - tw - 20;
            var labelRect = new Rectangle(6, 0, Math.Max(10, lr), Height);
            Gx.Str(g, Label, Theme.Base, _checked ? Theme.Text : Theme.Muted, labelRect,
                TextFormatFlags.Right | TextFormatFlags.VerticalCenter | TextFormatFlags.RightToLeft | TextFormatFlags.NoPadding);
        }
    }

    // =====================================================================
    //  CardPanel — rounded glass card hosting a body control + header actions
    // =====================================================================
    internal class CardPanel : Panel
    {
        public string Title = "";
        public Color Accent = Theme.Accent;
        public Control Body;
        public readonly List<Control> Actions = new List<Control>();

        public CardPanel()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint |
                     ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw |
                     ControlStyles.SupportsTransparentBackColor, true);
            BackColor = Color.Transparent;
            DoubleBuffered = true;
        }

        public void SetBody(Control c)
        {
            Body = c;
            Controls.Add(c);
            c.Dock = DockStyle.None;
            PerformLayout();
        }

        public void AddAction(Control c)
        {
            Actions.Add(c);
            Controls.Add(c);
            PerformLayout();
        }

        protected override void OnLayout(LayoutEventArgs levent)
        {
            base.OnLayout(levent);
            int pad = 14;
            int hh = 46;
            if (Body != null)
                Body.Bounds = new Rectangle(pad, hh, Math.Max(10, Width - pad * 2), Math.Max(10, Height - hh - pad));
            int x = Width - pad;
            int y = (hh - 30) / 2; if (y < 6) y = 6;
            foreach (Control a in Actions)
            {
                a.Size = new Size(30, 30);
                x -= 30;
                a.Location = new Point(x, y);
                x -= 8;
            }
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;

            var r = new Rectangle(0, 0, Width - 1, Height - 1);
            Gx.Shadow(g, r, 18, 5, 70);
            Gx.FillGrad(g, r, 18, Theme.CardTop, Theme.Card, LinearGradientMode.Vertical);
            Gx.Stroke(g, r, 18, Gx.A(Theme.Primary, 70), 1f);

            if (!string.IsNullOrEmpty(Title))
            {
                // accent bar + title (RTL, right aligned)
                using (var b = new SolidBrush(Accent))
                    Gx.Fill(g, new Rectangle(Width - 20, 17, 4, 14), 2, Accent);
                Gx.Str(g, Title, Theme.H2, Theme.Text, new Rectangle(16, 8, Width - 44, 30),
                    TextFormatFlags.Right | TextFormatFlags.VerticalCenter | TextFormatFlags.RightToLeft | TextFormatFlags.NoPadding);
            }
        }
    }

    // =====================================================================
    //  LogConsole — colour-coded operations console
    // =====================================================================
    internal enum LogLevel { Info, Success, Warn, Error, Title, Muted }

    internal class LogConsole : RichTextBox
    {
        public LogConsole()
        {
            DoubleBuffered = true;
            ReadOnly = true;
            BorderStyle = BorderStyle.None;
            BackColor = Theme.Console;
            ForeColor = Theme.Text;
            Font = Theme.Mono;
            ScrollBars = RichTextBoxScrollBars.Vertical;
            DetectUrls = false;
            HideSelection = false;
            WordWrap = true;
            // A little inner breathing room.
            SelectAll();
            SelectionIndent = 8;
        }

        private void Append(string s, Color color, bool bold)
        {
            SelectionStart = TextLength;
            SelectionLength = 0;
            SelectionColor = color;
            SelectionFont = bold ? Theme.MonoBold : Theme.Mono;
            AppendText(s);
        }

        public void Write(LogLevel lvl, string msg)
        {
            if (IsDisposed || msg == null) return;
            string ts = DateTime.Now.ToString("HH:mm:ss");
            Color c;
            string mark;
            switch (lvl)
            {
                case LogLevel.Success: c = Theme.Success; mark = "✓"; break;
                case LogLevel.Warn:    c = Theme.Warn;    mark = "⚠"; break;
                case LogLevel.Error:   c = Theme.Danger;  mark = "✖"; break;
                case LogLevel.Title:   c = Theme.Accent;  mark = "◆"; break;
                case LogLevel.Muted:   c = Theme.Muted2;  mark = "·"; break;
                default:               c = Theme.Text;    mark = "•"; break;
            }

            if (lvl == LogLevel.Title)
            {
                Append("[" + ts + "]  ", Theme.Muted2, false);
                Append("◆ ", c, true);
                Append(msg, c, true);
            }
            else
            {
                Append("[" + ts + "]  ", Theme.Muted2, false);
                Append(mark + " ", c, false);
                Append(msg, lvl == LogLevel.Info ? Theme.Text : c, false);
            }
            Append(Environment.NewLine, Theme.Text, false);
            Trim();
            ScrollToCaret();
        }

        private void Trim()
        {
            if (Lines.Length <= 3000) return;
            ReadOnly = false;
            int cut = GetFirstCharIndexFromLine(1000);
            if (cut > 0) { Select(0, cut); SelectedText = ""; }
            ReadOnly = true;
        }
    }

    // =====================================================================
    //  MainForm
    // =====================================================================
    public class MainForm : Form
    {
        public const string Version = "2.0.0";

        private readonly string _root;
        private readonly string _python;
        private readonly string _runHerby;
        private readonly string _logDir;
        private readonly string _certLog;
        private readonly Dictionary<string, string> _env;
        private readonly int _port;
        private readonly string _apiBase;
        private readonly string _ollamaBase;
        private readonly string _ollamaModel;
        private readonly bool _ollamaEnabled;

        private HeaderBar _header;
        private StatusCard _cardServer;
        private StatusCard _cardBridge;
        private StatusCard _cardOllama;
        private LogConsole _console;
        private CardPanel _consoleCard;
        private NeonButton _btnStart;
        private NeonButton _btnStop;
        private NeonButton _btnTest;
        private NeonButton _btnReload;
        private NeonButton _btnDashboard;
        private SwitchToggle _chkAutoReload;
        private System.Windows.Forms.Timer _animTimer;
        private bool _busy;
        private bool _lastCriticalOk;

        public MainForm(string root)
        {
            _root = root;
            _python = Path.Combine(_root, ".venv", "Scripts", "python.exe");
            _runHerby = Path.Combine(_root, "run_herby.py");
            _logDir = Path.Combine(_root, "logs");
            _certLog = Path.Combine(_logDir, "herby_control_server.log");
            _env = ReadEnv(Path.Combine(_root, ".env"));

            string host = Env("API_HOST", "127.0.0.1");
            if (host == "0.0.0.0" || host == "::" || host == "") host = "127.0.0.1";
            int port;
            if (!int.TryParse(Env("API_PORT", "8000"), out port) || port <= 0) port = 8000;
            _port = port;
            _apiBase = "http://127.0.0.1:" + _port;
            _ollamaBase = Env("OLLAMA_BASE_URL", "http://localhost:11434").TrimEnd('/');
            _ollamaModel = Env("OLLAMA_MODEL", "gemma4:e4b-it-qat");
            string en = Env("OLLAMA_ENABLED", "true").ToLowerInvariant();
            _ollamaEnabled = !(en == "false" || en == "0" || en == "no" || en == "off");

            BuildUi();
            Log(LogLevel.Muted, "پوشهٔ هربی: " + _root);
            Log(LogLevel.Muted, "پورت سرور: " + _port + "  |  مدل Ollama: " + _ollamaModel);
            Shown += delegate { RunAsync("بررسی وضعیت فعلی", delegate { CheckConnections(); }); };
        }

        private string Env(string key, string fallback)
        {
            string v;
            if (_env.TryGetValue(key, out v) && !string.IsNullOrEmpty(v)) return v;
            string e = Environment.GetEnvironmentVariable(key);
            return string.IsNullOrEmpty(e) ? fallback : e;
        }

        private static Dictionary<string, string> ReadEnv(string path)
        {
            var d = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            if (!File.Exists(path)) return d;
            foreach (string raw in File.ReadAllLines(path, Encoding.UTF8))
            {
                string line = raw.Trim();
                if (line.Length == 0 || line.StartsWith("#")) continue;
                int eq = line.IndexOf('=');
                if (eq <= 0) continue;
                string key = line.Substring(0, eq).Trim();
                string val = line.Substring(eq + 1).Trim();
                if (val.Length >= 2 && ((val[0] == '"' && val[val.Length - 1] == '"') ||
                                        (val[0] == '\'' && val[val.Length - 1] == '\'')))
                    val = val.Substring(1, val.Length - 2);
                d[key] = val;
            }
            return d;
        }

        // -------------------------------------------------------------
        //  UI construction
        // -------------------------------------------------------------
        private NeonButton NewActionButton(string text, BtnKind kind, Ico icon)
        {
            var b = new NeonButton(text, kind);
            b.Icon = icon;
            b.Size = new Size(Overview(), 46);
            b.Margin = new Padding(7);
            return b;
        }

        private static int Overview() { return 140; }

        private NeonButton NewMiniButton(Ico icon, string tip, EventHandler onClick)
        {
            var b = new NeonButton("", BtnKind.Ghost);
            b.Icon = icon;
            b.Compact = true;
            b.Size = new Size(30, 30);
            b.Cursor = Cursors.Hand;
            var tt = new ToolTip();
            tt.SetToolTip(b, tip);
            b.Click += onClick;
            return b;
        }

        private void BuildUi()
        {
            Text = "کنترل هربی — H.E.R.B.I.E";
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(800, 780);
            MinimumSize = new Size(720, 660);
            Font = Theme.Base;
            BackColor = Theme.Bg;
            RightToLeft = RightToLeft.No;
            DoubleBuffered = true;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.UserPaint, true);

            _animTimer = new System.Windows.Forms.Timer();
            _animTimer.Interval = 33;
            _animTimer.Tick += delegate { AnimTick(); };
            _animTimer.Start();

            var root = new TableLayoutPanel();
            root.Dock = DockStyle.Fill;
            root.ColumnCount = 1;
            root.RowCount = 5;
            root.Padding = new Padding(18, 16, 18, 10);
            root.BackColor = Color.Transparent;
            root.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100f));
            root.RowStyles.Add(new RowStyle(SizeType.Absolute, 104f)); // header
            root.RowStyles.Add(new RowStyle(SizeType.Absolute, 116f)); // status
            root.RowStyles.Add(new RowStyle(SizeType.Absolute, 122f)); // actions
            root.RowStyles.Add(new RowStyle(SizeType.Percent, 100f));  // console
            root.RowStyles.Add(new RowStyle(SizeType.Absolute, 22f));  // footer
            Controls.Add(root);

            // header ---------------------------------------------------
            _header = new HeaderBar();
            _header.Dock = DockStyle.Fill;
            _header.Margin = new Padding(0, 0, 0, 12);
            root.Controls.Add(_header, 0, 0);

            // status cards --------------------------------------------
            var srow = new TableLayoutPanel();
            srow.Dock = DockStyle.Fill;
            srow.ColumnCount = 3;
            srow.RowCount = 1;
            srow.BackColor = Color.Transparent;
            srow.Margin = new Padding(0);
            for (int i = 0; i < 3; i++) srow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 33.333f));
            _cardServer = new StatusCard(); _cardServer.Title = "سرور هربی"; _cardServer.Dock = DockStyle.Fill; _cardServer.Margin = new Padding(0, 0, 10, 12);
            _cardBridge = new StatusCard(); _cardBridge.Title = "پل ایتا";   _cardBridge.Dock = DockStyle.Fill; _cardBridge.Margin = new Padding(5, 0, 5, 12);
            _cardOllama = new StatusCard(); _cardOllama.Title = "Ollama / مدل"; _cardOllama.Dock = DockStyle.Fill; _cardOllama.Margin = new Padding(10, 0, 0, 12);
            srow.Controls.Add(_cardServer, 0, 0);
            srow.Controls.Add(_cardBridge, 1, 0);
            srow.Controls.Add(_cardOllama, 2, 0);
            root.Controls.Add(srow, 0, 1);

            // actions --------------------------------------------------
            var act = new TableLayoutPanel();
            act.Dock = DockStyle.Fill;
            act.ColumnCount = 1;
            act.RowCount = 2;
            act.BackColor = Color.Transparent;
            act.Margin = new Padding(0, 0, 0, 12);
            act.RowStyles.Add(new RowStyle(SizeType.Absolute, 66f));
            act.RowStyles.Add(new RowStyle(SizeType.Percent, 100f));

            var buttons = new FlowLayoutPanel();
            buttons.Dock = DockStyle.Fill;
            buttons.FlowDirection = FlowDirection.RightToLeft;
            buttons.WrapContents = true;
            buttons.BackColor = Color.Transparent;
            buttons.Margin = new Padding(0);

            _btnStart = NewActionButton("روشن کردن", BtnKind.Success, Ico.Play);
            _btnStop = NewActionButton("خاموش کردن", BtnKind.Danger, Ico.Stop);
            _btnReload = NewActionButton("ریلود", BtnKind.Warn, Ico.Reload);
            _btnTest = NewActionButton("تست اتصال", BtnKind.Info, Ico.Check);
            _btnDashboard = NewActionButton("داشبورد", BtnKind.Primary, Ico.Dashboard);

            _btnStart.Click += delegate { RunAsync("روشن کردن هربی", delegate { StartInternal(); CheckConnections(); }); };
            _btnStop.Click += delegate { RunAsync("خاموش کردن هربی", delegate { StopInternal(); CheckConnections(); }); };
            _btnReload.Click += delegate { RunAsync("ریلود هربی", delegate { StopInternal(); StartInternal(); CheckConnections(); }); };
            _btnTest.Click += delegate { bool auto = _chkAutoReload.Checked; RunAsync("تست اتصال", delegate { DoTestFlow(auto); }); };
            _btnDashboard.Click += delegate { OpenDashboard(); };

            buttons.Controls.Add(_btnStart);
            buttons.Controls.Add(_btnStop);
            buttons.Controls.Add(_btnReload);
            buttons.Controls.Add(_btnTest);
            buttons.Controls.Add(_btnDashboard);
            act.Controls.Add(buttons, 0, 0);

            var toggleRow = new FlowLayoutPanel();
            toggleRow.Dock = DockStyle.Fill;
            toggleRow.FlowDirection = FlowDirection.RightToLeft;
            toggleRow.WrapContents = false;
            toggleRow.BackColor = Color.Transparent;
            toggleRow.Margin = new Padding(0);

            _chkAutoReload = new SwitchToggle();
            _chkAutoReload.Label = "اگر تست ناموفق بود، خودکار ریلود کن";
            _chkAutoReload.OnColor = Theme.Accent;
            _chkAutoReload.Size = new Size(330, 34);
            _chkAutoReload.Margin = new Padding(0, 8, 0, 0);
            _chkAutoReload.Checked = true;
            _chkAutoReload.Snap();
            toggleRow.Controls.Add(_chkAutoReload);

            var hint = new Label();
            hint.AutoSize = true;
            hint.Text = "ریلود فقط وقتی سرور یا پل خراب باشد انجام می‌شود؛ مشکل Ollama با ریلود هربی حل نمی‌شود.";
            hint.ForeColor = Theme.Muted2;
            hint.Font = Theme.Small;
            hint.BackColor = Color.Transparent;
            hint.RightToLeft = RightToLeft.Yes;
            hint.Margin = new Padding(0, 16, 12, 0);
            toggleRow.Controls.Add(hint);
            act.Controls.Add(toggleRow, 0, 1);
            root.Controls.Add(act, 0, 2);

            // console --------------------------------------------------
            _consoleCard = new CardPanel();
            _consoleCard.Title = "کنسول عملیات";
            _consoleCard.Accent = Theme.Accent;
            _consoleCard.Dock = DockStyle.Fill;
            _consoleCard.Margin = new Padding(0, 0, 0, 10);

            _console = new LogConsole();
            _consoleCard.SetBody(_console);
            _consoleCard.AddAction(NewMiniButton(Ico.Trash, "پاکسازی کنسول", delegate { _console.Clear(); }));
            _consoleCard.AddAction(NewMiniButton(Ico.Copy, "کپی همهٔ متن", delegate
            {
                try { if (_console.TextLength > 0) Clipboard.SetText(_console.Text); Log(LogLevel.Success, "کنسول در کلیپ‌بورد کپی شد."); }
                catch (Exception ex) { Log(LogLevel.Error, "خطا در کپی: " + ex.Message); }
            }));
            _consoleCard.AddAction(NewMiniButton(Ico.Save, "ذخیره در فایل", delegate { SaveLog(); }));
            root.Controls.Add(_consoleCard, 0, 3);

            // footer ---------------------------------------------------
            var footer = new Label();
            footer.Dock = DockStyle.Fill;
            footer.TextAlign = ContentAlignment.MiddleLeft;
            footer.ForeColor = Theme.Muted2;
            footer.Font = Theme.Small;
            footer.BackColor = Color.Transparent;
            footer.RightToLeft = RightToLeft.No;
            footer.Text = "HerbyControl " + Version + "  ·  port " + _port + "  ·  " + _root;
            root.Controls.Add(footer, 0, 4);
        }

        private void AnimTick()
        {
            Anim.Advance();
            if (_header != null) _header.Advance();
            if (_cardServer != null) _cardServer.Advance();
            if (_cardBridge != null) _cardBridge.Advance();
            if (_cardOllama != null) _cardOllama.Advance();
            if (_chkAutoReload != null) _chkAutoReload.Advance();
        }

        protected override void OnPaintBackground(PaintEventArgs e)
        {
            var g = e.Graphics;
            var r = ClientRectangle;
            if (r.Width <= 0 || r.Height <= 0) { base.OnPaintBackground(e); return; }
            using (var b = new LinearGradientBrush(r, Theme.Bg2, Theme.Bg, LinearGradientMode.Vertical))
                g.FillRectangle(b, r);

            // soft glow blobs for depth
            using (var gp = new GraphicsPath())
            {
                gp.AddEllipse(r.Width - 280, -140, 460, 460);
                using (var pg = new PathGradientBrush(gp))
                {
                    pg.CenterColor = Gx.A(Theme.Primary, 70);
                    pg.SurroundColors = new Color[] { Gx.A(Theme.Primary, 0) };
                    g.FillPath(pg, gp);
                }
            }
            using (var gp = new GraphicsPath())
            {
                gp.AddEllipse(-160, r.Height - 300, 460, 460);
                using (var pg = new PathGradientBrush(gp))
                {
                    pg.CenterColor = Gx.A(Theme.Accent, 40);
                    pg.SurroundColors = new Color[] { Gx.A(Theme.Accent, 0) };
                    g.FillPath(pg, gp);
                }
            }
        }

        protected override void OnFormClosed(FormClosedEventArgs e)
        {
            try { if (_animTimer != null) { _animTimer.Stop(); _animTimer.Dispose(); } } catch { }
            base.OnFormClosed(e);
        }

        private void SaveLog()
        {
            try
            {
                using (var dlg = new SaveFileDialog())
                {
                    dlg.Title = "ذخیرهٔ کنسول عملیات";
                    dlg.Filter = "متنی (*.log)|*.log|همهٔ فایل‌ها (*.*)|*.*";
                    dlg.FileName = "herby_control_" + DateTime.Now.ToString("yyyyMMdd_HHmmss") + ".log";
                    if (dlg.ShowDialog(this) == DialogResult.OK)
                    {
                        File.WriteAllText(dlg.FileName, _console.Text, new UTF8Encoding(false));
                        Log(LogLevel.Success, "کنسول ذخیره شد: " + dlg.FileName);
                    }
                }
            }
            catch (Exception ex) { Log(LogLevel.Error, "خطا در ذخیره: " + ex.Message); }
        }

        // -------------------------------------------------------------
        //  Logging + status
        // -------------------------------------------------------------
        private void Log(string message) { Log(LogLevel.Info, message); }

        private void Log(LogLevel level, string message)
        {
            if (IsDisposed) return;
            if (InvokeRequired)
            {
                try { BeginInvoke(new Action<LogLevel, string>(Log), level, message); } catch { }
                return;
            }
            if (_console != null) _console.Write(level, message);
        }

        private void SetBusy(bool busy)
        {
            _busy = busy;
            foreach (Control c in new Control[] { _btnStart, _btnStop, _btnTest, _btnReload })
                if (c != null) c.Enabled = !busy;
            if (_header != null) { _header.Busy = busy; _header.Invalidate(); }
            Cursor = busy ? Cursors.WaitCursor : Cursors.Default;
        }

        private void RunAsync(string title, Action work)
        {
            if (_busy) return;
            _busy = true;
            SetBusy(true);
            Log(LogLevel.Title, title);
            var ui = TaskScheduler.FromCurrentSynchronizationContext();
            Task.Factory.StartNew(delegate
            {
                try { work(); }
                catch (Exception ex) { Log(LogLevel.Error, "خطای غیرمنتظره: " + ex.Message); }
            }).ContinueWith(delegate
            {
                _busy = false;
                SetBusy(false);
            }, ui);
        }

        // -------------------------------------------------------------
        //  Connection checks
        // -------------------------------------------------------------
        private static string HttpGet(string url, int timeoutMs)
        {
            var req = (HttpWebRequest)WebRequest.Create(url);
            req.Method = "GET";
            req.Timeout = timeoutMs;
            req.ReadWriteTimeout = timeoutMs;
            req.Proxy = null;
            req.AllowAutoRedirect = true;
            using (var resp = (HttpWebResponse)req.GetResponse())
            using (var stream = resp.GetResponseStream())
            using (var reader = new StreamReader(stream, Encoding.UTF8))
            {
                if ((int)resp.StatusCode < 200 || (int)resp.StatusCode >= 300)
                    throw new Exception("HTTP " + (int)resp.StatusCode);
                return reader.ReadToEnd();
            }
        }

        private bool CheckServer(out string detail)
        {
            try
            {
                string body = HttpGet(_apiBase + "/health", 3000);
                bool ok = body.IndexOf("ok", StringComparison.OrdinalIgnoreCase) >= 0;
                if (ok)
                {
                    detail = "روشن است — " + _apiBase + "/health";
                    return true;
                }
                detail = "پاسخ نامعتبر از /health: " + body;
                return false;
            }
            catch (Exception ex)
            {
                detail = "در دسترس نیست (" + _apiBase + ") — " + ShortError(ex);
                return false;
            }
        }

        private bool CheckOllama(out string detail)
        {
            if (!_ollamaEnabled)
            {
                detail = "غیرفعال است (OLLAMA_ENABLED=false)";
                return true;
            }
            try
            {
                string body = HttpGet(_ollamaBase + "/api/tags", 3000);
                string model = _ollamaModel;
                bool hasModel = body.IndexOf(model, StringComparison.OrdinalIgnoreCase) >= 0;
                if (hasModel)
                {
                    detail = "در دسترس — مدل " + model + " نصب است (" + _ollamaBase + ")";
                    return true;
                }
                detail = "در دسترس اما مدل " + model + " در /api/tags پیدا نشد";
                return false;
            }
            catch (Exception ex)
            {
                detail = "در دسترس نیست (" + _ollamaBase + ") — " + ShortError(ex);
                return false;
            }
        }

        private static string ShortError(Exception ex)
        {
            string m = ex.Message ?? "";
            if (m.Length > 110) m = m.Substring(0, 110) + "…";
            return m;
        }

        private string BridgeStatePath() { return Path.Combine(_logDir, "eitaa_bridge_state.json"); }

        private Dictionary<string, object> ReadBridgeState()
        {
            string path = BridgeStatePath();
            if (!File.Exists(path)) return null;
            try
            {
                string text = File.ReadAllText(path, Encoding.UTF8);
                var ser = new JavaScriptSerializer();
                ser.MaxJsonLength = 16 * 1024 * 1024;
                return ser.DeserializeObject(text) as Dictionary<string, object>;
            }
            catch { return null; }
        }

        private static string StateText(Dictionary<string, object> state, string key)
        {
            object v;
            if (state == null || !state.TryGetValue(key, out v) || v == null) return "";
            return Convert.ToString(v);
        }

        private static long StatePid(Dictionary<string, object> state)
        {
            string raw = StateText(state, "pid");
            long pid;
            if (long.TryParse(raw, out pid)) return pid;
            return 0;
        }

        private static bool ProcessAlive(long pid)
        {
            if (pid <= 0) return false;
            try
            {
                using (var p = Process.GetProcessById((int)pid)) return !p.HasExited;
            }
            catch { return false; }
        }

        private string BridgeLabel(string status)
        {
            switch (status)
            {
                case "running": return "فعال — در حال دریافت پیام‌های گروه";
                case "starting": return "در حال راه‌اندازی";
                case "loading": return "در حال بارگذاری ایتا وب";
                case "signed_in": return "ورود موفق؛ در حال شروع";
                case "browser_open": return "پنجرهٔ ورود باز است";
                case "waiting_for_phone": return "در انتظار شماره تلفن";
                case "waiting_for_code": return "در انتظار کد تأیید";
                case "waiting_for_password": return "در انتظار رمز دومرحله‌ای";
                case "not_logged_in": return "وارد ایتا وب نشده‌اید";
                case "login_timeout": return "زمان ورود تمام شد";
                case "logged_out": return "از ایتا وب خارج شده‌اید";
                case "stopped": return "متوقف است";
                case "error": return "خطا در پل";
                default: return status == "" ? "نامشخص" : status;
            }
        }

        private bool CheckBridge(out string detail)
        {
            var state = ReadBridgeState();
            if (state == null)
            {
                detail = "فایل وضعیت پل پیدا نشد یا خوانده نشد — " + BridgeStatePath();
                return false;
            }
            string status = StateText(state, "status");
            long pid = StatePid(state);
            bool alive = ProcessAlive(pid);
            string label = BridgeLabel(status);
            if (!alive)
            {
                detail = label + " (PID " + pid + " زنده نیست)";
                return false;
            }
            if (status != "running")
            {
                detail = label + " (PID " + pid + ")";
                return false;
            }
            try
            {
                DateTime mtime = File.GetLastWriteTime(BridgeStatePath());
                double age = (DateTime.Now - mtime).TotalSeconds;
                if (age > 300)
                {
                    detail = label + " اما وضعیت پل کهنه است (" + (int)age + " ثانیه بدون به‌روزرسانی)";
                    return false;
                }
            }
            catch { }

            string user = "";
            object selfObj;
            if (state.TryGetValue("self", out selfObj))
            {
                var self = selfObj as Dictionary<string, object>;
                if (self != null)
                {
                    string name = "";
                    string username = "";
                    object v;
                    if (self.TryGetValue("name", out v) && v != null) name = Convert.ToString(v);
                    if (self.TryGetValue("username", out v) && v != null) username = Convert.ToString(v);
                    user = username != "" ? "@" + username : name;
                }
            }
            detail = label + " (PID " + pid + (user != "" ? "، حساب " + user : "") + ")";
            return true;
        }

        private void CheckConnections()
        {
            string sd, bd, od;
            bool serverOk = CheckServer(out sd);
            bool bridgeOk = CheckBridge(out bd);
            bool ollamaOk = CheckOllama(out od);

            _cardServer.SetState(serverOk ? 1 : 3, sd);
            _cardBridge.SetState(bridgeOk ? 1 : 3, bd);
            _cardOllama.SetState(!_ollamaEnabled ? 0 : (ollamaOk ? 1 : 2), od);

            Log(serverOk ? LogLevel.Success : LogLevel.Error, "سرور: " + sd);
            Log(bridgeOk ? LogLevel.Success : LogLevel.Error, "پل ایتا: " + bd);
            Log(!_ollamaEnabled ? LogLevel.Muted : (ollamaOk ? LogLevel.Success : LogLevel.Warn), "Ollama: " + od);

            _lastCriticalOk = serverOk && bridgeOk;
            UpdateHealth(serverOk && bridgeOk && ollamaOk, _lastCriticalOk);

            if (_lastCriticalOk && ollamaOk)
                Log(LogLevel.Success, "نتیجه: همه‌چیز سالم است.");
            else if (_lastCriticalOk)
                Log(LogLevel.Warn, "نتیجه: سرور و پل سالم‌اند، اما Ollama/مدل در دسترس نیست (ریلود هربی مشکل Ollama را حل نمی‌کند؛ سرویس Ollama را بررسی کنید).");
            else
                Log(LogLevel.Error, "نتیجه: مشکل در سرور یا پل وجود دارد.");
        }

        private void UpdateHealth(bool allOk, bool criticalOk)
        {
            if (_header == null) return;
            if (allOk) { _header.HealthColor = Theme.Success; _header.HealthText = "همه‌چیز سالم"; }
            else if (criticalOk) { _header.HealthColor = Theme.Warn; _header.HealthText = "نیازمند توجه"; }
            else { _header.HealthColor = Theme.Danger; _header.HealthText = "قطع / خراب"; }
            _header.Invalidate();
        }

        private void DoTestFlow(bool allowAutoReload)
        {
            CheckConnections();
            if (!_lastCriticalOk && allowAutoReload)
            {
                Log(LogLevel.Warn, "تست ناموفق بود؛ ریلود خودکار آغاز شد...");
                StopInternal();
                StartInternal();
                CheckConnections();
            }
        }

        // -------------------------------------------------------------
        //  Process helpers
        // -------------------------------------------------------------
        private class ProcInfo { public int Pid; public string CommandLine; }

        private List<ProcInfo> ListPythonProcesses()
        {
            var list = new List<ProcInfo>();
            try
            {
                string wql = "SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name = 'python.exe' OR Name = 'pythonw.exe'";
                using (var searcher = new ManagementObjectSearcher(wql))
                using (var results = searcher.Get())
                {
                    foreach (ManagementObject mo in results)
                    {
                        object pidObj = mo["ProcessId"];
                        object cmdObj = mo["CommandLine"];
                        if (pidObj == null) continue;
                        var info = new ProcInfo();
                        info.Pid = Convert.ToInt32(pidObj);
                        info.CommandLine = cmdObj == null ? "" : Convert.ToString(cmdObj);
                        list.Add(info);
                    }
                }
            }
            catch (Exception ex)
            {
                Log(LogLevel.Error, "خطا در خواندن فهرست پردازه‌ها: " + ex.Message);
            }
            return list;
        }

        private bool IsBridgeCmd(string cmd)
        {
            return cmd.IndexOf("eitaa_bridge.py", StringComparison.OrdinalIgnoreCase) >= 0 &&
                   cmd.IndexOf("stop_bridge", StringComparison.OrdinalIgnoreCase) < 0;
        }

        private bool IsServerCmd(string cmd)
        {
            string c = cmd.ToLowerInvariant();
            if (c.Contains("run_herby.py")) return true;
            if (c.Contains("uvicorn") && c.Contains("app.main:app") && c.Contains("--port " + _port)) return true;
            return false;
        }

        private void KillMatching(Func<string, bool> matcher, string label)
        {
            for (int pass = 0; pass < 3; pass++)
            {
                var targets = ListPythonProcesses().Where(p => matcher(p.CommandLine)).ToList();
                if (targets.Count == 0) break;
                foreach (var t in targets)
                {
                    Log(LogLevel.Muted, "توقف " + label + " PID=" + t.Pid);
                    try
                    {
                        var psi = new ProcessStartInfo("taskkill", "/PID " + t.Pid + " /T /F");
                        psi.UseShellExecute = false;
                        psi.CreateNoWindow = true;
                        psi.RedirectStandardOutput = true;
                        psi.RedirectStandardError = true;
                        using (var p = Process.Start(psi))
                        {
                            p.StandardOutput.ReadToEnd();
                            p.StandardError.ReadToEnd();
                            p.WaitForExit(8000);
                        }
                    }
                    catch (Exception ex) { Log(LogLevel.Error, "خطا در taskkill: " + ex.Message); }
                }
                Thread.Sleep(500);
            }
        }

        private string RunPythonHelper(string code, int timeoutMs)
        {
            try
            {
                var psi = new ProcessStartInfo();
                psi.FileName = _python;
                psi.Arguments = "-X utf8 -c \"" + code.Replace("\"", "\\\"") + "\"";
                psi.WorkingDirectory = _root;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
                using (var p = Process.Start(psi))
                {
                    string stdout = p.StandardOutput.ReadToEnd();
                    string stderr = p.StandardError.ReadToEnd();
                    if (!p.WaitForExit(timeoutMs))
                    {
                        try { p.Kill(); } catch { }
                        return "TIMEOUT " + stderr;
                    }
                    return ("exit=" + p.ExitCode + " " + stdout + " " + stderr).Trim();
                }
            }
            catch (Exception ex)
            {
                return "ERROR " + ex.Message;
            }
        }

        // -------------------------------------------------------------
        //  Start / Stop / Reload
        // -------------------------------------------------------------
        private void StopInternal()
        {
            Log(LogLevel.Info, "توقف پل ایتا...");
            string helper = RunPythonHelper(
                "from dotenv import load_dotenv; load_dotenv(); from app.bot.services.eitaa_bridge import stop_bridge; print(stop_bridge())",
                30000);
            Log(LogLevel.Muted, "نتیجهٔ توقف پل: " + helper);
            KillMatching(IsBridgeCmd, "پل ایتا");

            Log(LogLevel.Info, "توقف سرور هربی (watchdog + uvicorn)...");
            KillMatching(IsServerCmd, "سرور هربی");

            bool serverStillUp = false;
            for (int i = 0; i < 10; i++)
            {
                string detail;
                if (!CheckServer(out detail)) { serverStillUp = false; break; }
                serverStillUp = true;
                Thread.Sleep(700);
            }
            if (serverStillUp)
            {
                Log(LogLevel.Warn, "هشدار: سرور هنوز به /health پاسخ می‌دهد؛ دوباره تلاش می‌شود.");
                KillMatching(IsServerCmd, "سرور هربی");
            }
            else
            {
                Log(LogLevel.Success, "هربی خاموش شد.");
            }
        }

        private void StartServerProcess()
        {
            string detail;
            if (CheckServer(out detail))
            {
                Log(LogLevel.Muted, "سرور از قبل روشن است؛ دوباره اجرا نمی‌شود.");
                return;
            }
            if (!File.Exists(_python))
            {
                Log(LogLevel.Error, "خطا: پایتون محیط مجازی پیدا نشد: " + _python);
                return;
            }
            if (!File.Exists(_runHerby))
            {
                Log(LogLevel.Error, "خطا: فایل run_herby.py پیدا نشد: " + _runHerby);
                return;
            }
            Directory.CreateDirectory(_logDir);

            string args = "/c \"\"" + _python + "\" \"" + _runHerby + "\" >> \"" + _certLog + "\" 2>&1\"";
            var psi = new ProcessStartInfo("cmd.exe", args);
            psi.WorkingDirectory = _root;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            Log(LogLevel.Info, "اجرای سرور و نگهبان در پس‌زمینه...");
            try { Process.Start(psi); }
            catch (Exception ex) { Log(LogLevel.Error, "خطا در اجرای سرور: " + ex.Message); return; }

            bool up = false;
            for (int i = 0; i < 45; i++)
            {
                Thread.Sleep(1000);
                if (CheckServer(out detail))
                {
                    up = true;
                    Log(LogLevel.Success, "سرور بالا آمد: " + detail);
                    break;
                }
            }
            if (!up) Log(LogLevel.Warn, "سرور در ۴۵ ثانیه پاسخ نداد؛ لاگ " + _certLog + " را بررسی کنید.");
        }

        private void EnsureBridge()
        {
            string detail;
            if (CheckBridge(out detail))
            {
                Log(LogLevel.Muted, "پل ایتا از قبل فعال است؛ " + detail);
                return;
            }
            var state = ReadBridgeState();
            long pid = state == null ? 0 : StatePid(state);
            string status = state == null ? "" : StateText(state, "status");
            if (ProcessAlive(pid) && status != "stopped" && status != "error")
            {
                Log(LogLevel.Muted, "پل ایتا در حال اجرا/راه‌اندازی است؛ " + BridgeLabel(status));
                return;
            }
            Log(LogLevel.Info, "اجرای پل ایتا (headless)...");
            string helper = RunPythonHelper(
                "from dotenv import load_dotenv; load_dotenv(); from app.bot.services.eitaa_bridge import spawn_bridge; print(spawn_bridge(login=False, headed=False))",
                30000);
            Log(LogLevel.Muted, "نتیجهٔ اجرای پل: " + helper);

            for (int i = 0; i < 25; i++)
            {
                Thread.Sleep(1000);
                if (CheckBridge(out detail))
                {
                    Log(LogLevel.Success, "پل ایتا فعال شد: " + detail);
                    return;
                }
            }
            string finalDetail;
            CheckBridge(out finalDetail);
            Log(LogLevel.Warn, "پل هنوز در حالت فعال نرسیده: " + finalDetail);
        }

        private void StartInternal()
        {
            StartServerProcess();
            EnsureBridge();
        }

        private void OpenDashboard()
        {
            try { Process.Start(new ProcessStartInfo(_apiBase + "/dashboard") { UseShellExecute = true }); }
            catch (Exception ex) { Log(LogLevel.Error, "خطا در باز کردن داشبورد: " + ex.Message); }
        }

        // Accessors used by the read-only self-test (kept read-only: no UI, no stop/start).
        internal string RootPath { get { return _root; } }
        internal int PortNumber { get { return _port; } }
        internal bool CheckServerPublic(out string d) { return CheckServer(out d); }
        internal bool CheckBridgePublic(out string d) { return CheckBridge(out d); }
        internal bool CheckOllamaPublic(out string d) { return CheckOllama(out d); }

        // -------------------------------------------------------------
        //  Read-only self-test (no start/stop, no UI shown)
        // -------------------------------------------------------------
        internal static Dictionary<string, string> SelfTestData(string root, bool offline)
        {
            var d = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            MainForm form = null;
            try
            {
                form = new MainForm(root);
                d["version"] = Version;
                d["mode"] = offline ? "offline" : "full";
                d["timestamp"] = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss");
                d["root"] = root;
                d["env_file_exists"] = File.Exists(Path.Combine(root, ".env")) ? "True" : "False";
                d["python_exists"] = File.Exists(form._python) ? "True" : "False";
                d["run_herby_exists"] = File.Exists(form._runHerby) ? "True" : "False";
                d["logs_writable"] = CanWrite(Path.Combine(root, "logs")) ? "True" : "False";
                d["api_base"] = form._apiBase;
                d["api_port"] = form.PortNumber.ToString();
                d["ollama_base"] = form._ollamaBase;
                d["ollama_model"] = form._ollamaModel;
                d["ollama_enabled"] = form._ollamaEnabled ? "True" : "False";
                d["ui_construct"] = "ok";

                if (offline)
                {
                    d["server_check"] = "skipped";
                    d["server_ok"] = "skipped";
                    d["server_detail"] = "skipped (offline)";
                    d["bridge_check"] = "skipped";
                    d["bridge_ok"] = "skipped";
                    d["bridge_detail"] = "skipped (offline)";
                    d["ollama_check"] = "skipped";
                    d["ollama_ok"] = "skipped";
                    d["ollama_detail"] = "skipped (offline)";
                    d["critical_ok"] = "skipped";
                    d["all_ok"] = "skipped";
                    d["result"] = "offline";
                }
                else
                {
                    string sd, bd, od;
                    bool serverOk = form.CheckServerPublic(out sd);
                    bool bridgeOk = form.CheckBridgePublic(out bd);
                    bool ollamaOk = form.CheckOllamaPublic(out od);
                    d["server_ok"] = serverOk ? "True" : "False";
                    d["server_detail"] = sd;
                    d["bridge_ok"] = bridgeOk ? "True" : "False";
                    d["bridge_detail"] = bd;
                    d["ollama_ok"] = ollamaOk ? "True" : "False";
                    d["ollama_detail"] = od;
                    d["critical_ok"] = (serverOk && bridgeOk) ? "True" : "False";
                    d["all_ok"] = (serverOk && bridgeOk && ollamaOk) ? "True" : "False";
                    d["result"] = (serverOk && bridgeOk && ollamaOk) ? "PASS" : (serverOk && bridgeOk ? "DEGRADED" : "FAIL");
                }
            }
            catch (Exception ex)
            {
                d["result"] = "ERROR";
                d["error"] = ex.GetType().Name + ": " + ex.Message;
            }
            finally
            {
                if (form != null) { try { form.Dispose(); } catch { } }
            }
            return d;
        }

        private static bool CanWrite(string dir)
        {
            try
            {
                Directory.CreateDirectory(dir);
                string probe = Path.Combine(dir, ".herby_control_write_test");
                File.WriteAllText(probe, "ok");
                File.Delete(probe);
                return true;
            }
            catch { return false; }
        }

        internal static string SelfTestText(Dictionary<string, string> data)
        {
            var sb = new StringBuilder();
            sb.AppendLine("herby_control_selftest");
            foreach (var kv in data) sb.AppendLine(kv.Key + "=" + kv.Value);
            return sb.ToString();
        }
    }

    internal static class Program
    {
        private static string ArgValue(string[] args, string name)
        {
            if (args == null) return null;
            for (int i = 0; i < args.Length - 1; i++)
                if (string.Equals(args[i], name, StringComparison.OrdinalIgnoreCase))
                    return args[i + 1];
            return null;
        }

        private static bool HasFlag(string[] args, string name)
        {
            if (args == null) return false;
            return args.Any(a => string.Equals(a, name, StringComparison.OrdinalIgnoreCase));
        }

        private static string Usage()
        {
            var sb = new StringBuilder();
            sb.AppendLine("HerbyControl " + MainForm.Version + " — local Herby control panel");
            sb.AppendLine();
            sb.AppendLine("  HerbyControl.exe                        open the panel");
            sb.AppendLine("  HerbyControl.exe --selftest             read-only checks -> logs\\herby_control_selftest.{txt,json}");
            sb.AppendLine("  HerbyControl.exe --selftest --offline   filesystem/env only (no network probes)");
            sb.AppendLine("       --root <dir>   override the project root");
            sb.AppendLine("       --out <dir>    where to write the self-test files");
            sb.AppendLine("  HerbyControl.exe --version              print version");
            sb.AppendLine("  HerbyControl.exe --help                 show this help");
            return sb.ToString();
        }

        [STAThread]
        static int Main(string[] args)
        {
            string root = ArgValue(args, "--root");
            if (string.IsNullOrEmpty(root))
                root = Environment.GetEnvironmentVariable("HERBY_CONTROL_ROOT");
            if (string.IsNullOrEmpty(root))
                root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            root = root.TrimEnd('\\');

            if (HasFlag(args, "--version"))
            {
                Console.WriteLine("HerbyControl " + MainForm.Version);
                return 0;
            }
            if (HasFlag(args, "--help") || HasFlag(args, "-h") || HasFlag(args, "/?"))
            {
                Console.WriteLine(Usage());
                return 0;
            }

            bool selftest = HasFlag(args, "--selftest");
            bool offline = HasFlag(args, "--offline");

            if (selftest)
            {
                string outDir = ArgValue(args, "--out");
                if (string.IsNullOrEmpty(outDir)) outDir = Path.Combine(root, "logs");
                try
                {
                    var data = MainForm.SelfTestData(root, offline);
                    string text = MainForm.SelfTestText(data);

                    Directory.CreateDirectory(outDir);
                    File.WriteAllText(Path.Combine(outDir, "herby_control_selftest.txt"), text, new UTF8Encoding(false));

                    var ser = new JavaScriptSerializer();
                    File.WriteAllText(Path.Combine(outDir, "herby_control_selftest.json"),
                        ser.Serialize(data), new UTF8Encoding(false));

                    Console.WriteLine(text);
                    return data.ContainsKey("result") && data["result"] == "ERROR" ? 1 : 0;
                }
                catch (Exception ex)
                {
                    try
                    {
                        Directory.CreateDirectory(outDir);
                        File.WriteAllText(Path.Combine(outDir, "herby_control_selftest.txt"), "ERROR " + ex, new UTF8Encoding(false));
                    }
                    catch { }
                    Console.WriteLine("ERROR " + ex);
                    return 1;
                }
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm(root));
            return 0;
        }
    }
}
