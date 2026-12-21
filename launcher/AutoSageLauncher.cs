// Lightweight native Windows launcher for AutoSage (compiled with built-in csc.exe — ~15 KB, zero Electron).
using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Threading;
using System.Windows.Forms;

namespace AutoSageLauncher
{
    static class Program
    {
        private static readonly string MutexName = "Global\\AutoSage_Local_Launcher_Mutex";

        [STAThread]
        static int Main(string[] args)
        {
            string baseDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            string logDir = Path.Combine(baseDir, "logs");
            Directory.CreateDirectory(logDir);
            string logPath = Path.Combine(logDir, "autosage_launcher.log");

            string profile = "auto";
            int port = 8000;
            bool noBrowser = false;
            for (int i = 0; i < args.Length; i++)
            {
                if (args[i] == "--profile" && i + 1 < args.Length) profile = args[++i];
                else if (args[i] == "--port" && i + 1 < args.Length) int.TryParse(args[++i], out port);
                else if (args[i] == "--no-browser") noBrowser = true;
            }

            Action<string> log = msg =>
            {
                string line = DateTime.UtcNow.ToString("o") + " " + msg;
                try { File.AppendAllText(logPath, line + Environment.NewLine); } catch { }
            };

            bool createdNew;
            using (var mutex = new Mutex(true, MutexName, out createdNew))
            {
                if (!createdNew)
                {
                    log("Duplicate instance prevented; opening existing dashboard.");
                    if (!noBrowser) TryOpenBrowser("http://127.0.0.1:" + port);
                    return 0;
                }

                // Locate Python runtime (portable .venv first, then system python)
                string pyExe = Path.Combine(baseDir, ".venv", "Scripts", "python.exe");
                if (!File.Exists(pyExe))
                {
                    pyExe = "python";
                }

                string mainPy = Path.Combine(baseDir, "src", "main.py");
                if (!File.Exists(mainPy))
                {
                    string err = "AutoSage application files not found at:\n" + mainPy;
                    log("ERROR: " + err);
                    ShowError(err, noBrowser);
                    return 2;
                }

                // Check port conflict without terminating unrelated processes
                if (!IsPortAvailable(port))
                {
                    string err = "Port " + port + " is already in use by another process.\nAutoSage will not terminate unrelated processes. Specify --port <num> to use another port.";
                    log("ERROR: " + err);
                    ShowError(err, noBrowser);
                    return 3;
                }

                // Log model status (non-fatal — AutoSage falls back cleanly to templates)
                string gguf = Path.Combine(baseDir, "models", "Qwen3-0.6B-Q4_K_M.gguf");
                log("Model check: Qwen3-0.6B-Q4_K_M.gguf exists=" + File.Exists(gguf));

                string cliArgs = "-m src.main --mode replay --host 127.0.0.1 --port " + port;
                if (profile != "auto") cliArgs += " --profile " + profile;

                var psi = new ProcessStartInfo
                {
                    FileName = pyExe,
                    Arguments = cliArgs,
                    WorkingDirectory = baseDir,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true
                };

                Process backend = null;
                try
                {
                    log("Starting backend: " + pyExe + " " + cliArgs);
                    backend = Process.Start(psi);
                    backend.OutputDataReceived += (s, e) => { if (!string.IsNullOrEmpty(e.Data)) log("[OUT] " + e.Data); };
                    backend.ErrorDataReceived += (s, e) => { if (!string.IsNullOrEmpty(e.Data)) log("[ERR] " + e.Data); };
                    backend.BeginOutputReadLine();
                    backend.BeginErrorReadLine();
                }
                catch (Exception ex)
                {
                    log("ERROR starting backend: " + ex.Message);
                    ShowError("Failed to start AutoSage backend:\n" + ex.Message + "\nSee logs/autosage_launcher.log", noBrowser);
                    return 4;
                }

                string url = "http://127.0.0.1:" + port;
                if (!WaitForHealth(url + "/api/health", backend, 25))
                {
                    SafeStop(backend);
                    string err = "AutoSage backend failed to respond on " + url + ".\nCheck logs/autosage_launcher.log for details.";
                    log("ERROR: " + err);
                    ShowError(err, noBrowser);
                    return 5;
                }

                log("Backend healthy at " + url);
                if (!noBrowser) TryOpenBrowser(url);

                // Clean shutdown tray/control window when interactive
                if (noBrowser)
                {
                    backend.WaitForExit();
                }
                else
                {
                    Application.EnableVisualStyles();
                    using (var form = new Form())
                    {
                        form.Text = "AutoSage — Running Locally";
                        form.Width = 360;
                        form.Height = 145;
                        form.FormBorderStyle = FormBorderStyle.FixedDialog;
                        form.MaximizeBox = false;
                        form.StartPosition = FormStartPosition.CenterScreen;

                        var lbl = new Label
                        {
                            Text = "AutoSage is running (Read-Only, Offline)\n" + url + "\nClose this window to shut down cleanly.",
                            Left = 18, Top = 16, Width = 310, Height = 52
                        };
                        var btnOpen = new Button { Text = "Open Dashboard", Left = 18, Top = 72, Width = 140, Height = 28 };
                        btnOpen.Click += (s, e) => TryOpenBrowser(url);
                        var btnStop = new Button { Text = "Stop AutoSage", Left = 188, Top = 72, Width = 140, Height = 28 };
                        btnStop.Click += (s, e) => form.Close();

                        form.Controls.Add(lbl);
                        form.Controls.Add(btnOpen);
                        form.Controls.Add(btnStop);
                        form.FormClosing += (s, e) => { log("Shutting down backend cleanly."); SafeStop(backend); };
                        Application.Run(form);
                    }
                }
                return 0;
            }
        }

        private static bool IsPortAvailable(int port)
        {
            TcpListener listener = null;
            try
            {
                listener = new TcpListener(IPAddress.Loopback, port);
                listener.Start();
                return true;
            }
            catch
            {
                return false;
            }
            finally
            {
                if (listener != null) listener.Stop();
            }
        }

        private static bool WaitForHealth(string healthUrl, Process backend, int timeoutSec)
        {
            DateTime deadline = DateTime.UtcNow.AddSeconds(timeoutSec);
            while (DateTime.UtcNow < deadline)
            {
                if (backend.HasExited) return false;
                try
                {
                    var req = (HttpWebRequest)WebRequest.Create(healthUrl);
                    req.Timeout = 1200;
                    using (var resp = (HttpWebResponse)req.GetResponse())
                    {
                        if ((int)resp.StatusCode == 200) return true;
                    }
                }
                catch { }
                Thread.Sleep(250);
            }
            return false;
        }

        private static void SafeStop(Process p)
        {
            if (p == null) return;
            try
            {
                if (!p.HasExited)
                {
                    // Terminate entire process tree (backend Python + child llama-server.exe / voice procs)
                    try
                    {
                        var tk = new ProcessStartInfo("taskkill", "/PID " + p.Id + " /T /F")
                        {
                            UseShellExecute = false,
                            CreateNoWindow = true
                        };
                        using (var kp = Process.Start(tk)) { if (kp != null) kp.WaitForExit(4000); }
                    }
                    catch { p.Kill(); }
                    p.WaitForExit(3000);
                }
            }
            catch { }
        }

        private static void TryOpenBrowser(string url)
        {
            try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); } catch { }
        }

        private static void ShowError(string msg, bool headless)
        {
            if (headless) Console.Error.WriteLine(msg);
            else MessageBox.Show(msg, "AutoSage Launcher", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
