// MONOMATTE.exe: installa MONOMATTE la prima volta e lo avvia senza finestra della console.
// Lo compila tools/build_launcher.py con il csc.exe di .NET Framework 4 (C# 5, presente su ogni Windows 10/11).
//
//  - Nella cartella di MONOMATTE (accanto ad app.py) avvia l'app. Se l'ambiente Python manca o è incompleto
//    (.venv\.monomatte-ok assente) apre prima la finestra di installazione, che esegue install.ps1.
//  - Altrove, con il pacchetto incorporato (il MONOMATTE.exe scaricato dalla Release): copia i file in
//    %LOCALAPPDATA%\Programs\MONOMATTE, crea i collegamenti su Desktop e Start e la voce in «App installate»,
//    poi passa all'exe installato. Se MONOMATTE è già installato apre direttamente quello.
//  - --disinstalla: toglie programma, ambiente Python e modelli dalla cartella, i collegamenti e la voce.
//  - --silenzioso (o MONOMATTE_SILENZIOSO=1): nessuna domanda né finestra di messaggio.
//
// Variabili per i collaudi: MONOMATTE_INSTALL_DIR (cartella di installazione), MONOMATTE_SHORTCUT_DIR (cartella al
// posto di Desktop e Start), MONOMATTE_UNINSTALL_KEY (nome della voce in «App installate»), MONOMATTE_PYTHON (Python
// già pronto: salta l'installazione e, senza MONOMATTE_UNINSTALL_KEY, non registra nulla), MONOMATTE_INSTALL_PS1
// (script al posto di install.ps1).
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

namespace Monomatte
{
    static class Program
    {
        internal static bool Silent;
        internal static string ExePath;
        internal static string ExeDir;

        [STAThread]
        static int Main(string[] argv)
        {
            ExePath = Assembly.GetExecutingAssembly().Location;
            ExeDir = Path.GetDirectoryName(ExePath);
            List<string> args = new List<string>(argv);
            Silent = Util.Take(args, "--silenzioso") || Util.Env("MONOMATTE_SILENZIOSO") == "1";
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            try
            {
                string from = Util.TakeValue(args, "--disinstalla-da");
                if (from != null)
                {
                    int pid;
                    int.TryParse(Util.TakeValue(args, "--attendi") ?? "0", out pid);
                    return Uninstaller.Run(from, pid);
                }
                if (Util.Take(args, "--disinstalla"))
                    return Uninstaller.Start(ExeDir);
                if (Installation.IsInstallation(ExeDir))
                    return Launcher.Run(ExeDir, args);
                if (Payload.Present())
                    return Installer.Run(args);
                Ui.Error("Questo MONOMATTE.exe non contiene il programma e non si trova nella cartella di MONOMATTE.\n\n" +
                         "Scarica MONOMATTE.exe dalla pagina delle release:\n" + Util.ReleasesUrl);
                return 2;
            }
            catch (Exception e)
            {
                Log.Write("ERRORE: " + e);
                Ui.Error("Errore imprevisto: " + e.Message + "\n\nDettagli nel registro:\n" + Log.FilePath);
                return 1;
            }
        }
    }

    // ------------------------------------------------------------------------------------------- utilità

    static class Util
    {
        internal const string ReleasesUrl = "https://github.com/AronForti/MONOMATTE/releases/latest";

        internal static string Env(string name)
        {
            string v = Environment.GetEnvironmentVariable(name);
            return string.IsNullOrEmpty(v) ? null : v;
        }

        internal static bool Take(List<string> args, string flag)
        {
            int i = args.FindIndex(a => string.Equals(a, flag, StringComparison.OrdinalIgnoreCase));
            if (i < 0) return false;
            args.RemoveAt(i);
            return true;
        }

        internal static string TakeValue(List<string> args, string flag)
        {
            int i = args.FindIndex(a => string.Equals(a, flag, StringComparison.OrdinalIgnoreCase));
            if (i < 0 || i + 1 >= args.Count) return null;
            string v = args[i + 1];
            args.RemoveRange(i, 2);
            return v;
        }

        // Argomento per la riga di comando di Windows (regole di CommandLineToArgvW).
        internal static string Quote(string a)
        {
            if (a.Length > 0 && a.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) return a;
            StringBuilder sb = new StringBuilder("\"");
            int bs = 0;
            foreach (char c in a)
            {
                if (c == '\\') { bs++; continue; }
                if (c == '"') { sb.Append('\\', bs * 2 + 1); sb.Append('"'); bs = 0; continue; }
                sb.Append('\\', bs); bs = 0; sb.Append(c);
            }
            sb.Append('\\', bs * 2);
            sb.Append('"');
            return sb.ToString();
        }

        internal static string JoinArgs(IEnumerable<string> args)
        {
            StringBuilder sb = new StringBuilder();
            foreach (string a in args) { sb.Append(' '); sb.Append(Quote(a)); }
            return sb.ToString();
        }

        internal static bool SamePath(string a, string b)
        {
            if (string.IsNullOrEmpty(a) || string.IsNullOrEmpty(b)) return false;
            try
            {
                return string.Equals(Path.GetFullPath(a).TrimEnd('\\'), Path.GetFullPath(b).TrimEnd('\\'),
                                     StringComparison.OrdinalIgnoreCase);
            }
            catch (Exception) { return false; }
        }

        internal static string Sha256(string file)
        {
            using (SHA256 sha = SHA256.Create())
            using (FileStream fs = File.OpenRead(file))
            {
                byte[] h = sha.ComputeHash(fs);
                StringBuilder sb = new StringBuilder();
                foreach (byte b in h) sb.Append(b.ToString("x2"));
                return sb.ToString();
            }
        }

        internal static string HashName(string s)
        {
            using (SHA1 sha = SHA1.Create())
            {
                byte[] h = sha.ComputeHash(Encoding.UTF8.GetBytes(s.ToLowerInvariant().TrimEnd('\\')));
                StringBuilder sb = new StringBuilder();
                for (int i = 0; i < 8; i++) sb.Append(h[i].ToString("x2"));
                return sb.ToString();
            }
        }

        internal static string FormatGb(long bytes)
        {
            return (bytes / 1073741824.0).ToString("0.0", CultureInfo.GetCultureInfo("it-IT")) + " GB";
        }

        internal static Icon AppIcon()
        {
            try { return Icon.ExtractAssociatedIcon(Program.ExePath); }
            catch (Exception) { return null; }
        }
    }

    static class Log
    {
        static readonly object Lock = new object();
        internal static string FilePath = Path.Combine(Path.GetTempPath(), "MONOMATTE-avvio.log");

        internal static void Init(string path, bool truncate)
        {
            FilePath = path;
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                if (truncate) File.WriteAllText(path, "", new UTF8Encoding(false));
            }
            catch (Exception) { }
        }

        internal static void Write(string msg)
        {
            Raw(DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " [MONOMATTE.exe] " + msg);
        }

