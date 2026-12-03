using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Net.Cache;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

namespace MusicAnalyzerLauncher
{
    internal static class Program
    {
        [STAThread]
        private static void Main()
        {
            try
            {
                ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072;
            }
            catch
            {
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new LauncherForm());
        }
    }

    internal sealed class ReleaseInfo
    {
        public string Tag;
        public string ZipUrl;
        public string SumsUrl;
        public string ZipSha256;
    }

    internal sealed class LauncherForm : Form
    {
        private static readonly Encoding Utf8NoBom = new UTF8Encoding(false);
        private readonly Label pathLabel;
        private readonly TextBox pathBox;
        private readonly Button browseButton;
        private readonly Label statusLabel;
        private readonly ProgressBar progress;
        private readonly TextBox logBox;
        private readonly Button mainButton;
        private readonly Button launchButton;
        private readonly Button checkButton;
        private readonly Button openButton;
        private string home;
        private readonly string repo;
        private readonly string apiBase;
        private string versionFile;
        private string logFile;
        private bool busy;

        public LauncherForm()
        {
            Text = "Music Analyzer 安装 / 更新";
            ClientSize = new Size(640, 470);
            MinimumSize = new Size(620, 440);
            StartPosition = FormStartPosition.CenterScreen;
            Font = new Font("Microsoft YaHei UI", 9F);

            string envHome = Environment.GetEnvironmentVariable("MUSICANALYZER_HOME");
            string savedPath = ReadSavedPath();
            string exeDir = Path.GetDirectoryName(Application.ExecutablePath);
            bool portable = File.Exists(Path.Combine(exeDir, "portable.flag"));
            if (!string.IsNullOrEmpty(envHome))
                home = Path.GetFullPath(envHome);
            else if (!string.IsNullOrEmpty(savedPath))
                home = savedPath;
            else if (portable)
                home = exeDir;
            else
                home = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "MusicAnalyzer");
            Directory.CreateDirectory(home);

            repo = GetEnv("MUSICANALYZER_REPO", "nestlone/MusicAnalyzer");
            apiBase = GetEnv("MUSICANALYZER_API", "https://api.github.com").TrimEnd('/');
            versionFile = Path.Combine(home, ".version");
            logFile = Path.Combine(home, "launcher.log");

            pathLabel = new Label();
            pathLabel.Text = "安装目录";
            pathLabel.SetBounds(16, 14, 70, 24);

            pathBox = new TextBox();
            pathBox.SetBounds(90, 12, 444, 24);
            pathBox.Text = home;

            browseButton = new Button();
            browseButton.Text = "浏览…";
            browseButton.SetBounds(540, 10, 84, 28);
            browseButton.Click += delegate { BrowseFolder(); };

            statusLabel = new Label();
            statusLabel.Text = "准备中…";
            statusLabel.AutoSize = false;
            statusLabel.SetBounds(16, 48, 608, 24);

            progress = new ProgressBar();
            progress.SetBounds(16, 76, 608, 16);
            progress.Style = ProgressBarStyle.Marquee;
            progress.MarqueeAnimationSpeed = 0;

            logBox = new TextBox();
            logBox.Multiline = true;
            logBox.ReadOnly = true;
            logBox.ScrollBars = ScrollBars.Vertical;
            logBox.SetBounds(16, 102, 608, 286);
            logBox.BackColor = Color.FromArgb(30, 34, 42);
            logBox.ForeColor = Color.FromArgb(218, 224, 235);
            logBox.Font = new Font("Consolas", 9F);

            mainButton = new Button();
            mainButton.Text = "安装 / 更新并启动";
            mainButton.SetBounds(16, 406, 170, 34);
            mainButton.Click += delegate { StartFlow(true); };

            launchButton = new Button();
            launchButton.Text = "仅启动";
            launchButton.SetBounds(194, 406, 100, 34);
            launchButton.Click += delegate { StartFlow(false); };

            checkButton = new Button();
            checkButton.Text = "检查更新";
            checkButton.SetBounds(302, 406, 100, 34);
            checkButton.Click += delegate { StartFlow(true); };

