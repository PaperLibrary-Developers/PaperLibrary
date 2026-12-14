using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

class Launcher
{
    static string BaseDir = AppDomain.CurrentDomain.BaseDirectory;
    static string LogFile = Path.Combine(BaseDir, "data", "logs", "launcher.log");
    const int Port = 4321;
    const string Url = "http://127.0.0.1:4321/";
    // Window title = product + release tag from version.json (single source of truth).
    // ReadVersion() runs before the mutex/window so a missing file never breaks startup.
    static string Title = "PaperLibrary HELIX";
    const string MutexName = "PaperLibraryHELIX.WebViewHost";

    static readonly object LogLock = new object();
    static readonly object ServerLock = new object();

    static Form form;
    static WebView2 webView;
    static Label loading;
    static Process server;
    static bool startedServer;
    static volatile bool closing;
    static bool stopping;
    static string failure = "";
    static string debugPort = "";
    static string UpdaterHome = "";
    static Mutex appMutex;
    static bool mutexHeld;
    static bool installStarted;
    static bool endNotePickerOpen;
    static Process installHelper;
    static System.Windows.Forms.Timer closeTimer;

    [STAThread]
    static int Main(string[] args)
    {
        ReadVersion();
        UpdaterHome = LauncherCore.DefaultUpdaterHome();
        bool createdNew;
        appMutex = new Mutex(true, MutexName, out createdNew);
        mutexHeld = createdNew;
        // Recovery can leave an open handle with no owner: test ownership.
        if (!createdNew && !TryReacquireMutex())
        {
            Log("second instance detected; focusing existing window");
            FocusExisting();
            return 0;
        }
        try
        {
            EnsureConfigHidden();
            debugPort = Environment.GetEnvironmentVariable("PAPERLIB_WEBVIEW_DEBUG_PORT");
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            RunHost();
            return 0;
        }
        catch (Exception ex)
        {
            Log("fatal: " + ex.ToString());
            MessageBox.Show(
                "启动失败：\r\n" + ex.Message + "\r\n\r\n日志：" + LogFile,
                Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        finally
        {
            StopServer();
            if (mutexHeld)
            {
                try { appMutex.ReleaseMutex(); } catch (Exception) { }
                mutexHeld = false;
            }
            try { appMutex.Close(); } catch (Exception) { }
        }
    }

    // The package's "<exe name>.config" carries supportedRuntime + the WinForms DPI
    // settings and cannot be renamed (the CLR only loads that exact file name). It is
    // shipped hidden so users do not mistake it for the launcher, but zip extraction
    // drops file attributes: restore the flag on every start (best effort, a read-only
    // package must still start normally).
    static void EnsureConfigHidden()
    {
        try
        {
            string config = Application.ExecutablePath + ".config";
            if (!File.Exists(config)) return;
            FileAttributes attrs = File.GetAttributes(config);
            if ((attrs & FileAttributes.Hidden) == 0)
            {
                File.SetAttributes(config, attrs | FileAttributes.Hidden);
                Log("launcher config marked hidden");
            }
        }
        catch (Exception ex)
        {
            Log("hide launcher config failed: " + ex.Message);
        }
    }

    // Read the release tag from the package root version.json so the window title matches
    // the sidebar (/api/version) without hard-coding the version in a second place.
    static void ReadVersion()
    {
        try
        {
            string path = Path.Combine(BaseDir, "version.json");
            if (!File.Exists(path))
            {
                Log("version.json missing; window title without version");
                return;
            }
            string text = File.ReadAllText(path, Encoding.UTF8);
            Match match = Regex.Match(text, "\"tag\"\\s*:\\s*\"(v[0-9]+\\.[0-9]+)\"");
            if (!match.Success)
            {
                Log("version.json has no valid tag; window title without version");
                return;
            }
            Title = "PaperLibrary " + match.Groups[1].Value + " HELIX";
            Log("window title from version.json: " + Title);
        }
        catch (Exception ex)
        {
            Log("read version.json failed: " + ex.Message);
        }
    }

    static void RunHost()
    {
        form = new Form();
        form.Text = Title;
        form.ClientSize = new Size(1280, 820);
        form.StartPosition = FormStartPosition.CenterScreen;
        form.MinimumSize = new Size(900, 600);
        form.BackColor = Color.FromArgb(243, 246, 250);
        form.AutoScaleMode = AutoScaleMode.Dpi;
        try { form.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); }
        catch (Exception) { }

        webView = new WebView2();
        webView.Dock = DockStyle.Fill;
        try { webView.DefaultBackgroundColor = Color.FromArgb(243, 246, 250); }
        catch (Exception) { }

        loading = new Label();
        loading.Dock = DockStyle.Fill;
        loading.TextAlign = ContentAlignment.MiddleCenter;
        loading.Font = new Font("Microsoft YaHei UI", 12f);
        loading.BackColor = Color.FromArgb(243, 246, 250);
        loading.Text = "正在启动文献库服务…";

        form.Controls.Add(webView);
        form.Controls.Add(loading);
        loading.BringToFront();

        form.Shown += OnShown;
        form.FormClosing += OnClosing;
        Application.Run(form);
    }

    static async void OnShown(object sender, EventArgs e)
    {
        try
        {
            SetLoading("正在启动文献库服务…");
            int processId = Process.GetCurrentProcess().Id;
            bool updateProbe = await Task.Run(delegate { return WaitForUpdateProbe(processId); });
            if (closing) return;
            if (!updateProbe && !HandleStartupDecision())
            {
                if (!closing) CloseHost();
                return;
            }
            bool ok = false;
            await Task.Run(delegate { ok = EnsureServer(updateProbe ? processId : 0); });
            if (closing) return;
            if (!ok)
            {
                if (!updateProbe)
                    MessageBox.Show(failure, Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
                CloseHost();
                return;
            }

            if (updateProbe)
            {
                SetLoading("正在验证更新…");
                bool committed = await Task.Run(delegate { return WaitForUpdateCommit(processId); });
                if (closing) return;
                if (!committed)
                {
                    CloseHost();
                    return;
                }
            }

            SetLoading("正在打开文献库…");
            // A candidate must not switch the shared helper before its update commits.
            await Task.Run(delegate { TryDeployBundledHelper(); });
            if (closing) return;
            CoreWebView2EnvironmentOptions options = null;
            if (!string.IsNullOrEmpty(debugPort))
            {
                options = new CoreWebView2EnvironmentOptions(
                    "--remote-debugging-port=" + debugPort + " --remote-allow-origins=*");
            }
            string userData = Path.Combine(BaseDir, "data", "webview2");
            Directory.CreateDirectory(userData);
            CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, userData, options);
            if (closing) return;
            await webView.EnsureCoreWebView2Async(env);
            if (closing) return;

            CoreWebView2 core = webView.CoreWebView2;
            // 保持桌面端默认 110% 缩放（与 f904210 约定一致，相当于 Ctrl + 滚轮放大一档）
            webView.ZoomFactor = 1.1;
            core.Settings.AreDevToolsEnabled = !string.IsNullOrEmpty(debugPort);
            core.Settings.AreDefaultContextMenusEnabled = true;
            core.Settings.IsStatusBarEnabled = false;
            core.NewWindowRequested += OnNewWindow;
            core.NavigationCompleted += OnNavCompleted;
            core.ProcessFailed += OnProcessFailed;
            core.WebMessageReceived += OnWebMessage;
            await core.AddScriptToExecuteOnDocumentCreatedAsync(
                "globalThis.paperlibraryNativeEndNotePicker = true; globalThis.paperlibraryEndNoteBatch = true;" +
                "globalThis.paperlibraryEndNoteSave = true;");
            if (closing) return;
            Log("webview ready; loading " + Url);
            core.Navigate(Url);
        }
        catch (Exception ex)
        {
            Log("window init failed: " + ex.ToString());
            if (closing) return;
            string message = "内置窗口创建失败，本机可能缺少 Microsoft Edge WebView2 运行时。\r\n\r\n"
                + ex.Message + "\r\n\r\n是否改用默认浏览器打开？";
            DialogResult answer = MessageBox.Show(message, Title, MessageBoxButtons.YesNo, MessageBoxIcon.Warning);
            if (answer == DialogResult.Yes) OpenBrowser();
            CloseHost();
        }
    }

    static bool WaitForUpdateProbe(int processId)
    {
        Stopwatch wait = Stopwatch.StartNew();
        while (!closing)
        {
            string state = LauncherCore.UpdateProbeState(BaseDir, processId);
            if (state == "validating") return true;
            if (state != "starting" || wait.ElapsedMilliseconds >= 5000) return false;
            Thread.Sleep(100);
        }
        return false;
    }

    static bool WaitForUpdateCommit(int processId)
    {
        while (!closing)
        {
            string state = LauncherCore.UpdateProbeState(BaseDir, processId);
            if (state == "committed") return true;
            if (state != "validating")
            {
                Log("update commit wait ended: probe state='" + state + "' pid=" + processId);
                return false;
            }
            if (server != null && server.HasExited)
            {
                Log("update commit wait ended: service exited before commit, launcher pid=" + processId);
                return false;
            }
            Thread.Sleep(150);
        }
        return false;
    }

    static bool EnsureServer(int probePid)
    {
        if (closing) return false;
        try
        {
            if (PortOpen())
            {
                if (probePid == 0 && WaitForOurs(6))
                {
                    startedServer = false;
                    Log("attached to an already running service");
                    return true;
                }
                failure = "端口 " + Port + " 已被其它程序占用（不是 PaperLibrary）。\r\n"
                    + "请关闭占用该端口的程序后再试，或释放端口后重新双击启动。";
                return false;
            }
            if (!StartServer(probePid)) return false;
            if (closing)
            {
                StopServer();
                return false;
            }
            return true;
        }
        catch (Exception ex)
        {
            failure = "启动文献库服务失败：\r\n" + ex.Message + "\r\n\r\n日志：" + LogFile;
            StopServer();
            return false;
        }
    }

    static string PythonExecutable()
    {
        string python = Path.Combine(BaseDir, "runtime", "portable", "python.exe");
        if (!File.Exists(python)) python = Path.Combine(BaseDir, "runtime", "portable", "pythonw.exe");
        return File.Exists(python) ? python : "python.exe";
    }

    static bool StartServer(int probePid)
    {
        string python = PythonExecutable();
        string args = "-m paperlib --port " + Port + " --no-open";
        if (probePid != 0)
            args += " --data-dir " + LauncherCore.QuoteArgument(Path.Combine(BaseDir, "data"));
        ProcessStartInfo info = new ProcessStartInfo(python, args);
        info.WorkingDirectory = BaseDir;
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.RedirectStandardOutput = true;
        info.RedirectStandardError = true;
        if (probePid != 0)
            info.EnvironmentVariables["PAPERLIB_UPDATE_PROBE_PID"] = probePid.ToString();

        try
        {
            server = Process.Start(info);
        }
        catch (Exception ex)
        {
            failure = "找不到可用的 Python 运行时：\r\n" + python + "\r\n\r\n" + ex.Message
                + "\r\n\r\n请确认发布包里的 runtime\\portable 目录完整。";
            return false;
        }
        if (server == null)
        {
            failure = "无法启动 Python 服务：" + python;
            return false;
        }
        lock (ServerLock) { startedServer = true; }
        if (closing)
        {
            try { server.Kill(); } catch (Exception) { }
            return false;
        }
        server.OutputDataReceived += delegate(object sender, DataReceivedEventArgs ev) { };
        server.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs ev)
        {
            if (ev.Data != null) Log("server: " + ev.Data);
        };
        try
        {
            server.BeginOutputReadLine();
            server.BeginErrorReadLine();
        }
        catch (Exception) { }

        for (int i = 0; i < 100; i++)
        {
            if (closing)
            {
                try { server.Kill(); } catch (Exception) { }
                return false;
            }
            bool exited = false;
            try { exited = server.HasExited; } catch (Exception) { }
            if (exited) break;
            if (PortOpen() && IsOurs())
            {
                Log("service ready on port " + Port);
                return true;
            }
            Thread.Sleep(300);
        }

        int code = -1;
        try { if (server.HasExited) code = server.ExitCode; } catch (Exception) { }
        failure = "文献库服务没有启动成功（端口 " + Port + "）。\r\n退出码：" + code
            + "\r\n\r\n日志：" + LogFile;
        StopServer();
        return false;
    }