        internal static void Raw(string line)
        {
            lock (Lock)
            {
                try { File.AppendAllText(FilePath, line + Environment.NewLine, new UTF8Encoding(false)); }
                catch (Exception) { }
            }
        }
    }

    static class Ui
    {
        internal static void Error(string msg)
        {
            Log.Write(msg.Replace("\n", " "));
            if (!Program.Silent) MessageBox.Show(msg, "MONOMATTE", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }

        internal static void Info(string msg)
        {
            Log.Write(msg.Replace("\n", " "));
            if (!Program.Silent) MessageBox.Show(msg, "MONOMATTE", MessageBoxButtons.OK, MessageBoxIcon.Information);
        }

        internal static bool Ask(string msg)
        {
            if (Program.Silent) return true;
            return MessageBox.Show(msg, "MONOMATTE", MessageBoxButtons.YesNo, MessageBoxIcon.Question,
                                   MessageBoxDefaultButton.Button2) == DialogResult.Yes;
        }
    }

    // Colori dell'interfaccia di MONOMATTE
    static class Theme
    {
        internal static readonly Color Back = Color.FromArgb(14, 15, 18);
        internal static readonly Color Panel = Color.FromArgb(8, 9, 11);
        internal static readonly Color Line = Color.FromArgb(42, 47, 60);
        internal static readonly Color Text = Color.FromArgb(232, 232, 232);
        internal static readonly Color Muted = Color.FromArgb(154, 160, 166);
        internal static readonly Color Green = Color.FromArgb(117, 243, 72);
        internal static readonly Color Warn = Color.FromArgb(255, 176, 64);
        internal static readonly Color Bad = Color.FromArgb(255, 99, 99);

        internal static Button MakeButton(string text, bool primary)
        {
            Button b = new Button();
            b.Text = text;
            b.AutoSize = true;
            b.MinimumSize = new Size(112, 32);
            b.Padding = new Padding(10, 2, 10, 2);
            b.FlatStyle = FlatStyle.Flat;
            b.FlatAppearance.BorderColor = primary ? Green : Line;
            b.BackColor = primary ? Green : Color.FromArgb(28, 31, 38);
            b.ForeColor = primary ? Color.Black : Text;
            b.Font = new Font("Segoe UI", 9.75f, primary ? FontStyle.Bold : FontStyle.Regular);
            b.Margin = new Padding(8, 0, 0, 0);
            b.UseVisualStyleBackColor = false;
            return b;
        }

        internal static Label MakeLabel(string text, float size, FontStyle style, Color color)
        {
            Label l = new Label();
            l.Text = text;
            l.AutoSize = true;
            l.Font = new Font("Segoe UI", size, style);
            l.ForeColor = color;
            l.Margin = new Padding(0, 0, 0, 8);
            return l;
        }

        internal static void Setup(Form f, string title, int width)
        {
            f.Text = title;
            f.AutoScaleDimensions = new SizeF(96f, 96f);
            f.AutoScaleMode = AutoScaleMode.Dpi;
            f.BackColor = Back;
            f.ForeColor = Text;
            f.Font = new Font("Segoe UI", 9.75f);
            f.FormBorderStyle = FormBorderStyle.FixedSingle;
            f.MaximizeBox = false;
            f.StartPosition = FormStartPosition.CenterScreen;
            f.ClientSize = new Size(width + 48, 200);
            f.Padding = new Padding(24, 20, 24, 18);
            Icon ic = Util.AppIcon();
            if (ic != null) f.Icon = ic;
        }

        // Dimensiona la finestra sul contenuto (un pannello che si autodimensiona) più i margini.
        internal static void Fit(Form f, Control content)
        {
            content.Location = new Point(f.Padding.Left, f.Padding.Top);
            f.Controls.Add(content);
            Size s = content.GetPreferredSize(Size.Empty);
            f.ClientSize = new Size(s.Width + f.Padding.Horizontal, s.Height + f.Padding.Vertical);
        }
    }

    // ------------------------------------------------------------------------------------------- installazione

    static class Installation
    {
        internal static bool IsInstallation(string dir)
        {
            return File.Exists(Path.Combine(dir, "app.py")) && File.Exists(Path.Combine(dir, "monomatte", "__init__.py"));
        }

        internal static bool IsDevCheckout(string dir)
        {
            string g = Path.Combine(dir, ".git");
            return Directory.Exists(g) || File.Exists(g);
        }

        // Collaudi: con MONOMATTE_PYTHON e senza MONOMATTE_UNINSTALL_KEY non si toccano registro e collegamenti veri.
        internal static bool RegistrationAllowed(string dir)
        {
            if (IsDevCheckout(dir)) return false;
            return Util.Env("MONOMATTE_PYTHON") == null || Util.Env("MONOMATTE_UNINSTALL_KEY") != null;
        }

        internal static string DefaultDir()
        {
            string o = Util.Env("MONOMATTE_INSTALL_DIR");
            if (o != null) return Path.GetFullPath(o);
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "MONOMATTE");
        }

        internal static string Version(string dir)
        {
            try
            {
                string t = File.ReadAllText(Path.Combine(dir, "monomatte", "__init__.py"));
                Match m = Regex.Match(t, "^__version__\\s*=\\s*[\"']([^\"']+)[\"']", RegexOptions.Multiline);
                return m.Success ? m.Groups[1].Value : "";
            }
            catch (Exception) { return ""; }
        }

        internal static string Exe(string dir) { return Path.Combine(dir, "MONOMATTE.exe"); }
    }

    static class Payload
    {
        const string Name = "payload.zip";
        const string Top = "MONOMATTE/";

        internal static bool Present()
        {
            return Assembly.GetExecutingAssembly().GetManifestResourceInfo(Name) != null;
        }

        static ZipArchive Open()
        {
            return new ZipArchive(Assembly.GetExecutingAssembly().GetManifestResourceStream(Name), ZipArchiveMode.Read);
        }

        static byte[] ReadAll(ZipArchiveEntry e)
        {
            using (Stream s = e.Open())
            using (MemoryStream ms = new MemoryStream())
            {
                s.CopyTo(ms);
                return ms.ToArray();
            }
        }

        static Dictionary<string, object> Manifest(ZipArchive zip, out byte[] raw)
        {
            ZipArchiveEntry e = zip.GetEntry(Top + "MANIFEST.json");
            if (e == null) throw new InvalidDataException("pacchetto incorporato senza MANIFEST.json");
            raw = ReadAll(e);
            return new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(Encoding.UTF8.GetString(raw));
        }

        internal static string Version()
        {
            using (ZipArchive zip = Open())
            {
                byte[] raw;
                object v;
                return Manifest(zip, out raw).TryGetValue("version", out v) ? Convert.ToString(v) : "";
            }
        }

        static bool SafeRel(string rel)
        {
            if (rel.Length == 0 || rel.StartsWith("/") || rel.Contains("\\") || rel.Contains(":")) return false;
            foreach (string part in rel.Split('/'))
                if (part.Length == 0 || part == "." || part == "..") return false;
            return true;
        }

        // Estrae il pacchetto in dest verificando ogni file con lo SHA-256 del manifest; MANIFEST.json va per ultimo.
        internal static int Extract(string dest)
        {
            using (ZipArchive zip = Open())
            {
                byte[] raw;
                Dictionary<string, object> man = Manifest(zip, out raw);
                Dictionary<string, object> files = man["files"] as Dictionary<string, object>;
                if (files == null) throw new InvalidDataException("MANIFEST.json senza elenco dei file");
                Directory.CreateDirectory(dest);
                int n = 0;
                foreach (ZipArchiveEntry e in zip.Entries)
                {
                    if (!e.FullName.StartsWith(Top)) throw new InvalidDataException("percorso inatteso: " + e.FullName);
                    string rel = e.FullName.Substring(Top.Length);
                    if (rel.Length == 0 || rel.EndsWith("/") || rel == "MANIFEST.json") continue;
                    if (!SafeRel(rel)) throw new InvalidDataException("percorso non ammesso: " + rel);
                    object want;
                    if (!files.TryGetValue(rel, out want)) throw new InvalidDataException("file fuori dal manifest: " + rel);
                    string target = Path.Combine(dest, rel.Replace('/', '\\'));
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    string tmp = target + ".mmnew";
                    using (Stream s = e.Open())
                    using (FileStream o = File.Create(tmp))
                        s.CopyTo(o);
                    if (Util.Sha256(tmp) != Convert.ToString(want).ToLowerInvariant())
                    {
                        File.Delete(tmp);
                        throw new InvalidDataException("file danneggiato nel pacchetto: " + rel);
                    }
                    if (File.Exists(target)) File.Delete(target);
                    File.Move(tmp, target);
                    n++;
                }
                if (n != files.Count) throw new InvalidDataException("pacchetto incompleto: " + n + " file su " + files.Count);
                File.WriteAllBytes(Path.Combine(dest, "MANIFEST.json"), raw);
                return n;
            }
        }
    }

    static class Registration
    {
        const string Root = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\";

        static string KeyPath { get { return Root + (Util.Env("MONOMATTE_UNINSTALL_KEY") ?? "MONOMATTE"); } }

        internal static string RegisteredDir()
        {
            using (RegistryKey k = Registry.CurrentUser.OpenSubKey(KeyPath))
                return k == null ? null : k.GetValue("InstallLocation") as string;
        }

        internal static void Register(string dir, bool shortcuts)
        {
            if (!Installation.RegistrationAllowed(dir)) return;
            string exe = Installation.Exe(dir);
            using (RegistryKey k = Registry.CurrentUser.CreateSubKey(KeyPath))
            {
                k.SetValue("DisplayName", "MONOMATTE");
                k.SetValue("DisplayVersion", Installation.Version(dir));
                k.SetValue("DisplayIcon", exe + ",0");
                k.SetValue("Publisher", "MONOMATTE");
                k.SetValue("InstallLocation", dir);
                k.SetValue("UninstallString", Util.Quote(exe) + " --disinstalla");
                k.SetValue("QuietUninstallString", Util.Quote(exe) + " --disinstalla --silenzioso");
                k.SetValue("URLInfoAbout", "https://github.com/AronForti/MONOMATTE");
                k.SetValue("InstallDate", DateTime.Now.ToString("yyyyMMdd"));
                k.SetValue("NoModify", 1, RegistryValueKind.DWord);
                k.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            }
            Log.Write("registrato in «App installate»: " + dir);
            if (shortcuts) Shortcuts.Create(dir);
        }

        // Ad ogni avvio: prima volta in questa cartella (es. dopo l'aggiornamento da una versione col .bat) registra e
        // crea i collegamenti; se la cartella è già registrata aggiorna solo la versione.
        internal static void EnsureRegistered(string dir)
        {
            if (!Installation.RegistrationAllowed(dir)) return;
            string reg = RegisteredDir();
            if (reg == null || !Installation.IsInstallation(reg))
            {
                Register(dir, true);
                return;
            }
            if (!Util.SamePath(reg, dir)) return;
            using (RegistryKey k = Registry.CurrentUser.OpenSubKey(KeyPath, true))
            {
                string v = Installation.Version(dir);
                if (k != null && (k.GetValue("DisplayVersion") as string) != v) k.SetValue("DisplayVersion", v);
            }
        }

        internal static void Unregister(string dir)
        {
            if (!Util.SamePath(RegisteredDir(), dir)) return;
            Registry.CurrentUser.DeleteSubKeyTree(KeyPath, false);
            Log.Write("voce «App installate» tolta");
        }
    }

    static class Shortcuts
    {
        static string[] Dirs()
        {
            string o = Util.Env("MONOMATTE_SHORTCUT_DIR");
            if (o != null) return new[] { Path.Combine(o, "Desktop"), Path.Combine(o, "Start") };
            return new[] { Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory),
                           Environment.GetFolderPath(Environment.SpecialFolder.Programs) };
        }

        static object Call(object o, string name, BindingFlags how, params object[] a)
        {
            return o.GetType().InvokeMember(name, how, null, o, a);
        }

        internal static void Create(string dir)
        {
            string exe = Installation.Exe(dir);
            foreach (string d in Dirs())
            {
                if (string.IsNullOrEmpty(d)) continue;
                string lnk = Path.Combine(d, "MONOMATTE.lnk");
                object shell = null, sc = null;
                try
                {
                    Directory.CreateDirectory(d);
                    shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
                    sc = Call(shell, "CreateShortcut", BindingFlags.InvokeMethod, lnk);
                    Call(sc, "TargetPath", BindingFlags.SetProperty, exe);
                    Call(sc, "WorkingDirectory", BindingFlags.SetProperty, dir);
                    Call(sc, "IconLocation", BindingFlags.SetProperty, exe + ",0");
                    Call(sc, "Description", BindingFlags.SetProperty, "MONOMATTE - scontorno video");
                    Call(sc, "Save", BindingFlags.InvokeMethod);
                    Log.Write("collegamento creato: " + lnk);
                }
                catch (Exception e) { Log.Write("collegamento non creato (" + lnk + "): " + e.Message); }
                finally
                {
                    if (sc != null) Marshal.FinalReleaseComObject(sc);
                    if (shell != null) Marshal.FinalReleaseComObject(shell);
                }
            }
        }

        static string Target(string lnk)
        {
            object shell = null, sc = null;
            try
            {
                shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
                sc = Call(shell, "CreateShortcut", BindingFlags.InvokeMethod, lnk);
                return Call(sc, "TargetPath", BindingFlags.GetProperty) as string;
            }
            catch (Exception) { return null; }
            finally
            {
                if (sc != null) Marshal.FinalReleaseComObject(sc);
                if (shell != null) Marshal.FinalReleaseComObject(shell);
            }
        }

        internal static void Remove(string dir)
        {
            string exe = Installation.Exe(dir);
            foreach (string d in Dirs())
            {
                if (string.IsNullOrEmpty(d)) continue;
                string lnk = Path.Combine(d, "MONOMATTE.lnk");
                if (!File.Exists(lnk) || !Util.SamePath(Target(lnk), exe)) continue;
                try { File.Delete(lnk); Log.Write("collegamento tolto: " + lnk); }
                catch (Exception e) { Log.Write("collegamento non tolto (" + lnk + "): " + e.Message); }
            }
        }
    }

    static class Installer
    {
        internal static int Run(List<string> args)
        {
            Log.Init(Path.Combine(Path.GetTempPath(), "MONOMATTE-installazione.log"), false);
            string dir = Installation.DefaultDir();
            string exe = Installation.Exe(dir);
            string version = Payload.Version();
            Log.Write("installatore v" + version + " -> " + dir);
            bool installed = Installation.IsInstallation(dir) && File.Exists(exe) &&
                             File.Exists(Path.Combine(dir, "MANIFEST.json"));
            if (!installed)
            {
                if (!Program.Silent)
                {
                    using (WelcomeForm f = new WelcomeForm(dir, version))
                        if (f.ShowDialog() != DialogResult.OK) { Log.Write("installazione annullata"); return 1; }
                }
                int n = Payload.Extract(dir);
                Log.Write("estratti " + n + " file in " + dir);
            }
            else
            {
                Log.Write("già installato (v" + Installation.Version(dir) + "): apro quello");
            }
            Registration.Register(dir, true);
            // L'exe installato prepara l'ambiente Python (finestra di avanzamento) e apre MONOMATTE.
            List<string> pass = new List<string>(args);
            if (Program.Silent) pass.Add("--silenzioso");
            ProcessStartInfo psi = new ProcessStartInfo(exe, Util.JoinArgs(pass).TrimStart());
            psi.WorkingDirectory = dir;
            psi.UseShellExecute = false;
            Process.Start(psi);
            return 0;
        }
    }

    class WelcomeForm : Form
    {
        internal WelcomeForm(string dir, string version)
        {
            Theme.Setup(this, "Installa MONOMATTE", 560);
            FlowLayoutPanel col = new FlowLayoutPanel();
            col.FlowDirection = FlowDirection.TopDown;
            col.WrapContents = false;
            col.AutoSize = true;
            col.AutoSizeMode = AutoSizeMode.GrowAndShrink;

            col.Controls.Add(Theme.MakeLabel("MONOMATTE  v" + version, 15f, FontStyle.Bold, Theme.Text));
            col.Controls.Add(Theme.MakeLabel("Scontorno video in locale, dal girato al matte per il compositing.", 9.75f,
                                             FontStyle.Regular, Theme.Muted));
            Label where = Theme.MakeLabel("Verrà installato in:\n" + dir, 9.75f, FontStyle.Regular, Theme.Text);
            where.MaximumSize = new Size(560, 0);
            where.Margin = new Padding(0, 10, 0, 10);
            col.Controls.Add(where);
            Label info = Theme.MakeLabel(
                "Dopo la copia dei file prepara Python, PyTorch e ffmpeg: se sono già sul PC nella versione giusta " +
                "(per esempio da ComfyUI) usa quelli, altrimenti li scarica, circa 4 GB, da 10 a 30 minuti secondo " +
                "la connessione. I modelli li scegli dopo, alla prima apertura. Crea un collegamento sul Desktop e " +
                "nel menu Start; si disinstalla da Impostazioni > App installate.", 9.75f, FontStyle.Regular, Theme.Muted);
            info.MaximumSize = new Size(560, 0);
            col.Controls.Add(info);

            foreach (string w in Warnings(dir))
            {
                Label l = Theme.MakeLabel("⚠  " + w, 9.75f, FontStyle.Regular, Theme.Warn);
                l.MaximumSize = new Size(560, 0);
                col.Controls.Add(l);
            }

            FlowLayoutPanel buttons = new FlowLayoutPanel();
            buttons.FlowDirection = FlowDirection.RightToLeft;
            buttons.AutoSize = true;
            buttons.Margin = new Padding(0, 14, 0, 0);
            buttons.MinimumSize = new Size(560, 0);
            Button ok = Theme.MakeButton("Installa", true);
            Button cancel = Theme.MakeButton("Annulla", false);
            ok.DialogResult = DialogResult.OK;
            cancel.DialogResult = DialogResult.Cancel;
            buttons.Controls.Add(ok);
            buttons.Controls.Add(cancel);
            col.Controls.Add(buttons);
            Theme.Fit(this, col);
            AcceptButton = ok;
            CancelButton = cancel;
        }

        static List<string> Warnings(string dir)
        {
            List<string> w = new List<string>();
            try
            {
                DriveInfo drive = new DriveInfo(Path.GetPathRoot(dir));
                if (drive.AvailableFreeSpace < 15L * 1073741824)
                    w.Add("Spazio libero su " + drive.Name.TrimEnd('\\') + ": " + Util.FormatGb(drive.AvailableFreeSpace) +
                          ". Ne servono almeno 15 GB (ambiente Python ora, modelli alla prima apertura).");
            }
            catch (Exception) { }
            if (!File.Exists(Path.Combine(Environment.SystemDirectory, "nvidia-smi.exe")))
                w.Add("Non trovo il driver NVIDIA: MONOMATTE ha bisogno di una scheda video NVIDIA con driver aggiornato.");
            return w;
        }
    }

    // ------------------------------------------------------------------------------------------- avvio

    static class Launcher
    {
        internal static string MutexName(string dir) { return @"Local\MONOMATTE-" + Util.HashName(dir); }

        internal static int Run(string dir, List<string> args)
        {
            bool owned;
            using (Mutex m = new Mutex(true, MutexName(dir), out owned))
            {
                if (!owned)
                {
                    // MONOMATTE è già aperto (o si sta installando) da questa cartella: lo porto davanti.
                    Native.FocusExisting();
                    return 0;
                }
                try { return RunOwned(dir, args); }
                finally { m.ReleaseMutex(); }
            }
        }

        static int RunOwned(string dir, List<string> args)
        {
            string temp = Path.Combine(dir, "temp");
            Log.Init(Path.Combine(temp, "avvio.log"), true);
            Log.Write("avvio da " + dir + " (MONOMATTE v" + Installation.Version(dir) + ")");
            CleanupOldExe(dir);
            try { Registration.EnsureRegistered(dir); }
            catch (Exception e) { Log.Write("registrazione non riuscita: " + e.Message); }

            string pyEnv = Util.Env("MONOMATTE_PYTHON");
            string py = pyEnv ?? Path.Combine(dir, @".venv\Scripts\python.exe");
            string ok = (pyEnv != null && Util.Env("MONOMATTE_INSTALL_PS1") == null)
                ? pyEnv : Path.Combine(dir, @".venv\.monomatte-ok");
            string reason = null;
            if (ok != pyEnv && File.Exists(ok))
            {
                // PyTorch o ffmpeg presi da un altro programma: se nel frattempo li ha tolti o cambiati, si rifà
                // l'installazione (install.ps1 li riscarica o ne trova altri).
                reason = Shared.Missing(dir);
                if (reason != null)
                {
                    Log.Write(reason);
                    try { File.Delete(ok); } catch (Exception) { }
                }
            }
            if (!File.Exists(ok))
            {
                Log.Write("ambiente Python da preparare (" + ok + " assente)");
                using (InstallForm f = new InstallForm(dir, ok, reason))
                {
                    Application.Run(f);
                    if (!f.Succeeded) return 1;
                }
            }
            return StartApp(dir, py, args);
        }

        static void CleanupOldExe(string dir)
        {
            try
            {
                foreach (string f in Directory.GetFiles(dir, "MONOMATTE.exe.old-*"))
                {
                    try { File.Delete(f); } catch (Exception) { }
                }
            }
            catch (Exception) { }
        }

        static int StartApp(string dir, string py, List<string> args)
        {
            if (!File.Exists(py))
            {
                Ui.Error("Non trovo Python di MONOMATTE:\n" + py + "\n\nRiapri MONOMATTE per rifare l'installazione.");
                try { File.Delete(Path.Combine(dir, @".venv\.monomatte-ok")); } catch (Exception) { }
                return 1;
            }
            ProcessStartInfo psi = new ProcessStartInfo(py, "app.py" + Util.JoinArgs(args));
            psi.WorkingDirectory = dir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = new UTF8Encoding(false);
            psi.StandardErrorEncoding = new UTF8Encoding(false);
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            psi.EnvironmentVariables["PYTHONUNBUFFERED"] = "1";
            psi.EnvironmentVariables["MONOMATTE_LAUNCHER_PID"] = Process.GetCurrentProcess().Id.ToString();
            Queue<string> tail = new Queue<string>();
            object tl = new object();
            DataReceivedEventHandler sink = (s, e) =>
            {
                if (e.Data == null) return;
                Log.Raw(e.Data);
                lock (tl) { tail.Enqueue(e.Data); while (tail.Count > 12) tail.Dequeue(); }
            };
            Log.Write("avvio " + py + " app.py");
            using (Process p = Process.Start(psi))
            {
                p.OutputDataReceived += sink;
                p.ErrorDataReceived += sink;
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
                p.WaitForExit();
                p.WaitForExit();          // svuota le code dell'output asincrono
                int code = p.ExitCode;
                Log.Write("MONOMATTE chiuso (codice " + code + ")");
                if (code != 0 && !Program.Silent)
                {
                    string last;
                    lock (tl) last = string.Join("\n", tail.ToArray());
                    DialogResult r = MessageBox.Show(
                        "MONOMATTE si è chiuso con un errore (codice " + code + ").\n\nUltime righe:\n" + last +
                        "\n\nVuoi aprire il registro completo?", "MONOMATTE", MessageBoxButtons.YesNo, MessageBoxIcon.Error);
                    if (r == DialogResult.Yes)
                    {
                        try { Process.Start("notepad.exe", Util.Quote(Log.FilePath)); } catch (Exception) { }
                    }
                }
                return code;
            }
        }
    }

    // PyTorch e ffmpeg che install.ps1 ha preso da un altro programma invece di scaricarli: i percorsi stanno in
    // .venv\.monomatte-pytorch-condiviso (righe controlla=, da tools\pytorch_condiviso.py) e .tools\ffmpeg-esterno.txt.
    static class Shared
    {
        internal static string Missing(string dir)
        {
            try
            {
                string info = Path.Combine(dir, @".venv\.monomatte-pytorch-condiviso");
                if (File.Exists(info))
                {
                    foreach (string line in File.ReadAllLines(info, Encoding.UTF8))
                    {
                        if (!line.StartsWith("controlla=")) continue;
                        string p = line.Substring(10).Trim();
                        if (p.Length > 0 && !Directory.Exists(p) && !File.Exists(p))
                            return "La PyTorch che MONOMATTE usava da un altro programma non c'è più (" + p +
                                   "): la preparo di nuovo.";
                    }
                }
                string ext = Path.Combine(dir, @".tools\ffmpeg-esterno.txt");
                if (!File.Exists(Path.Combine(dir, @".tools\ffmpeg\bin\ffmpeg.exe")) && File.Exists(ext))
                {
                    string d = File.ReadAllText(ext, Encoding.UTF8).Trim();
                    if (!File.Exists(Path.Combine(d, "ffmpeg.exe")) || !File.Exists(Path.Combine(d, "ffprobe.exe")))
                        return "Il ffmpeg del PC che MONOMATTE usava non c'è più (" + d + "): lo preparo di nuovo.";
                }
            }
            catch (Exception e) { Log.Write("controllo di PyTorch e ffmpeg condivisi non riuscito: " + e.Message); }
            return null;
        }
    }

    // Finestra di installazione dell'ambiente Python: esegue install.ps1 e ne mostra l'avanzamento.
    class InstallForm : Form
    {
        static readonly string[][] Steps = {
            new[] { "Scarico uv", "4" }, new[] { "Scarico ffmpeg", "7" }, new[] { "ffmpeg gia", "7" },
            new[] { "Creo il venv", "10" }, new[] { "Cerco PyTorch", "12" }, new[] { "PyTorch", "14" },
            new[] { "Dipendenze", "62" }, new[] { "Codice dei motori", "86" }, new[] { "Codice ", "76" },
            new[] { "Tolgo il codice", "82" }, new[] { "Controllo", "92" }, new[] { "Installazione completata", "100" },
        };

        readonly string dir, okFile, logPath;
        readonly Label step, hint;
        readonly ProgressBar bar;
        readonly TextBox box;
        readonly Button retry, close, openLog;
        readonly System.Windows.Forms.Timer clock;
        Process proc;
        StreamWriter logw;
        DateTime stepStart;
        string stepText = "Preparazione";
        bool running, cancelled;
        internal bool Succeeded;

        internal InstallForm(string dir, string okFile, string reason)
        {
            this.dir = dir;
            this.okFile = okFile;
            logPath = Path.Combine(dir, "install_log.txt");
            Theme.Setup(this, "Installazione di MONOMATTE", 660);
            ClientSize = new Size(708, 470);

            TableLayoutPanel t = new TableLayoutPanel();
            t.Dock = DockStyle.Fill;
            t.ColumnCount = 1;
            t.RowCount = 6;
            t.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            t.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            t.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            t.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            t.RowStyles.Add(new RowStyle(SizeType.Percent, 100f));
            t.RowStyles.Add(new RowStyle(SizeType.AutoSize));

            t.Controls.Add(Theme.MakeLabel("Preparo MONOMATTE", 15f, FontStyle.Bold, Theme.Text));
            hint = Theme.MakeLabel(
                (reason != null ? reason + "\n" : "") +
                "Preparo Python, PyTorch e ffmpeg: uso quelli già sul PC se hanno la versione giusta, altrimenti li " +
                "scarico (circa 4 GB, da 10 a 30 minuti secondo la connessione). Se si interrompe, riapri MONOMATTE " +
                "e riprende da dove era arrivato. I modelli li scegli dopo, alla prima apertura.",
                9.75f, FontStyle.Regular, Theme.Muted);
            hint.MaximumSize = new Size(650, 0);
            t.Controls.Add(hint);
            step = Theme.MakeLabel("Preparazione…", 10.5f, FontStyle.Bold, Theme.Green);
            step.Margin = new Padding(0, 8, 0, 6);
            t.Controls.Add(step);
            bar = new ProgressBar();
            bar.Style = ProgressBarStyle.Continuous;
            bar.Maximum = 100;
            bar.Value = 2;
            bar.Dock = DockStyle.Fill;
            bar.Height = 10;
            bar.Margin = new Padding(0, 0, 0, 10);
            t.Controls.Add(bar);
            box = new TextBox();
            box.Multiline = true;
            box.ReadOnly = true;
            box.ScrollBars = ScrollBars.Vertical;
            box.WordWrap = true;
            box.Dock = DockStyle.Fill;
            box.BackColor = Theme.Panel;
            box.ForeColor = Theme.Muted;
            box.BorderStyle = BorderStyle.FixedSingle;
            box.Font = new Font("Consolas", 8.75f);
            t.Controls.Add(box);

            FlowLayoutPanel buttons = new FlowLayoutPanel();
            buttons.FlowDirection = FlowDirection.RightToLeft;
            buttons.AutoSize = true;
            buttons.Dock = DockStyle.Fill;
            buttons.Margin = new Padding(0, 12, 0, 0);
            close = Theme.MakeButton("Annulla", false);
            retry = Theme.MakeButton("Riprova", true);
            openLog = Theme.MakeButton("Apri registro", false);
            retry.Visible = false;
            close.Click += (s, e) => Close();
            retry.Click += (s, e) => StartInstall();
            openLog.Click += (s, e) => { try { Process.Start("notepad.exe", Util.Quote(logPath)); } catch (Exception) { } };
            buttons.Controls.Add(close);
            buttons.Controls.Add(retry);
            buttons.Controls.Add(openLog);
            t.Controls.Add(buttons);
            Controls.Add(t);

            clock = new System.Windows.Forms.Timer();
            clock.Interval = 1000;
            clock.Tick += (s, e) => ShowStep();
            Shown += (s, e) => StartInstall();
            FormClosing += OnClosing;
        }

        void ShowStep()
        {
            TimeSpan d = DateTime.Now - stepStart;
            step.Text = stepText + (running ? "   ·   " + ((int)d.TotalMinutes) + ":" + d.Seconds.ToString("00") : "");
        }

        void StartInstall()
        {
            string ps1 = Util.Env("MONOMATTE_INSTALL_PS1") ?? Path.Combine(dir, "install.ps1");
            string powershell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
            retry.Visible = false;
            close.Text = "Annulla";
            step.ForeColor = Theme.Green;
            bar.Value = 2;
            stepText = "Preparazione";
            stepStart = DateTime.Now;
            running = true;
            cancelled = false;
            box.AppendText("== install.ps1 (" + DateTime.Now.ToString("yyyy-MM-dd HH:mm") + ")" + Environment.NewLine);
            try
            {
                logw = new StreamWriter(new FileStream(logPath, FileMode.Append, FileAccess.Write, FileShare.ReadWrite),
                                        new UTF8Encoding(false));
                logw.AutoFlush = true;
                logw.WriteLine("=== " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " MONOMATTE.exe: installazione ===");
            }
            catch (Exception) { logw = null; }

            ProcessStartInfo psi = new ProcessStartInfo(powershell,
                "-NoProfile -ExecutionPolicy Bypass -File " + Util.Quote(ps1));
            psi.WorkingDirectory = dir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            Encoding oem = Encoding.GetEncoding(CultureInfo.CurrentCulture.TextInfo.OEMCodePage);
            psi.StandardOutputEncoding = oem;
            psi.StandardErrorEncoding = oem;
            try
            {
                proc = new Process();
                proc.StartInfo = psi;
                proc.EnableRaisingEvents = true;
                proc.OutputDataReceived += (s, e) => OnLine(e.Data);
                proc.ErrorDataReceived += (s, e) => OnLine(e.Data);
                proc.Exited += (s, e) => { try { BeginInvoke(new Action(OnExited)); } catch (Exception) { } };
                proc.Start();
                proc.BeginOutputReadLine();
                proc.BeginErrorReadLine();
                Log.Write("install.ps1 avviato (PID " + proc.Id + ")");
                clock.Start();
                ShowStep();
            }
            catch (Exception e)
            {
                running = false;
                OnLine("Impossibile avviare PowerShell: " + e.Message);
                Fail();
            }
        }

        void OnLine(string line)
        {
            if (line == null) return;
            if (logw != null) { try { lock (logw) logw.WriteLine(line); } catch (Exception) { } }
            try { BeginInvoke(new Action<string>(AddLine), line); } catch (Exception) { }
        }

        void AddLine(string line)
        {
            if (box.TextLength > 200000) box.Text = box.Text.Substring(box.TextLength - 100000);
            box.AppendText(line + Environment.NewLine);
            if (!line.StartsWith("== ") && !line.StartsWith("Installazione completata")) return;
            string s = line.StartsWith("== ") ? line.Substring(3) : line;
            foreach (string[] st in Steps)
            {
                if (!s.StartsWith(st[0])) continue;
                int v = int.Parse(st[1]);
                if (v > bar.Value) bar.Value = v;
                break;
            }
            stepText = s.Length > 80 ? s.Substring(0, 80) + "…" : s;
            stepStart = DateTime.Now;
            ShowStep();
        }

        void OnExited()
        {
            if (proc == null) return;
            proc.WaitForExit();
            int code = proc.ExitCode;
            proc.Dispose();
            proc = null;
            running = false;
            clock.Stop();
            Log.Write("install.ps1 terminato (codice " + code + ")");
            if (logw != null) { try { logw.WriteLine("=== codice di uscita " + code + " ==="); logw.Dispose(); } catch (Exception) { } logw = null; }
            if (cancelled) return;
            if (code == 0 && File.Exists(okFile))
            {
                Succeeded = true;
                bar.Value = 100;
                stepText = "Installazione completata: apro MONOMATTE";
                ShowStep();
                System.Windows.Forms.Timer t = new System.Windows.Forms.Timer();
                t.Interval = Program.Silent ? 200 : 900;
                t.Tick += (s, e) => { t.Stop(); Close(); };
                t.Start();
                return;
            }
            Fail();
        }

        void Fail()
        {
            step.ForeColor = Theme.Bad;
            stepText = "Installazione non riuscita";
            ShowStep();
            hint.Text = "Controlla la connessione a internet e premi Riprova: riprende da dove si era fermata. " +
                        "Il registro completo è in " + logPath;
            retry.Visible = true;
            close.Text = "Chiudi";
            if (Program.Silent) Close();
        }

        void OnClosing(object sender, FormClosingEventArgs e)
        {
            if (!running) return;
            if (!Ui.Ask("Interrompere l'installazione di MONOMATTE?\n\nPotrai riprenderla riaprendo MONOMATTE."))
            {
                e.Cancel = true;
                return;
            }
            cancelled = true;
            try
            {
                if (proc != null && !proc.HasExited)
                {
                    // install.ps1 avvia uv e altri processi: chiudo tutto l'albero partito da qui (per PID)
                    ProcessStartInfo k = new ProcessStartInfo("taskkill.exe", "/PID " + proc.Id + " /T /F");
                    k.CreateNoWindow = true;
                    k.UseShellExecute = false;
                    using (Process kp = Process.Start(k)) kp.WaitForExit(15000);
                }
            }
            catch (Exception) { }
            Log.Write("installazione interrotta dall'utente");
        }
    }

    // ------------------------------------------------------------------------------------------- disinstallazione

    static class Uninstaller
    {
        static readonly string[] Dirs = { ".venv", ".tools", "third_party", "temp", "_update", "_backup", "models", "__pycache__" };
        static readonly string[] Files = { "MANIFEST.json", "config.json", "monomatte.log", "install_log.txt", "MONOMATTE.exe" };

        static void InitLog() { Log.Init(Path.Combine(Path.GetTempPath(), "MONOMATTE-disinstallazione.log"), false); }

        // Fase 1 (dall'exe installato): controlli, conferma, poi una copia temporanea dell'exe fa il lavoro.
        internal static int Start(string dir)
        {
            InitLog();
            Log.Write("disinstallazione richiesta per " + dir);
            if (!Installation.IsInstallation(dir))
            {
                Ui.Error("Non trovo MONOMATTE in:\n" + dir);
                return 2;
            }
            if (Installation.IsDevCheckout(dir))
            {
                Ui.Error("Questa è una copia di sviluppo (git): non la disinstallo.");
                return 2;
            }
            if (Running(dir))
            {
                Ui.Error("MONOMATTE è aperto: chiudilo e riprova a disinstallarlo.");
                return 3;
            }
            long models = Native.TreeSize(Path.Combine(dir, "models"));
            string msg = "Disinstallo MONOMATTE?\n\nDalla cartella\n" + dir + "\nvengono tolti il programma, l'ambiente " +
                         "Python e i modelli scaricati" + (models > 0 ? " (" + Util.FormatGb(models) + ")" : "") + ".\n\n" +
                         "I video esportati accanto ai sorgenti non vengono toccati.";
            if (!Ui.Ask(msg)) { Log.Write("disinstallazione annullata"); return 1; }
            string copy = Path.Combine(Path.GetTempPath(), "MONOMATTE-disinstalla-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".exe");
            File.Copy(Program.ExePath, copy, true);
            ProcessStartInfo psi = new ProcessStartInfo(copy, "--disinstalla-da " + Util.Quote(dir) + " --attendi " +
                Process.GetCurrentProcess().Id + (Program.Silent ? " --silenzioso" : ""));
            psi.UseShellExecute = false;
            psi.WorkingDirectory = Path.GetTempPath();
            Process.Start(psi);
            return 0;
        }

        static bool Running(string dir)
        {
            Mutex m;
            if (Mutex.TryOpenExisting(Launcher.MutexName(dir), out m)) { m.Dispose(); return true; }
            string venv = Path.Combine(dir, ".venv") + "\\";
            foreach (Process p in Process.GetProcesses())
            {
                try
                {
                    string img = Native.ImagePath(p.Id);
                    if (img != null && img.StartsWith(venv, StringComparison.OrdinalIgnoreCase)) return true;
                }
                catch (Exception) { }
                finally { p.Dispose(); }
            }
            return false;
        }

        // Fase 2 (copia temporanea): aspetta la fine della fase 1, cancella, toglie collegamenti e voce, si autoelimina.
        internal static int Run(string dir, int waitPid)
        {
            InitLog();
            if (waitPid > 0)
            {
                try { using (Process p = Process.GetProcessById(waitPid)) p.WaitForExit(30000); }
                catch (Exception) { }
            }
            List<string> left = null;
            if (Program.Silent)
            {
                left = Remove(dir);
            }
            else
            {
                using (BusyForm f = new BusyForm("Disinstallo MONOMATTE…"))
                {
                    Thread th = new Thread(() =>
                    {
                        try { left = Remove(dir); }
                        catch (Exception e) { Log.Write("ERRORE: " + e); left = new List<string> { e.Message }; }
                        try { f.BeginInvoke(new Action(f.Close)); } catch (Exception) { }
                    });
                    th.IsBackground = true;
                    f.Shown += (s, e) => th.Start();
                    Application.Run(f);
                    th.Join();
                }
            }
            if (left.Count == 0)
                Ui.Info("MONOMATTE è stato disinstallato.");
            else
                Ui.Info("MONOMATTE è stato disinstallato.\n\nNella cartella\n" + dir + "\nrestano: " +
                        string.Join(", ", left.ToArray()) + ".");
            SelfDelete();
            return 0;
        }

        static List<string> Remove(string dir)
        {
            Log.Write("cancello " + dir);
            string man = Path.Combine(dir, "MANIFEST.json");
            if (File.Exists(man))
            {
                try
                {
                    Dictionary<string, object> m = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(File.ReadAllText(man));
                    Dictionary<string, object> files = m["files"] as Dictionary<string, object>;
                    if (files != null)
                        foreach (string rel in files.Keys)
                            if (!rel.Contains("..") && !rel.Contains(":")) Native.DeleteTree(Path.Combine(dir, rel.Replace('/', '\\')));
                }
                catch (Exception e) { Log.Write("MANIFEST.json non leggibile: " + e.Message); }
            }
            foreach (string d in Dirs) Native.DeleteTree(Path.Combine(dir, d));
            foreach (string sub in new[] { "monomatte", "tools", "docs" }) Native.DeleteTree(Path.Combine(dir, sub, "__pycache__"));
            foreach (string f in Files) Native.DeleteTree(Path.Combine(dir, f));
            foreach (string pattern in new[] { "MONOMATTE.exe.old-*", "*.mmupd", "*.mmnew" })
            {
                try { foreach (string f in Directory.GetFiles(dir, pattern, SearchOption.AllDirectories)) Native.DeleteTree(f); }
                catch (Exception) { }
            }
            Native.RemoveEmptyDirs(dir);
            Shortcuts.Remove(dir);
            Registration.Unregister(dir);
            List<string> left = new List<string>();
            if (Directory.Exists(dir))
            {
                try
                {
                    foreach (string e in Directory.GetFileSystemEntries(dir)) left.Add(Path.GetFileName(e));
                }
                catch (Exception) { }
            }
            Log.Write("disinstallazione finita; restano: " + (left.Count == 0 ? "nulla" : string.Join(", ", left.ToArray())));
            return left;
        }

        static void SelfDelete()
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo("cmd.exe",
                    "/d /c ping 127.0.0.1 -n 3 > nul & del /f /q " + Util.Quote(Program.ExePath));
                psi.CreateNoWindow = true;
                psi.UseShellExecute = false;
                psi.WorkingDirectory = Path.GetTempPath();
                Process.Start(psi);
            }
            catch (Exception) { }
        }
    }

    class BusyForm : Form
    {
        internal BusyForm(string text)
        {
            Theme.Setup(this, "MONOMATTE", 420);
            ControlBox = false;
            FlowLayoutPanel col = new FlowLayoutPanel();
            col.FlowDirection = FlowDirection.TopDown;
            col.WrapContents = false;
            col.AutoSize = true;
            col.AutoSizeMode = AutoSizeMode.GrowAndShrink;
            col.Controls.Add(Theme.MakeLabel(text, 11f, FontStyle.Bold, Theme.Text));
            ProgressBar bar = new ProgressBar();
            bar.Style = ProgressBarStyle.Marquee;
            bar.Width = 420;
            bar.Height = 10;
            col.Controls.Add(bar);
            Theme.Fit(this, col);
        }
    }

    // ------------------------------------------------------------------------------------------- Win32

    static class Native
    {
        const uint FILE_ATTRIBUTE_READONLY = 0x1, FILE_ATTRIBUTE_DIRECTORY = 0x10, FILE_ATTRIBUTE_REPARSE_POINT = 0x400;
        const uint FILE_ATTRIBUTE_NORMAL = 0x80, INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF;
        static readonly IntPtr INVALID_HANDLE_VALUE = new IntPtr(-1);

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct WIN32_FIND_DATAW
        {
            public uint dwFileAttributes;
            public System.Runtime.InteropServices.ComTypes.FILETIME ftCreationTime, ftLastAccessTime, ftLastWriteTime;
            public uint nFileSizeHigh, nFileSizeLow, dwReserved0, dwReserved1;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string cFileName;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 14)] public string cAlternateFileName;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern IntPtr FindFirstFileW(string name, out WIN32_FIND_DATAW data);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool FindNextFileW(IntPtr h, out WIN32_FIND_DATAW data);
        [DllImport("kernel32.dll")]
        static extern bool FindClose(IntPtr h);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern uint GetFileAttributesW(string name);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool SetFileAttributesW(string name, uint attr);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool DeleteFileW(string name);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool RemoveDirectoryW(string name);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool QueryFullProcessImageNameW(IntPtr h, uint flags, StringBuilder name, ref int size);
        [DllImport("kernel32.dll")]
        static extern bool CloseHandle(IntPtr h);

        delegate bool EnumWindowsProc(IntPtr hwnd, IntPtr lParam);
        [DllImport("user32.dll")]
        static extern bool EnumWindows(EnumWindowsProc cb, IntPtr lParam);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        static extern int GetWindowTextW(IntPtr hwnd, StringBuilder text, int max);
        [DllImport("user32.dll")]
        static extern bool IsWindowVisible(IntPtr hwnd);
        [DllImport("user32.dll")]
        static extern uint GetWindowThreadProcessId(IntPtr hwnd, out int pid);
        [DllImport("user32.dll")]
        static extern bool ShowWindow(IntPtr hwnd, int cmd);
        [DllImport("user32.dll")]
        static extern bool SetForegroundWindow(IntPtr hwnd);
        [DllImport("user32.dll")]
        static extern bool IsIconic(IntPtr hwnd);

        static string Long(string path)
        {
            string full = Path.GetFullPath(path);
            return full.StartsWith(@"\\?\") ? full : @"\\?\" + full;
        }

        internal static string ImagePath(int pid)
        {
            IntPtr h = OpenProcess(0x1000, false, pid);          // PROCESS_QUERY_LIMITED_INFORMATION
            if (h == IntPtr.Zero) return null;
            try
            {
                StringBuilder sb = new StringBuilder(1024);
                int size = sb.Capacity;
                return QueryFullProcessImageNameW(h, 0, sb, ref size) ? sb.ToString(0, size) : null;
            }
            finally { CloseHandle(h); }
        }

        // Porta davanti la finestra di MONOMATTE (titolo «MONOMATTE», processo Python) o quella dell'installazione.
        internal static void FocusExisting()
        {
            IntPtr found = IntPtr.Zero;
            EnumWindows((hwnd, lp) =>
            {
                if (!IsWindowVisible(hwnd)) return true;
                StringBuilder sb = new StringBuilder(256);
                GetWindowTextW(hwnd, sb, sb.Capacity);
                string title = sb.ToString();
                if (title != "MONOMATTE" && title != "Installazione di MONOMATTE") return true;
                int pid;
                GetWindowThreadProcessId(hwnd, out pid);
                string img = ImagePath(pid) ?? "";
                string name = Path.GetFileNameWithoutExtension(img).ToLowerInvariant();
                if (name.StartsWith("python") || name == "monomatte") { found = hwnd; return false; }
                return true;
            }, IntPtr.Zero);
            if (found == IntPtr.Zero) return;
            if (IsIconic(found)) ShowWindow(found, 9);          // SW_RESTORE
            SetForegroundWindow(found);
        }

        internal static long TreeSize(string path)
        {
            long total = 0;
            try
            {
                if (!Directory.Exists(path)) return 0;
                foreach (string f in Directory.GetFiles(path, "*", SearchOption.AllDirectories))
                {
                    try { total += new FileInfo(f).Length; } catch (Exception) { }
                }
            }
            catch (Exception) { }
            return total;
        }

        // Cancella file o cartella anche con percorsi oltre 260 caratteri; non segue mai giunzioni o link simbolici.
        internal static void DeleteTree(string path)
        {
            string lp = Long(path);
            uint attr = GetFileAttributesW(lp);
            if (attr == INVALID_FILE_ATTRIBUTES) return;
            if ((attr & FILE_ATTRIBUTE_DIRECTORY) == 0) { DeleteFile(lp, attr); return; }
            if ((attr & FILE_ATTRIBUTE_REPARSE_POINT) == 0) DeleteContents(lp);
            RemoveDir(lp);
        }

        static void DeleteContents(string lp)
        {
            WIN32_FIND_DATAW fd;
            IntPtr h = FindFirstFileW(lp + @"\*", out fd);
            if (h == INVALID_HANDLE_VALUE) return;
            try
            {
                do
                {
                    string n = fd.cFileName;
                    if (n == "." || n == "..") continue;
                    string child = lp + @"\" + n;
                    if ((fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0)
                    {
                        if ((fd.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) == 0) DeleteContents(child);
                        RemoveDir(child);
                    }
                    else DeleteFile(child, fd.dwFileAttributes);
                } while (FindNextFileW(h, out fd));
            }
            finally { FindClose(h); }
        }

        static void DeleteFile(string lp, uint attr)
        {
            if ((attr & FILE_ATTRIBUTE_READONLY) != 0) SetFileAttributesW(lp, FILE_ATTRIBUTE_NORMAL);
            for (int i = 0; i < 10; i++)
            {
                if (DeleteFileW(lp)) return;
                Thread.Sleep(150);         // antivirus e indicizzatore a volte tengono aperto un file per un attimo
            }
            Log.Write("non riesco a cancellare " + lp + " (errore " + Marshal.GetLastWin32Error() + ")");
        }

        static void RemoveDir(string lp)
        {
            uint attr = GetFileAttributesW(lp);
            if (attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_READONLY) != 0)
                SetFileAttributesW(lp, attr & ~FILE_ATTRIBUTE_READONLY);
            for (int i = 0; i < 10; i++)
            {
                if (RemoveDirectoryW(lp)) return;
                Thread.Sleep(150);
            }
            Log.Write("non riesco a cancellare la cartella " + lp + " (errore " + Marshal.GetLastWin32Error() + ")");
        }

        // Toglie le cartelle rimaste vuote (dal fondo) e, se vuota, la cartella stessa.
        internal static void RemoveEmptyDirs(string dir)
        {
            if (!Directory.Exists(dir)) return;
            try
            {
                foreach (string d in Directory.GetDirectories(dir))
                {
                    if ((File.GetAttributes(d) & FileAttributes.ReparsePoint) != 0) continue;
                    RemoveEmptyDirs(d);
                }
                if (Directory.GetFileSystemEntries(dir).Length == 0) RemoveDirectoryW(Long(dir));
            }
            catch (Exception e) { Log.Write("pulizia cartelle vuote: " + e.Message); }
        }
    }
}