            openButton = new Button();
            openButton.Text = "打开安装目录";
            openButton.SetBounds(502, 406, 122, 34);
            openButton.Click += delegate { OpenHome(); };

            Controls.Add(pathLabel);
            Controls.Add(pathBox);
            Controls.Add(browseButton);
            Controls.Add(statusLabel);
            Controls.Add(progress);
            Controls.Add(logBox);
            Controls.Add(mainButton);
            Controls.Add(launchButton);
            Controls.Add(checkButton);
            Controls.Add(openButton);

            Load += delegate
            {
                bool autoStart = !string.IsNullOrEmpty(envHome) ||
                    !string.IsNullOrEmpty(savedPath) ||
                    (portable && File.Exists(Path.Combine(home, "main.py")));
                Log("安装目录: " + home);
                if (autoStart)
                {
                    StartFlow(true);
                }
                else
                {
                    SetStatus("请选择安装目录，然后点击“安装 / 更新并启动”");
                    SetProgress(0);
                    SetButtons(true);
                }
            };
        }

        private static string LauncherDataDir()
        {
            return Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "MusicAnalyzerLauncher");
        }

        private static string ReadSavedPath()
        {
            try
            {
                string file = Path.Combine(LauncherDataDir(), "install.txt");
                if (!File.Exists(file))
                    return "";
                return File.ReadAllText(file, Encoding.UTF8).Trim();
            }
            catch
            {
                return "";
            }
        }

        private static void SaveSavedPath(string path)
        {
            try
            {
                string dir = LauncherDataDir();
                Directory.CreateDirectory(dir);
                File.WriteAllText(Path.Combine(dir, "install.txt"), path, Utf8NoBom);
            }
            catch
            {
            }
        }

        private void BrowseFolder()
        {
            using (FolderBrowserDialog dialog = new FolderBrowserDialog())
            {
                dialog.Description = "选择 Music Analyzer 安装目录";
                dialog.SelectedPath = pathBox.Text;
                dialog.ShowNewFolderButton = true;
                if (dialog.ShowDialog(this) == DialogResult.OK)
                    pathBox.Text = dialog.SelectedPath;
            }
        }

        private string ResolveInstallPath()
        {
            string value = pathBox.Text.Trim();
            if (string.IsNullOrEmpty(value))
                throw new Exception("安装目录不能为空");
            string full = Path.GetFullPath(value);
            Directory.CreateDirectory(full);
            string probe = Path.Combine(full, ".write_test_" + Guid.NewGuid().ToString("N"));
            File.WriteAllText(probe, "ok", Encoding.UTF8);
            File.Delete(probe);
            return full;
        }

        private static string GetEnv(string name, string fallback)
        {
            string value = Environment.GetEnvironmentVariable(name);
            return string.IsNullOrEmpty(value) ? fallback : value;
        }

        private void StartFlow(bool launchAfter)
        {
            if (busy)
                return;
            string chosen;
            try
            {
                chosen = ResolveInstallPath();
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "安装目录不可用：\n" + ex.Message,
                    "安装目录", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            home = chosen;
            pathBox.Text = home;
            versionFile = Path.Combine(home, ".version");
            logFile = Path.Combine(home, "launcher.log");
            SaveSavedPath(home);
            Log("安装目录: " + home);
            busy = true;
            SetButtons(false);
            SetProgress(-1);
            ThreadStart starter = delegate { RunFlow(launchAfter); };
            Thread thread = new Thread(starter);
            thread.IsBackground = true;
            thread.Start();
        }

        private void RunFlow(bool launchAfter)
        {
            try
            {
                SetStatus("检查更新…");
                Log("开始检查 GitHub Release…");
                string localVersion = ReadVersion();
                bool hasApp = File.Exists(Path.Combine(home, "main.py"));
                bool force = GetEnv("MUSICANALYZER_FORCE_UPDATE", "") == "1";
                string directZip = GetEnv("MUSICANALYZER_ZIP_URL", "");
                string pendingVersion = null;
                string pendingZipSum = null;

                ReleaseInfo release = null;
                if (!string.IsNullOrEmpty(directZip))
                {
                    release = new ReleaseInfo();
                    release.Tag = "direct";
                    release.ZipUrl = directZip;
                    release.SumsUrl = null;
                }
                else
                {
                    try
                    {
                        release = QueryLatestDirect();
                        Log("已连接最新 Release 直链");
                    }
                    catch (Exception directError)
                    {
                        Log("直连检查失败: " + directError.Message);
                        try
                        {
                            release = QueryLatestRelease();
                            Log("已通过 GitHub API 获取 Release");
                        }
                        catch (Exception ex)
                        {
                            Log("检查更新失败: " + ex.Message);
                            if (!hasApp)
                                throw new Exception(
                                    "未安装，且无法访问 GitHub Release: " + ex.Message);
                        }
                    }
                }

                if (release != null && (!string.IsNullOrEmpty(release.ZipUrl)))
                {
                    bool sameArchive = hasApp &&
                        !string.IsNullOrEmpty(release.ZipSha256) &&
                        string.Equals(ReadZipSum(), release.ZipSha256,
                            StringComparison.OrdinalIgnoreCase);
                    bool needUpdate;
                    if (force || !hasApp)
                        needUpdate = true;
                    else if (!string.IsNullOrEmpty(release.ZipSha256))
                        needUpdate = !sameArchive;
                    else
                        needUpdate = release.Tag != localVersion;

                    if (needUpdate)
                    {
                        Log("发现版本: " + release.Tag + "，本地: " +
                            (string.IsNullOrEmpty(localVersion) ? "未安装" : localVersion));
                        DownloadAndApply(release);
                        pendingVersion = release.Tag;
                        pendingZipSum = release.ZipSha256;
                        localVersion = release.Tag;
                    }
                    else
                    {
                        Log("已是最新版本: " +
                            (string.IsNullOrEmpty(localVersion) ? release.Tag : localVersion));
                    }
                }
                else if (!hasApp)
                {
                    throw new Exception("没有找到可用的 Release 安装包");
                }

                if (SetupNeeded())
                {
                    if (!EnsurePython())
                    {
                        Finish(false);
                        return;
                    }
                    SetStatus("安装 Python 依赖…");
                    SetProgress(-1);
                    Log("运行 setup.bat 安装/更新依赖…");
                    int code = RunSetup();
                    if (code != 0)
                        throw new Exception("setup.bat 退出码 " + code + "，请查看上方日志");
                    SaveRequirementsFingerprint();
                }

                if (!string.IsNullOrEmpty(pendingVersion))
                {
                    File.WriteAllText(versionFile, pendingVersion, Utf8NoBom);
                    Log("已记录版本: " + pendingVersion);
                }
                if (!string.IsNullOrEmpty(pendingZipSum))
                {
                    File.WriteAllText(Path.Combine(home, ".zipsum"), pendingZipSum, Utf8NoBom);
                }

                CopyLauncher();
                CreateShortcuts();
                CheckFfmpeg();

                if (launchAfter)
                {
                    SetStatus("启动 Music Analyzer…");
                    LaunchApp();
                }
                else
                {
                    SetStatus("环境已就绪");
                    Finish(true);
                }
            }
            catch (Exception ex)
            {
                Log("错误: " + ex.Message);
                SetStatus("失败：" + ex.Message);
                Finish(false);
            }
        }

        private ReleaseInfo QueryLatestDirect()
        {
            string baseUrl = "https://github.com/" + repo + "/releases/latest/download/";
            string nonce = "?t=" + DateTime.UtcNow.Ticks;
            using (WebClient client = NewClient())
            {
                string sums = client.DownloadString(baseUrl + "SHA256SUMS.txt" + nonce);
                string hash = null;
                string[] lines = sums.Split('\n');
                foreach (string raw in lines)
                {
                    string line = raw.Trim();
                    if (line.EndsWith("MusicAnalyzer.zip", StringComparison.OrdinalIgnoreCase))
                    {
                        int space = line.IndexOf(' ');
                        if (space > 0)
                            hash = line.Substring(0, space);
                    }
                }
                if (string.IsNullOrEmpty(hash))
                    throw new Exception("直连校验文件中没有 MusicAnalyzer.zip");
                ReleaseInfo info = new ReleaseInfo();
                info.ZipUrl = baseUrl + "MusicAnalyzer.zip" + nonce;
                info.SumsUrl = baseUrl + "SHA256SUMS.txt" + nonce;
                info.ZipSha256 = hash;
                string version = null;
                try
                {
                    version = client.DownloadString(baseUrl + "version.txt" + nonce).Trim();
                }
                catch
                {
                    try
                    {
                        version = client.DownloadString(baseUrl + "VERSION" + nonce).Trim();
                    }
                    catch
                    {
                    }
                }
                info.Tag = string.IsNullOrEmpty(version) ? "latest" : version;
                return info;
            }
        }

        private ReleaseInfo QueryLatestRelease()
        {
            string url = apiBase + "/repos/" + repo + "/releases/latest";
            string json;
            using (WebClient client = NewClient())
            {
                client.Headers["Accept"] = "application/vnd.github+json";
                json = client.DownloadString(url);
            }
            Match tagMatch = Regex.Match(json, "\"tag_name\"\\s*:\\s*\"([^\"]+)\"");
            if (!tagMatch.Success)
                throw new Exception("Release 中没有 tag_name");
            ReleaseInfo info = new ReleaseInfo();
            info.Tag = tagMatch.Groups[1].Value;
            info.ZipUrl = FindAsset(json, "MusicAnalyzer.zip");
            info.SumsUrl = FindAsset(json, "SHA256SUMS.txt");
            return info;
        }

        private static string FindAsset(string json, string fileName)
        {
            MatchCollection matches = Regex.Matches(
                json, "\"browser_download_url\"\\s*:\\s*\"([^\"]+)\"");
            foreach (Match match in matches)
            {
                string url = match.Groups[1].Value.Replace("\\/", "/");
                string decoded;
                try { decoded = Uri.UnescapeDataString(url); }
                catch { decoded = url; }
                if (decoded.EndsWith("/" + fileName, StringComparison.OrdinalIgnoreCase))
                    return url;
            }
            return null;
        }

        private void DownloadAndApply(ReleaseInfo release)
        {
            string tempDir = Path.Combine(
                Path.GetTempPath(),
                "MusicAnalyzerUpdate_" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(tempDir);
            string zipPath = Path.Combine(tempDir, "MusicAnalyzer.zip");
            try
            {
                SetStatus("下载 " + release.Tag + "…");
                Log("下载: " + release.ZipUrl);
                using (WebClient client = NewClient())
                {
                    client.DownloadProgressChanged += delegate(object sender, DownloadProgressChangedEventArgs e)
                    {
                        SetProgress(e.ProgressPercentage);
                    };
                    client.DownloadFile(release.ZipUrl, zipPath);
                }
                VerifyChecksum(release, zipPath);
                SetStatus("解压更新包…");
                string extractDir = Path.Combine(tempDir, "payload");
                ZipFile.ExtractToDirectory(zipPath, extractDir);
                ApplyPayload(extractDir);
                Log("已解压更新包: " + release.Tag);
            }
            finally
            {
                try { Directory.Delete(tempDir, true); }
                catch { }
            }
        }

        private void VerifyChecksum(ReleaseInfo release, string zipPath)
        {
            if (string.IsNullOrEmpty(release.SumsUrl))
            {
                Log("未提供 SHA256SUMS.txt，跳过校验");
                return;
            }
            try
            {
                using (WebClient client = NewClient())
                {
                    string sums = client.DownloadString(release.SumsUrl);
                    string expected = null;
                    string[] lines = sums.Split('\n');
                    foreach (string raw in lines)
                    {
                        string line = raw.Trim();
                        if (line.EndsWith("MusicAnalyzer.zip", StringComparison.OrdinalIgnoreCase))
                        {
                            int space = line.IndexOf(' ');
                            if (space > 0)
                                expected = line.Substring(0, space);
                        }
                    }
                    if (string.IsNullOrEmpty(expected))
                    {
                        Log("校验文件中没有 MusicAnalyzer.zip 的哈希，跳过校验");
                        return;
                    }
                    string actual = ComputeSha256(zipPath);
                    if (!string.Equals(expected, actual, StringComparison.OrdinalIgnoreCase))
                        throw new Exception("安装包 SHA-256 校验失败");
                    Log("SHA-256 校验通过");
                }
            }
            catch (Exception ex)
            {
                throw new Exception("校验失败: " + ex.Message);
            }
        }

        private void ApplyPayload(string sourceRoot)
        {
            string appDir = Path.Combine(home, "app");
            string guiDir = Path.Combine(home, "gui");
            if (Directory.Exists(appDir))
                Directory.Delete(appDir, true);
            if (Directory.Exists(guiDir))
                Directory.Delete(guiDir, true);

            string rootFull = Path.GetFullPath(sourceRoot);
            string[] files = Directory.GetFiles(sourceRoot, "*", SearchOption.AllDirectories);
            foreach (string file in files)
            {
                string relative = file.Substring(rootFull.Length).TrimStart('\\', '/');
                string lower = relative.Replace('\\', '/').ToLowerInvariant();
                if (lower == "config.json" || lower == "musicanalyzersetup.exe" ||
                    lower.StartsWith("outputs/") || lower.StartsWith(".venv/") ||
                    lower.StartsWith(".git/") || lower.StartsWith("launcher.log") ||
                    lower.Contains("/__pycache__/") || lower.StartsWith("__pycache__/") ||
                    lower == ".version" || lower == ".mirror_env.bat" ||
                    lower == ".zipsum")
                    continue;
                string target = Path.Combine(home, relative);
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                File.Copy(file, target, true);
            }
        }

        private bool EnsurePython()
        {
            string python = FindPython();
            if (string.IsNullOrEmpty(python))
            {
                Log("未检测到 Python 3.10+。");
                Invoke(new Action(delegate
                {
                    DialogResult result = MessageBox.Show(this,
                        "未检测到 Python 3.10+。\n\n是否打开 Python 官方下载页？",
                        "需要 Python", MessageBoxButtons.YesNo, MessageBoxIcon.Warning);
                    if (result == DialogResult.Yes)
                        OpenUrl("https://www.python.org/downloads/windows/");
                }));
                return false;
            }
            Log("Python: " + python);
            return true;
        }

        private int RunSetup()
        {
            string script = Path.Combine(home, "setup.bat");
            if (!File.Exists(script))
                throw new Exception("setup.bat 不存在");
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = "cmd.exe";
            psi.Arguments = "/c setup.bat --no-pause";
            psi.WorkingDirectory = home;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            string tools = Path.Combine(home, "tools", "ffmpeg", "bin");
            if (Directory.Exists(tools))
                psi.EnvironmentVariables["PATH"] = tools + ";" +
                    (Environment.GetEnvironmentVariable("PATH") ?? "");
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            using (Process process = new Process())
            {
                process.StartInfo = psi;
                process.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e)
                {
                    if (e.Data != null) Log(e.Data);
                };
                process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e)
                {
                    if (e.Data != null) Log(e.Data);
                };
                process.Start();
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                process.WaitForExit();
                return process.ExitCode;
            }
        }

        private void LaunchApp()
        {
            if (GetEnv("MUSICANALYZER_NO_LAUNCH", "") == "1")
            {
                Log("测试模式：跳过启动");
                Finish(true);
                return;
            }
            string pythonw = Path.Combine(home, ".venv", "Scripts", "pythonw.exe");
            if (!File.Exists(pythonw))
                pythonw = FindPythonw();
            if (string.IsNullOrEmpty(pythonw))
                throw new Exception("没有找到 pythonw.exe");
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = pythonw;
            psi.Arguments = "main.py";
            psi.WorkingDirectory = home;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            string tools = Path.Combine(home, "tools", "ffmpeg", "bin");
            if (Directory.Exists(tools))
                psi.EnvironmentVariables["PATH"] = tools + ";" +
                    (Environment.GetEnvironmentVariable("PATH") ?? "");
            Process.Start(psi);
            Log("已启动 Music Analyzer");
            SetStatus("已启动");
            Finish(true);
            Thread.Sleep(300);
            Invoke(new Action(Close));
        }

        private void CopyLauncher()
        {
            if (GetEnv("MUSICANALYZER_NO_SHORTCUTS", "") == "1")
                return;
            try
            {
                string source = Application.ExecutablePath;
                string target = Path.Combine(home, "MusicAnalyzer.exe");
                if (!string.Equals(Path.GetFullPath(source), Path.GetFullPath(target), StringComparison.OrdinalIgnoreCase))
                {
                    File.Copy(source, target, true);
                    Log("启动器已复制到: " + target);
                }
            }
            catch (Exception ex)
            {
                Log("复制启动器失败: " + ex.Message);
            }
        }

        private void CreateShortcuts()
        {
            if (GetEnv("MUSICANALYZER_NO_SHORTCUTS", "") == "1")
                return;
            try
            {
                string target = Path.Combine(home, "MusicAnalyzer.exe");
                if (!File.Exists(target))
                    return;
                string icon = Path.Combine(home, "assets", "MusicAnalyzer.ico");
                if (!File.Exists(icon))
                    icon = target;
                string desktop = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory),
                    "Music Analyzer.lnk");
                string programs = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.Programs),
                    "Music Analyzer.lnk");
                string script = string.Format(
                    "$w=New-Object -ComObject WScript.Shell; foreach($p in @('{0}','{1}')) {{ $s=$w.CreateShortcut($p); $s.TargetPath='{2}'; $s.WorkingDirectory='{3}'; $s.IconLocation='{4},0'; $s.Save() }}",
                    EscapePs(desktop), EscapePs(programs), EscapePs(target), EscapePs(home), EscapePs(icon));
                RunHidden("powershell.exe",
                    "-NoProfile -ExecutionPolicy Bypass -Command \"" + script + "\"",
                    home);
            }
            catch (Exception ex)
            {
                Log("创建快捷方式失败: " + ex.Message);
            }
        }

        private static string EscapePs(string value)
        {
            return value.Replace("'", "''");
        }

        private void CheckFfmpeg()
        {
            string local = Path.Combine(home, "tools", "ffmpeg", "bin", "ffmpeg.exe");
            if (!string.IsNullOrEmpty(Where("ffmpeg")) || File.Exists(local))
            {
                Log("ffmpeg 已就绪");
                return;
            }
            Log("未找到 ffmpeg；应用启动后会自动下载到 tools\\ffmpeg");
        }

        private bool SetupNeeded()
        {
            string venvPython = Path.Combine(home, ".venv", "Scripts", "pythonw.exe");
            if (!File.Exists(venvPython))
                return true;
            string fingerprint = RequirementsFingerprint();
            if (string.IsNullOrEmpty(fingerprint))
                return false;
            string marker = Path.Combine(home, ".requirements.sha");
            try
            {
                return !File.Exists(marker) || File.ReadAllText(marker).Trim() != fingerprint;
            }
            catch
            {
                return true;
            }
        }

        private string RequirementsFingerprint()
        {
            string[] names = new string[] { "requirements.txt", "requirements-demucs.txt" };
            StringBuilder builder = new StringBuilder();
            foreach (string name in names)
            {
                string path = Path.Combine(home, name);
                if (!File.Exists(path))
                    continue;
                builder.Append(name).Append('=').Append(ComputeSha256(path)).Append(';');
            }
            return builder.ToString();
        }

        private void SaveRequirementsFingerprint()
        {
            string fingerprint = RequirementsFingerprint();
            if (string.IsNullOrEmpty(fingerprint))
                return;
            try
            {
                File.WriteAllText(Path.Combine(home, ".requirements.sha"), fingerprint, Utf8NoBom);
            }
            catch
            {
            }
        }

        private string ReadVersion()
        {
            try
            {
                if (File.Exists(versionFile))
                    return File.ReadAllText(versionFile, Encoding.UTF8).Trim();
            }
            catch
            {
            }
            return "";
        }

        private string ReadZipSum()
        {
            try
            {
                string path = Path.Combine(home, ".zipsum");
                if (File.Exists(path))
                    return File.ReadAllText(path, Encoding.UTF8).Trim();
            }
            catch
            {
            }
            return "";
        }

        private static WebClient NewClient()
        {
            WebClient client = new WebClient();
            client.Headers["User-Agent"] = "MusicAnalyzerLauncher/1.0";
            client.Headers["Cache-Control"] = "no-cache";
            client.Headers["Pragma"] = "no-cache";
            client.CachePolicy = new RequestCachePolicy(RequestCacheLevel.NoCacheNoStore);
            return client;
        }

        private static string FindPython()
        {
            string py = Where("py");
            if (!string.IsNullOrEmpty(py) && RunHidden("py", "-3 -c \"import sys; print(sys.version)\"", null) == 0)
                return py;
            string python = Where("python");
            if (!string.IsNullOrEmpty(python) && RunHidden("python", "-c \"import sys; print(sys.version)\"", null) == 0)
                return python;
            return null;
        }

        private static string FindPythonw()
        {
            string pythonw = Where("pythonw");
            if (!string.IsNullOrEmpty(pythonw))
                return pythonw;
            return null;
        }

        private static string Where(string name)
        {
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = "where";
            psi.Arguments = name;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            try
            {
                using (Process p = Process.Start(psi))
                {
                    string output = p.StandardOutput.ReadToEnd();
                    p.WaitForExit();
                    if (p.ExitCode != 0)
                        return null;
                    string[] lines = output.Split(new string[] { "\r\n", "\n" }, StringSplitOptions.RemoveEmptyEntries);
                    return lines.Length > 0 ? lines[0].Trim() : null;
                }
            }
            catch
            {
                return null;
            }
        }

        private static int RunHidden(string fileName, string arguments, string workingDirectory)
        {
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = fileName;
            psi.Arguments = arguments;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            if (!string.IsNullOrEmpty(workingDirectory))
                psi.WorkingDirectory = workingDirectory;
            try
            {
                using (Process p = Process.Start(psi))
                {
                    p.WaitForExit();
                    return p.ExitCode;
                }
            }
            catch
            {
                return -1;
            }
        }

        private static string ComputeSha256(string path)
        {
            using (SHA256 sha = SHA256.Create())
            using (FileStream stream = File.OpenRead(path))
            {
                byte[] hash = sha.ComputeHash(stream);
                StringBuilder builder = new StringBuilder();
                foreach (byte b in hash)
                    builder.Append(b.ToString("x2"));
                return builder.ToString();
            }
        }

        private void SetButtons(bool enabled)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action<bool>(SetButtons), enabled);
                return;
            }
            pathBox.Enabled = enabled;
            browseButton.Enabled = enabled;
            mainButton.Enabled = enabled;
            launchButton.Enabled = enabled;
            checkButton.Enabled = enabled;
        }

        private void SetStatus(string text)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action<string>(SetStatus), text);
                return;
            }
            statusLabel.Text = text;
        }

        private void SetProgress(int percent)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action<int>(SetProgress), percent);
                return;
            }
            if (percent < 0)
            {
                progress.Style = ProgressBarStyle.Marquee;
                progress.MarqueeAnimationSpeed = 30;
            }
            else
            {
                progress.Style = ProgressBarStyle.Continuous;
                progress.MarqueeAnimationSpeed = 0;
                progress.Value = Math.Max(0, Math.Min(100, percent));
            }
        }

        private void Log(string message)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action<string>(Log), message);
                return;
            }
            string line = "[" + DateTime.Now.ToString("HH:mm:ss") + "] " + message;
            logBox.AppendText(line + "\r\n");
            try { File.AppendAllText(logFile, line + "\r\n", Utf8NoBom); }
            catch { }
        }

        private void Finish(bool ok)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action<bool>(Finish), ok);
                return;
            }
            busy = false;
            SetButtons(true);
            if (ok)
            {
                progress.Style = ProgressBarStyle.Continuous;
                progress.Value = 100;
            }
            else
            {
                progress.Style = ProgressBarStyle.Continuous;
                progress.Value = 0;
            }
        }

        private void OpenHome()
        {
            try { Process.Start(home); }
            catch { }
        }

        private static void OpenUrl(string url)
        {
            try { Process.Start(url); }
            catch { }
        }
    }
}