    static void StopServer()
    {
        Process proc = null;
        lock (ServerLock)
        {
            if (stopping) return;
            if (!startedServer || server == null) return;
            stopping = true;
            proc = server;
        }
        Log("stopping service");
        try
        {
            HttpWebRequest request = (HttpWebRequest)WebRequest.Create(Url + "api/shutdown");
            request.Method = "POST";
            request.Timeout = 3000;
            request.ReadWriteTimeout = 3000;
            request.Proxy = null;
            request.ContentLength = 0;
            using (HttpWebResponse response = (HttpWebResponse)request.GetResponse())
            {
                using (Stream stream = response.GetResponseStream())
                {
                    if (stream != null) { using (StreamReader reader = new StreamReader(stream)) { reader.ReadToEnd(); } }
                }
            }
        }
        catch (Exception ex)
        {
            Log("shutdown request failed: " + ex.Message);
        }

        for (int i = 0; i < 50; i++)
        {
            try { if (proc.HasExited) break; } catch (Exception) { break; }
            Thread.Sleep(100);
        }
        try
        {
            if (!proc.HasExited)
            {
                proc.Kill();
                Log("service process killed");
            }
        }
        catch (Exception ex) { Log("kill failed: " + ex.Message); }
        try { proc.WaitForExit(5000); } catch (Exception) { }
        for (int i = 0; i < 30; i++)
        {
            if (!PortOpen()) break;
            Thread.Sleep(100);
        }
        lock (ServerLock)
        {
            server = null;
            startedServer = false;
        }
        Log("service stopped");
    }

    static bool WaitForOurs(int attempts)
    {
        for (int i = 0; i < attempts; i++)
        {
            if (IsOurs()) return true;
            Thread.Sleep(250);
        }
        return false;
    }

    static bool IsOurs()
    {
        try
        {
            return ReadServiceHealth() != null;
        }
        catch (Exception)
        {
            return false;
        }
    }

    static Dictionary<string, object> ReadServiceHealth()
    {
        HttpWebRequest request = (HttpWebRequest)WebRequest.Create(Url + "api/health");
        request.Timeout = 800;
        request.ReadWriteTimeout = 1200;
        request.Proxy = null;
        request.AllowAutoRedirect = false;
        using (HttpWebResponse response = (HttpWebResponse)request.GetResponse())
        using (StreamReader reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
        {
            var health = LauncherCore.ParseJsonObject(reader.ReadToEnd());
            return LauncherCore.JsonString(health, "app") == "literature-vault" ? health : null;
        }
    }

    static bool PortOpen()
    {
        try
        {
            using (TcpClient client = new TcpClient())
            {
                Task task = client.ConnectAsync("127.0.0.1", Port);
                if (!task.Wait(400)) return false;
                return client.Connected;
            }
        }
        catch (Exception)
        {
            return false;
        }
    }

    static bool HandleStartupDecision()
    {
        StartupDecision decision = LauncherCore.DecideStartup(BaseDir, UpdaterHome);
        Log("startup decision: action=" + decision.Action + " code=" + decision.Code
            + (decision.Path.Length > 0 ? " path=" + decision.Path : ""));
        if (decision.Action == "clean-stale-lock")
        {
            try
            {
                if (File.Exists(decision.Path)) File.Delete(decision.Path);
                Log("stale install lock removed: " + decision.Path);
            }
            catch (Exception ex)
            {
                Log("remove stale install lock failed: " + ex.Message);
            }
            return true;
        }
        if (decision.Action == "recover")
        {
            return RunRecover(decision);
        }
        if (decision.Action == "install-in-progress")
        {
            MessageBox.Show(decision.Message, Title, MessageBoxButtons.OK, MessageBoxIcon.Information);
            return false;
        }
        if (decision.Action == "prompt-apply")
        {
            Log("startup apply prompt: " + decision.Message);
            DialogResult answer = MessageBox.Show(decision.Message, Title,
                MessageBoxButtons.YesNo, MessageBoxIcon.Information);
            if (answer != DialogResult.Yes) return true;
            PrecheckResult pre = PrecheckInstall();
            Log("startup install precheck: " + pre.Code + " ok=" + pre.Ok);
            if (!pre.Ok)
            {
                MessageBox.Show("无法立即安装：\r\n" + pre.Message, Title,
                    MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return true;
            }
            string code;
            string message;
            if (StartInstall(pre, out code, out message)) return false;
            MessageBox.Show("无法立即安装：\r\n" + message, Title,
                MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return true;
        }
        if (decision.Action == "notice-failed")
        {
            Log("startup state notice: " + decision.Action + " " + decision.Code);
            MessageBox.Show(decision.Message, Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        return true;
    }

    static bool TryDeployBundledHelper()
    {
        string script = Path.Combine(BaseDir, "tools", "deploy_updater.py");
        if (string.IsNullOrEmpty(UpdaterHome) || !File.Exists(script)) return false;

        try
        {
            string args = LauncherCore.JoinArgs(new[] {
                "-X", "utf8", "-B", script, "--home", UpdaterHome, "--preserve-newer", "--json"
            });
            ProcessStartInfo info = new ProcessStartInfo(PythonExecutable(), args);
            info.WorkingDirectory = BaseDir;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardOutput = true;
            info.RedirectStandardError = true;
            info.StandardErrorEncoding = Encoding.UTF8;
            using (Process process = Process.Start(info))
            {
                if (process == null) return false;
                process.OutputDataReceived += delegate { };
                process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e)
                {
                    if (e.Data != null) Log("helper deployment: " + e.Data);
                };
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                if (!process.WaitForExit(5000))
                {
                    try { process.Kill(); } catch (InvalidOperationException) { }
                    Log("helper deployment timed out");
                    return false;
                }
                process.WaitForExit();
                Log("helper deployment exit=" + process.ExitCode);
                return process.ExitCode == 0;
            }
        }
        catch (Exception ex)
        {
            Log("helper deployment failed: " + ex.Message);
            return false;
        }
    }

    static PrecheckResult PrecheckInstall()
    {
        PrecheckResult pre = LauncherCore.Precheck(BaseDir, UpdaterHome);
        if (!pre.Ok && pre.Code.StartsWith("helper-", StringComparison.Ordinal) && TryDeployBundledHelper())
            return LauncherCore.Precheck(BaseDir, UpdaterHome);
        return pre;
    }

    static bool RunRecover(StartupDecision decision)
    {
        string code;
        string message;
        string helper = LauncherCore.FindHelper(UpdaterHome, out code, out message);
        if (helper.Length == 0 && TryDeployBundledHelper())
            helper = LauncherCore.FindHelper(UpdaterHome, out code, out message);
        if (helper.Length == 0)
        {
            Log("recover helper unavailable: " + code + " " + message);
            MessageBox.Show("检测到未完成的更新，但更新助手不可用：\r\n" + message,
                Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
            return false;
        }
        string recoverLog = Path.Combine(BaseDir, "data", "logs", "recover.log");
        try { Directory.CreateDirectory(Path.GetDirectoryName(recoverLog)); } catch (Exception) { }
        ReleaseMutexForRecovery();
        Log("running recover: " + helper);
        int exitCode = -1;
        string reply = "";
        try
        {
            ProcessStartInfo info = new ProcessStartInfo(helper,
                "recover --program-root " + LauncherCore.QuoteArgument(BaseDir)
                + " --log " + LauncherCore.QuoteArgument(recoverLog));
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardOutput = true;
            info.StandardOutputEncoding = Encoding.UTF8;
            using (Process process = Process.Start(info))
            {
                if (process == null) throw new InvalidOperationException("未能启动更新助手。");
                // The helper emits one JSON result. Do not wait forever on a pipe
                // handle inherited by a descendant, or kill a live restore on timeout.
                Task<string> resultLine = process.StandardOutput.ReadLineAsync();
                if (process.WaitForExit(120000))
                {
                    exitCode = process.ExitCode;
                    if (resultLine.Wait(2000)) reply = resultLine.Result;
                }
            }
            Log("recover exit=" + exitCode);
        }
        catch (Exception ex)
        {
            Log("recover failed: " + ex.ToString());
            MessageBox.Show("恢复上次更新失败：\r\n" + ex.Message + "\r\n\r\n日志：" + recoverLog,
                Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
            return false;
        }

        if (exitCode != 0)
        {
            MessageBox.Show("恢复上次更新失败或尚未完成（" + exitCode + "）。\r\n日志：" + recoverLog,
                Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
            return false;
        }
        StartupDecision next = LauncherCore.AfterRecover(reply, BaseDir, UpdaterHome);
        Log("recover outcome: " + next.Action + " " + next.Code);
        if (next.Action == "handed-off") return false;
        if (next.Action == "stop")
        {
            MessageBox.Show("无法确认本次恢复结果，已停止启动。请检查更新日志。\r\n日志：" + recoverLog,
                Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
            return false;
        }
        if (!TryReacquireMutex())
        {
            Log("recover completed but another instance owns the mutex");
            return false;
        }
        if (next.Action == "notice-failed")
            MessageBox.Show(next.Message, Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
        return true;
    }

    static void ReleaseMutexForRecovery()
    {
        if (!mutexHeld || appMutex == null) return;
        try { appMutex.ReleaseMutex(); } catch (Exception) { }
        mutexHeld = false;
    }

    static bool TryReacquireMutex()
    {
        if (appMutex == null) return false;
        try
        {
            if (appMutex.WaitOne(0))
            {
                mutexHeld = true;
                return true;
            }
        }
        catch (AbandonedMutexException) { mutexHeld = true; return true; }
        catch (Exception) { }
        return false;
    }

    static bool StartInstall(PrecheckResult pre, out string code, out string message)
    {
        if (installStarted)
        {
            code = "install-busy";
            message = "安装已经启动，请稍候";
            return false;
        }
        string logPath = pre.LogPath;
        try { Directory.CreateDirectory(Path.GetDirectoryName(logPath)); } catch (Exception) { }
        string[] args = LauncherCore.BuildInstallArgs(pre, BaseDir,
            Process.GetCurrentProcess().Id, logPath);
        string commandLine = LauncherCore.JoinArgs(args);
        Log("install start: helper=" + pre.HelperPath + " args=" + commandLine);
        Process helper = StartHelper(pre.HelperPath, commandLine, out code, out message);
        if (helper == null)
        {
            Log("install helper start failed: " + code + " " + message);
            return false;
        }
        installStarted = true;
        installHelper = helper;
        Log("install helper started pid=" + helper.Id);
        if (!ShutdownServiceForInstall())
        {
            Log("install aborted: service did not stop within 5s");
            installStarted = false;
            KillInstallHelper();
            code = "service-stop-timeout";
            message = "服务在 5 秒内没有停止，安装已取消。";
            return false;
        }
        Log("install prepared: service stopped, closing launcher");
        code = "started";
        message = "安装已启动，应用即将关闭";
        ScheduleClose();
        return true;
    }

    static Process StartHelper(string helper, string args, out string code, out string message)
    {
        code = "";
        message = "";
        try
        {
            ProcessStartInfo info = new ProcessStartInfo(helper, args);
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.WorkingDirectory = BaseDir;
            info.RedirectStandardOutput = true;
            info.RedirectStandardError = true;
            Process process = Process.Start(info);
            if (process == null)
            {
                code = "helper-start-failed";
                message = "无法启动更新助手：" + helper;
                return null;
            }
            process.OutputDataReceived += delegate(object sender, DataReceivedEventArgs ev)
            {
                if (ev.Data != null) Log("helper: " + ev.Data);
            };
            process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs ev)
            {
                if (ev.Data != null) Log("helper error: " + ev.Data);
            };
            try
            {
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
            }
            catch (Exception) { }
            Thread.Sleep(300);
            if (process.HasExited)
            {
                int exitCode = -1;
                try { exitCode = process.ExitCode; } catch (Exception) { }
                code = "helper-start-failed";
                message = "更新助手启动后立即退出（退出码 " + exitCode + "），请查看日志。";
                return null;
            }
            return process;
        }
        catch (Exception ex)
        {
            code = "helper-start-failed";
            message = "启动更新助手失败：" + ex.Message;
            return null;
        }
    }

    static bool ShutdownServiceForInstall()
    {
        Log("install: requesting python service shutdown");
        try
        {
            HttpWebRequest request = (HttpWebRequest)WebRequest.Create(Url + "api/shutdown");
            request.Method = "POST";
            request.Timeout = 3000;
            request.ReadWriteTimeout = 3000;
            request.Proxy = null;
            request.ContentLength = 0;
            using (HttpWebResponse response = (HttpWebResponse)request.GetResponse())
            {
                using (Stream stream = response.GetResponseStream())
                {
                    if (stream != null)
                    {
                        using (StreamReader reader = new StreamReader(stream)) reader.ReadToEnd();
                    }
                }
            }
        }
        catch (Exception ex)
        {
            Log("install shutdown request failed: " + ex.Message);
        }
        for (int i = 0; i < 50; i++)
        {
            bool serverAlive = false;
            Process proc = server;
            if (proc != null)
            {
                try { serverAlive = !proc.HasExited; }
                catch (Exception) { serverAlive = false; }
            }
            if (!serverAlive && !PortOpen())
            {
                lock (ServerLock)
                {
                    server = null;
                    startedServer = false;
                }
                Log("install: service stopped");
                return true;
            }
            Thread.Sleep(100);
        }
        Log("install: service still running after 5s");
        return false;
    }

    static void KillInstallHelper()
    {
        if (installHelper == null) return;
        try
        {
            if (!installHelper.HasExited)
            {
                installHelper.Kill();
                Log("install helper killed");
            }
        }
        catch (Exception ex) { Log("kill install helper failed: " + ex.Message); }
        try { installHelper.Dispose(); } catch (Exception) { }
        installHelper = null;
    }

    static void ScheduleClose()
    {
        closeTimer = new System.Windows.Forms.Timer();
        closeTimer.Interval = 300;
        closeTimer.Tick += delegate(object sender, EventArgs ev)
        {
            try
            {
                closeTimer.Stop();
                closeTimer.Dispose();
                closeTimer = null;
            }
            catch (Exception) { }
            try { CloseHost(); } catch (Exception) { }
        };
        closeTimer.Start();
    }

    static bool HasPendingApply()
    {
        return File.Exists(Path.Combine(BaseDir, "data", "updates", "apply.json"));
    }

    static void OnWebMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        string source = e.Source;
        if (!LauncherCore.IsAllowedSource(source))
        {
            Log("rejected web message source: " + source);
            return;
        }
        string json;
        try { json = e.WebMessageAsJson; }
        catch (Exception ex)
        {
            Log("read web message failed: " + ex.Message);
            PostInstallResult("", false, "invalid-message", "无法读取安装请求");
            return;
        }
        var payload = LauncherCore.ParseJsonObject(json);
        if (LauncherCore.JsonString(payload, "type") == LauncherCore.PapersDirectoryRequestType)
        {
            string requestId = LauncherCore.JsonString(payload, "requestId");
            if (payload.Count == 2 && LauncherCore.IsValidRequestId(requestId))
                OpenPapersDirectory(requestId);
            return;
        }
        string type = LauncherCore.JsonString(payload, "type");
        if (type == LauncherCore.EndNotePickerRequestType)
        {
            string requestId = LauncherCore.JsonString(payload, "requestId");
            object multipleValue, saveValue;
            bool hasMultiple = payload.TryGetValue("multiple", out multipleValue);
            bool hasSave = payload.TryGetValue("save", out saveValue);
            bool multiple = multipleValue is bool && (bool)multipleValue;
            bool save = saveValue is bool && (bool)saveValue;
            if (LauncherCore.IsValidRequestId(requestId) &&
                (payload.Count == 2 || (payload.Count == 3 &&
                ((hasMultiple && multipleValue is bool) || (hasSave && saveValue is bool)))))
                form.BeginInvoke(new Action(() => OpenEndNotePicker(requestId, multiple, save)));
            return;
        }
        if (type == LauncherCore.EndNoteDropRequestType)
        {
            string requestId = LauncherCore.JsonString(payload, "requestId");
            if (payload.Count == 2 && LauncherCore.IsValidRequestId(requestId))
                ReadEndNoteDrop(requestId, e);
            return;
        }
        if (type == LauncherCore.AppearanceSyncType)
        {
            bool dark = LauncherCore.JsonString(payload, "theme") == "night";
            bool glass = LauncherCore.JsonString(payload, "skin") != "classic";
            if (form != null && !form.IsDisposed)
                form.BeginInvoke(new Action(delegate { ApplyWindowTheme(dark, glass); }));
            return;
        }
        string error;
        InstallRequest request = LauncherCore.ParseInstallRequest(json, out error);
        if (request == null)
        {
            Log("invalid install request: " + error);
            PostInstallResult("", false, error, "安装请求格式不正确");
            return;
        }
        if (installStarted)
        {
            PostInstallResult(request.RequestId, false, "install-busy", "安装已经启动，请稍候");
            return;
        }
        PrecheckResult pre = PrecheckInstall();
        Log("install request " + request.RequestId + " version=" + request.Version
            + " precheck=" + pre.Code + " ok=" + pre.Ok);
        if (!pre.Ok)
        {
            PostInstallResult(request.RequestId, false, pre.Code, pre.Message);
            return;
        }
        string code;
        string message;
        bool started = StartInstall(pre, out code, out message);
        PostInstallResult(request.RequestId, started, code, message);
    }

    static async void OpenPapersDirectory(string requestId)
    {
        string error = "";
        try
        {
            string folder = await Task.Run(delegate
            {
                string dataDir = LauncherCore.JsonString(ReadServiceHealth(), "dataDir");
                if (!Path.IsPathRooted(dataDir)) throw new IOException("missing service data directory");
                return Directory.CreateDirectory(Path.Combine(dataDir, "article", "papers")).FullName;
            });
            if (closing) return;
            // Invoke the shell on the WinForms UI thread that owns the user's foreground window.
            Process explorer = Process.Start(new ProcessStartInfo(folder) { UseShellExecute = true, Verb = "explore" });
            if (explorer != null) explorer.Dispose();
        }
        catch (Exception ex)
        {
            Log("open papers directory failed: " + ex.Message);
            error = "无法打开原文文件夹，请检查目录和访问权限";
        }
        bool ok = error.Length == 0;
        PostWebMessageResult(LauncherCore.PapersDirectoryResultType, requestId, ok,
            ok ? "" : "open-directory-failed", error);
    }

    static void ReadEndNoteDrop(string requestId, CoreWebView2WebMessageReceivedEventArgs e)
    {
        try
        {
            var paths = new List<string>();
            foreach (object item in e.AdditionalObjects)
            {
                var file = item as CoreWebView2File;
                if (file == null) continue;
                string path = file.Path;
                if (!String.IsNullOrEmpty(path) && Path.IsPathRooted(path) &&
                    String.Equals(Path.GetExtension(path), ".enl", StringComparison.OrdinalIgnoreCase))
                    paths.Add(path);
            }
            if (paths.Count > 0)
            {
                PostWebMessageResult(LauncherCore.EndNoteDropResultType, requestId, true, "", "", null, paths.ToArray());
                return;
            }
        }
        catch (Exception ex) { Log("read EndNote drop failed: " + ex.Message); }
        PostWebMessageResult(LauncherCore.EndNoteDropResultType, requestId, false, "drop-failed",
            "无法读取拖入文件的原始路径，请粘贴路径或使用「浏览」");
    }

    static void OpenEndNotePicker(string requestId, bool multiple, bool save)
    {
        const string resultType = LauncherCore.EndNotePickerResultType;
        if (endNotePickerOpen || closing || installStarted)
        {
            PostWebMessageResult(resultType, requestId, false, "picker-busy", "当前无法打开文件选择窗口，请稍后重试");
            return;
        }

        endNotePickerOpen = true;
        try
        {
            // Run after WebMessageReceived returns. The native modal owns a nested message loop.
            string[] paths = SelectEndNoteFiles(form, multiple, save);
            PostWebMessageResult(resultType, requestId, true, "", "", paths.Length > 0 ? paths[0] : "", paths);
        }
        catch (Exception ex)
        {
            Log("open EndNote picker failed: " + ex.Message);
            PostWebMessageResult(resultType, requestId, false, "picker-failed",
                save ? "无法打开保存位置选择窗口" : "无法打开文件选择窗口，请填写 .enl 文件的完整路径");
        }
        finally { endNotePickerOpen = false; }
    }

    internal static string[] SelectEndNoteFiles(Form owner, bool multiple, bool save = false)
    {
        using (FileDialog picker = save ? (FileDialog)new SaveFileDialog() : new OpenFileDialog())
        using (System.Windows.Forms.Timer promote = new System.Windows.Forms.Timer())
        {
            picker.Title = save ? "新建 EndNote 文献库" : "选择 EndNote 文献库";
            picker.Filter = "EndNote 文献库 (*.enl)|*.enl";
            picker.RestoreDirectory = true;
            if (save)
            {
                var destination = (SaveFileDialog)picker;
                destination.FileName = "Nexus-EndNote.enl";
                destination.DefaultExt = "enl";
                destination.OverwritePrompt = false;
                destination.CheckPathExists = true;
            }
            else ((OpenFileDialog)picker).Multiselect = multiple;
            promote.Interval = 50;
            promote.Tick += delegate
            {
                const uint GW_ENABLEDPOPUP = 6;
                const uint SWP_KEEP_RECT_NO_ACTIVATE = 0x13;
                IntPtr popup = GetWindow(owner.Handle, GW_ENABLEDPOPUP);
                if (popup == IntPtr.Zero || popup == owner.Handle || !IsWindowVisible(popup)) return;
                if (SetWindowPos(popup, new IntPtr(-1), 0, 0, 0, 0, SWP_KEEP_RECT_NO_ACTIVATE))
                {
                    SetForegroundWindowNative(popup);
                    promote.Stop();
                }
            };
            promote.Start();
            if (picker.ShowDialog(owner) != DialogResult.OK) return new string[0];
            return save ? new[] { picker.FileName } : ((OpenFileDialog)picker).FileNames;
        }
    }

    static void PostInstallResult(string requestId, bool ok, string code, string message)
    {
        PostWebMessageResult(LauncherCore.InstallResultType, requestId, ok, code, message);
    }

    static void PostWebMessageResult(string type, string requestId, bool ok, string code, string message,
        string path = null, string[] paths = null)
    {
        try
        {
            if (webView == null || webView.CoreWebView2 == null) return;
            webView.CoreWebView2.PostWebMessageAsJson(
                LauncherCore.WebMessageResultJson(type, requestId, ok, code, message, path, paths));
            Log(type + " posted: request=" + requestId + " ok=" + ok + " code=" + code);
        }
        catch (Exception ex)
        {
            Log("post " + type + " failed: " + ex.Message);
        }
    }

    static void OnNavCompleted(object sender, CoreWebView2NavigationCompletedEventArgs e)
    {
        if (e.IsSuccess)
        {
            Log("page loaded");
            if (loading != null) loading.Visible = false;
            return;
        }
        Log("navigation failed: " + e.WebErrorStatus);
        SetLoading("页面加载失败（" + e.WebErrorStatus + "）。请关闭窗口后重新打开。");
    }

    static void OnNewWindow(object sender, CoreWebView2NewWindowRequestedEventArgs e)
    {
        e.Handled = true;
        try
        {
            Process.Start(new ProcessStartInfo(e.Uri) { UseShellExecute = true });
            Log("external link opened in default browser: " + e.Uri);
        }
        catch (Exception ex)
        {
            Log("external link failed: " + ex.Message);
        }
    }

    static void OnProcessFailed(object sender, CoreWebView2ProcessFailedEventArgs e)
    {
        Log("webview process failed: " + e.ProcessFailedKind);
    }

    static void OnClosing(object sender, FormClosingEventArgs e)
    {
        HandleClosing(e, (message, buttons, icon, defaultButton) =>
            MessageBox.Show(form, message, Title, buttons, icon, defaultButton));
    }

    internal delegate DialogResult ClosePrompt(string message, MessageBoxButtons buttons,
        MessageBoxIcon icon, MessageBoxDefaultButton defaultButton);

    internal static void HandleClosing(FormClosingEventArgs e, ClosePrompt showPrompt)
    {
        if (closing) return;
        if (e.CloseReason == CloseReason.UserClosing && !installStarted && HasPendingApply())
        {
            e.Cancel = true;
            if (!ConfirmCloseWithPendingApply(showPrompt)) return;
            e.Cancel = false;
            Log("manual close without installing pending update");
        }
        ShutdownHost();
    }

    static bool ConfirmCloseWithPendingApply(ClosePrompt showPrompt)
    {
        Log("manual close with pending apply; asking user");
        DialogResult answer = showPrompt(
            "有已准备好的更新，是否在关闭时安装？\r\n\r\n"
            + "「是」关闭并安装，完成后自动重新打开。\r\n"
            + "「否」关闭应用，保留更新供稍后安装。\r\n"
            + "「取消」保持当前窗口。",
            MessageBoxButtons.YesNoCancel, MessageBoxIcon.Question, MessageBoxDefaultButton.Button3);
        if (answer != DialogResult.Yes) return answer == DialogResult.No;

        PrecheckResult pre = PrecheckInstall();
        Log("manual close install precheck: " + pre.Code + " ok=" + pre.Ok);
        string code;
        string message = pre.Message;
        if (pre.Ok && StartInstall(pre, out code, out message)) return false;
        return showPrompt("无法立即安装：\r\n" + message
            + "\r\n\r\n是否仍然关闭应用并保留更新，稍后再安装？",
            MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
    }

    static void CloseHost()
    {
        if (closing) return;
        ShutdownHost();
        form.Close();
    }

    static void ShutdownHost()
    {
        closing = true;
        Log("window closing");
        if (loading != null)
        {
            loading.Text = "正在保存并关闭…";
            loading.Visible = true;
            loading.BringToFront();
            try { loading.Refresh(); } catch (Exception) { }
            try { Application.DoEvents(); } catch (Exception) { }
        }
        try
        {
            if (webView != null)
            {
                webView.Dispose();
                webView = null;
            }
        }
        catch (Exception) { }
        StopServer();
    }

    static void SetLoading(string text)
    {
        if (loading == null) return;
        loading.Text = text;
        loading.Visible = true;
        loading.BringToFront();
        try { loading.Refresh(); } catch (Exception) { }
    }

    static void OpenBrowser()
    {
        try
        {
            Process.Start(new ProcessStartInfo(Url) { UseShellExecute = true });
            Log("fallback: default browser opened");
        }
        catch (Exception ex)
        {
            Log("fallback browser failed: " + ex.Message);
        }
    }

    static void FocusExisting()
    {
        try
        {
            for (int i = 0; i < 20; i++)
            {
                IntPtr handle = FindWindowNative(null, Title);
                if (handle != IntPtr.Zero)
                {
                    ShowWindowNative(handle, 9);
                    SetForegroundWindowNative(handle);
                    Log("existing window focused");
                    return;
                }
                Thread.Sleep(150);
            }
            Log("existing window not found");
        }
        catch (Exception ex)
        {
            Log("focus existing failed: " + ex.Message);
        }
    }

    static void Log(string message)
    {
        try
        {
            lock (LogLock)
            {
                Directory.CreateDirectory(Path.GetDirectoryName(LogFile));
                File.AppendAllText(LogFile, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss ") + message + "\r\n");
            }
        }
        catch (Exception) { }
    }

    static void ApplyWindowTheme(bool dark, bool glass)
    {
        try
        {
            if (form == null || form.IsDisposed) return;
            Color bg = dark
                ? (glass ? Color.FromArgb(15, 20, 28) : Color.FromArgb(20, 22, 26))
                : (glass ? Color.FromArgb(243, 246, 250) : Color.FromArgb(243, 241, 234));
            form.BackColor = bg;
            if (webView != null && !webView.IsDisposed)
            {
                try { webView.DefaultBackgroundColor = bg; }
                catch (Exception) { }
            }
            if (!form.IsHandleCreated) return;
            int enabled = dark ? 1 : 0;
            // DWMWA_USE_IMMERSIVE_DARK_MODE: Win10 20H1+/Win11 为 20，旧版 Win10 1903/1909 为 19
            if (DwmSetWindowAttribute(form.Handle, 20, ref enabled, sizeof(int)) != 0)
                DwmSetWindowAttribute(form.Handle, 19, ref enabled, sizeof(int));
        }
        catch (Exception ex)
        {
            Log("apply window theme failed: " + ex.Message);
        }
    }

    [DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

    [DllImport("user32.dll", CharSet = CharSet.Unicode, EntryPoint = "FindWindowW")]
    static extern IntPtr FindWindowNative(string className, string windowName);

    [DllImport("user32.dll", EntryPoint = "ShowWindow")]
    static extern bool ShowWindowNative(IntPtr handle, int command);

    [DllImport("user32.dll", EntryPoint = "SetForegroundWindow")]
    static extern bool SetForegroundWindowNative(IntPtr handle);

    [DllImport("user32.dll")]
    static extern IntPtr GetWindow(IntPtr handle, uint command);

    [DllImport("user32.dll")]
    static extern bool IsWindowVisible(IntPtr handle);

    [DllImport("user32.dll")]
    static extern bool SetWindowPos(IntPtr handle, IntPtr insertAfter, int x, int y, int width, int height, uint flags);
}
