using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Windows.Forms;
using Microsoft.Win32;

namespace LOMVoiceCloudSetup
{
    internal static class Program
    {
        private const string ProductName = "LOMVoiceCloud";
        private const string LegacyProductName = "活侠传云端配音";
        private const string LauncherName = "LOMVoiceCloud.exe";
        private const string LegacyLauncherName = "启动器.exe";
        private const string InstallKey =
            @"Software\Microsoft\Windows\CurrentVersion\Uninstall\HuoxiaPeiyin";

        [STAThread]
        private static void Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            string executableName = Path.GetFileName(
                Assembly.GetExecutingAssembly().Location);
            bool silent = Array.Exists(
                args, value => string.Equals(
                    value, "/S", StringComparison.OrdinalIgnoreCase));
            bool uninstall = Array.Exists(
                args, value => string.Equals(
                    value, "/uninstall", StringComparison.OrdinalIgnoreCase))
                || string.Equals(
                    executableName, "Uninstall.exe",
                    StringComparison.OrdinalIgnoreCase);
            if (uninstall)
            {
                Uninstall(silent);
                return;
            }
            bool update = Array.Exists(
                args, value => string.Equals(
                    value, "--update", StringComparison.OrdinalIgnoreCase));
            string version = Assembly.GetExecutingAssembly()
                .GetName().Version.ToString(3);
            string defaultDir = Path.Combine(
                Environment.GetFolderPath(
                    Environment.SpecialFolder.LocalApplicationData),
                "Programs", "LOMVoiceCloud");
            string installDir = FindArgument(args, "/D=") ?? defaultDir;
            if (update)
            {
                string pidValue = FindArgument(args, "--pid=");
                int pid;
                if (int.TryParse(pidValue, out pid))
                    WaitForProcess(pid, 120000);
                System.Threading.Thread.Sleep(800);
                try
                {
                    Install(installDir, version, true, true);
                }
                catch (Exception error)
                {
                    MessageBox.Show(
                        "更新失败：\r\n" + error.Message,
                        ProductName,
                        MessageBoxButtons.OK, MessageBoxIcon.Error);
                    LaunchProduct(installDir);
                }
                return;
            }
            if (silent)
            {
                Install(installDir, version, true, false);
                return;
            }
            Application.Run(new InstallerForm(installDir, version));
        }

        private static string FindArgument(string[] args, string prefix)
        {
            foreach (string value in args)
            {
                if (value.StartsWith(
                        prefix, StringComparison.OrdinalIgnoreCase))
                    return value.Substring(prefix.Length).Trim('"');
            }
            return null;
        }

        private static void Install(
            string targetDir, string version, bool desktopShortcut,
            bool launch)
        {
            targetDir = Path.GetFullPath(targetDir);
            Directory.CreateDirectory(targetDir);
            string token = Guid.NewGuid().ToString("N");
            string stagingDir = Path.Combine(
                targetDir, ".install-staging-" + token);
            string backupDir = Path.Combine(
                targetDir, ".install-backup-" + token);
            string appDir = Path.Combine(targetDir, "app");
            string[] rootFiles = new[]
            {
                LauncherName, "使用说明.txt", "product.json"
            };
            string uninstaller = Path.Combine(
                targetDir, "Uninstall.exe");
            bool appInstalled = false;
            bool[] rootTouched = new bool[rootFiles.Length];
            bool uninstallerTouched = false;
            bool installed = false;
            bool rollbackCompleted = false;
            try
            {
                Directory.CreateDirectory(stagingDir);
                ExtractPayload(stagingDir);
                ValidatePayload(stagingDir);
                Directory.CreateDirectory(backupDir);

                if (Directory.Exists(appDir))
                {
                    Directory.Move(
                        appDir, Path.Combine(backupDir, "app"));
                }
                for (int index = 0; index < rootFiles.Length; index++)
                {
                    string current = Path.Combine(
                        targetDir, rootFiles[index]);
                    if (File.Exists(current))
                    {
                        File.Copy(
                            current,
                            Path.Combine(backupDir, rootFiles[index]),
                            true);
                    }
                }
                if (File.Exists(uninstaller))
                {
                    File.Copy(
                        uninstaller,
                        Path.Combine(backupDir, "Uninstall.exe"), true);
                }

                Directory.Move(
                    Path.Combine(stagingDir, "app"), appDir);
                appInstalled = true;
                for (int index = 0; index < rootFiles.Length; index++)
                {
                    File.Copy(
                        Path.Combine(stagingDir, rootFiles[index]),
                        Path.Combine(targetDir, rootFiles[index]),
                        true);
                    rootTouched[index] = true;
                }
                File.Copy(
                    Assembly.GetExecutingAssembly().Location,
                    uninstaller, true);
                File.SetAttributes(
                    uninstaller, FileAttributes.Normal);
                uninstallerTouched = true;

                CreateShortcut(
                    Path.Combine(
                        Environment.GetFolderPath(
                            Environment.SpecialFolder.Programs),
                        ProductName + ".lnk"),
                    targetDir);
                string desktop = Path.Combine(
                    Environment.GetFolderPath(
                        Environment.SpecialFolder.DesktopDirectory),
                    ProductName + ".lnk");
                if (desktopShortcut)
                    CreateShortcut(desktop, targetDir);
                else
                    TryDeleteFile(desktop);
                RegisterUninstall(targetDir, version);
                installed = true;
                foreach (string obsolete in new[]
                {
                    LegacyLauncherName, "配置产品.cmd", "启动游戏.cmd",
                    "启动UI.cmd", "启动UI.vbs", "启动配音.cmd"
                })
                {
                    TryDeleteFile(Path.Combine(targetDir, obsolete));
                }
                TryDeleteFile(Path.Combine(
                    Environment.GetFolderPath(
                        Environment.SpecialFolder.Programs),
                    LegacyProductName + ".lnk"));
                TryDeleteFile(Path.Combine(
                    Environment.GetFolderPath(
                        Environment.SpecialFolder.DesktopDirectory),
                    LegacyProductName + ".lnk"));
            }
            catch (Exception installError)
            {
                try
                {
                    if (appInstalled && Directory.Exists(appDir))
                        DeleteDirectory(appDir);
                    string oldApp = Path.Combine(backupDir, "app");
                    if (!Directory.Exists(appDir)
                            && Directory.Exists(oldApp))
                        Directory.Move(oldApp, appDir);
                    for (int index = 0; index < rootFiles.Length; index++)
                    {
                        if (!rootTouched[index])
                            continue;
                        string current = Path.Combine(
                            targetDir, rootFiles[index]);
                        string backup = Path.Combine(
                            backupDir, rootFiles[index]);
                        if (File.Exists(backup))
                            File.Copy(backup, current, true);
                        else
                            TryDeleteFile(current);
                    }
                    if (uninstallerTouched)
                    {
                        string backup = Path.Combine(
                            backupDir, "Uninstall.exe");
                        if (File.Exists(backup))
                            File.Copy(backup, uninstaller, true);
                        else
                            TryDeleteFile(uninstaller);
                    }
                    rollbackCompleted = true;
                }
                catch (Exception rollbackError)
                {
                    throw new IOException(
                        "安装失败，且自动回滚未完成。旧版本备份保留在："
                        + backupDir + "\n安装错误：" + installError.Message
                        + "\n回滚错误：" + rollbackError.Message,
                        installError);
                }
                throw;
            }
            finally
            {
                TryDeleteDirectory(stagingDir);
                if (installed || rollbackCompleted)
                    TryDeleteDirectory(backupDir);
            }

            if (launch)
            {
                LaunchProduct(targetDir);
            }
        }

        private static void ValidatePayload(string stagingDir)
        {
            string[] required = new[]
            {
                Path.Combine(
                    stagingDir, "app", "Python310", "pythonw.exe"),
                Path.Combine(stagingDir, "app", "desktop", "app.py"),
                Path.Combine(
                    stagingDir, "app", "bepinex",
                    "BepInEx_win_x64_5.4.23.2.zip"),
                Path.Combine(stagingDir, LauncherName),
                Path.Combine(stagingDir, "product.json"),
            };
            foreach (string path in required)
            {
                if (!File.Exists(path))
                    throw new InvalidDataException(
                        "安装包不完整，缺少：" + path);
            }
        }

        private static void LaunchProduct(string targetDir)
        {
            foreach (string name in new[]
            {
                LauncherName, LegacyLauncherName
            })
            {
                string launcher = Path.Combine(targetDir, name);
                if (!File.Exists(launcher))
                    continue;
                Process.Start(new ProcessStartInfo
                {
                    FileName = launcher,
                    WorkingDirectory = targetDir,
                    UseShellExecute = true
                });
                return;
            }
        }

        private static void TryDeleteFile(string path)
        {
            try
            {
                if (File.Exists(path))
                {
                    File.SetAttributes(path, FileAttributes.Normal);
                    File.Delete(path);
                }
            }
            catch
            {
            }
        }

        private static void TryDeleteDirectory(string path)
        {
            try
            {
                if (Directory.Exists(path))
                    DeleteDirectory(path);
            }
            catch
            {
            }
        }

        private static void DeleteDirectory(string path)
        {
            if (!Directory.Exists(path))
                return;
            foreach (string file in Directory.GetFiles(path))
            {
                try
                {
                    File.SetAttributes(file, FileAttributes.Normal);
                }
                catch
                {
                }
            }
            Directory.Delete(path, true);
        }

        private static void ExtractPayload(string targetDir)
        {
            using (Stream stream = Assembly.GetExecutingAssembly()
                .GetManifestResourceStream("payload.zip"))
            {
                if (stream == null)
                    throw new InvalidOperationException("安装包缺少产品数据");
                using (ZipArchive archive = new ZipArchive(
                    stream, ZipArchiveMode.Read))
                {
                    foreach (ZipArchiveEntry entry in archive.Entries)
                    {
                        string destination = Path.GetFullPath(
                            Path.Combine(targetDir, entry.FullName));
                        string root = Path.GetFullPath(targetDir)
                            .TrimEnd(Path.DirectorySeparatorChar)
                            + Path.DirectorySeparatorChar;
                        if (!destination.StartsWith(
                                root, StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException(
                                "安装包包含非法路径");
                        if (string.IsNullOrEmpty(entry.Name))
                        {
                            Directory.CreateDirectory(destination);
                            continue;
                        }
                        Directory.CreateDirectory(
                            Path.GetDirectoryName(destination));
                        entry.ExtractToFile(destination, true);
                    }
                }
            }
        }

        private static void CreateShortcut(string shortcutPath, string target)
        {
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            object shell = Activator.CreateInstance(shellType);
            object shortcut = shellType.InvokeMember(
                "CreateShortcut", BindingFlags.InvokeMethod, null, shell,
                new object[] { shortcutPath });
            Type shortcutType = shortcut.GetType();
            shortcutType.InvokeMember(
                "TargetPath", BindingFlags.SetProperty, null, shortcut,
                new object[] { Path.Combine(target, LauncherName) });
            shortcutType.InvokeMember(
                "Arguments", BindingFlags.SetProperty, null, shortcut,
                new object[] { string.Empty });
            shortcutType.InvokeMember(
                "WorkingDirectory", BindingFlags.SetProperty, null, shortcut,
                new object[] { target });
            shortcutType.InvokeMember(
                "Description", BindingFlags.SetProperty, null, shortcut,
                new object[] { ProductName });
            shortcutType.InvokeMember(
                "Save", BindingFlags.InvokeMethod, null, shortcut,
                new object[0]);
        }

        private static void RegisterUninstall(string targetDir, string version)
        {
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(InstallKey))
            {
                key.SetValue("DisplayName", ProductName);
                key.SetValue("DisplayVersion", version);
                key.SetValue("Publisher", ProductName);
                key.SetValue("InstallLocation", targetDir);
                key.SetValue(
                    "DisplayIcon",
                    Path.Combine(targetDir, "Uninstall.exe"));
                key.SetValue(
                    "UninstallString",
                    Quote(Path.Combine(targetDir, "Uninstall.exe"))
                    + " /uninstall");
                key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            }
        }

        private static void Uninstall(bool silent)
        {
            string targetDir = Path.GetDirectoryName(
                Assembly.GetExecutingAssembly().Location);
            if (!silent
                && MessageBox.Show(
                    "确定卸载“" + ProductName + "”吗？\r\n"
                    + "用户配置、邀请码和本地配音缓存会保留。",
                    "卸载 " + ProductName,
                    MessageBoxButtons.YesNo,
                    MessageBoxIcon.Question) != DialogResult.Yes)
                return;
            if (!CleanupGameRuntime(targetDir))
            {
                Environment.ExitCode = 2;
                if (!silent)
                {
                    MessageBox.Show(
                        "无法安全移除游戏运行组件。\n\n"
                        + "请先完全退出游戏，再重新卸载。"
                        + "产品程序不会在清理失败时被删除。",
                        ProductName,
                        MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
                return;
            }
            Registry.CurrentUser.DeleteSubKeyTree(InstallKey, false);
            foreach (string productName in new[]
            {
                ProductName, LegacyProductName
            })
            {
                string startMenu = Path.Combine(
                    Environment.GetFolderPath(
                        Environment.SpecialFolder.Programs),
                    productName + ".lnk");
                string desktop = Path.Combine(
                    Environment.GetFolderPath(
                        Environment.SpecialFolder.DesktopDirectory),
                    productName + ".lnk");
                if (File.Exists(startMenu)) File.Delete(startMenu);
                if (File.Exists(desktop)) File.Delete(desktop);
            }
            ScheduleSelfDelete(targetDir);
        }

        private static void ScheduleSelfDelete(string targetDir)
        {
            targetDir = Path.GetFullPath(targetDir)
                .TrimEnd(Path.DirectorySeparatorChar,
                    Path.AltDirectorySeparatorChar);
            string parent = Path.GetDirectoryName(targetDir);
            string root = Path.GetPathRoot(targetDir);
            if (string.IsNullOrEmpty(parent)
                    || string.Equals(
                        targetDir, root,
                        StringComparison.OrdinalIgnoreCase))
            {
                throw new InvalidOperationException(
                    "拒绝删除不安全的安装目录：" + targetDir);
            }
            string powershell = Path.Combine(
                Environment.GetFolderPath(
                    Environment.SpecialFolder.System),
                @"WindowsPowerShell\v1.0\powershell.exe");
            if (!File.Exists(powershell))
                throw new FileNotFoundException(
                    "找不到用于完成卸载的系统组件。", powershell);
            string escapedTarget = targetDir.Replace("'", "''");
            string script =
                "$target = '" + escapedTarget + "'; " +
                "Start-Sleep -Milliseconds 1200; " +
                "for ($attempt = 0; $attempt -lt 40; $attempt++) { " +
                "if (-not (Test-Path -LiteralPath $target)) { exit 0 }; " +
                "Remove-Item -LiteralPath $target -Recurse -Force " +
                "-ErrorAction SilentlyContinue; " +
                "if (-not (Test-Path -LiteralPath $target)) { exit 0 }; " +
                "Start-Sleep -Milliseconds 500 }; exit 1";
            string encoded = Convert.ToBase64String(
                Encoding.Unicode.GetBytes(script));
            Process.Start(new ProcessStartInfo
            {
                FileName = powershell,
                Arguments =
                    "-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden "
                    + "-ExecutionPolicy Bypass -EncodedCommand " + encoded,
                WorkingDirectory = parent,
                WindowStyle = ProcessWindowStyle.Hidden,
                UseShellExecute = false,
                CreateNoWindow = true
            });
        }

        private static bool CleanupGameRuntime(string targetDir)
        {
            string userRoot = Path.Combine(
                Environment.GetFolderPath(
                    Environment.SpecialFolder.LocalApplicationData),
                "HuoxiaPeiyin");
            string python = Path.Combine(
                targetDir, "app", "Python310", "python.exe");
            string script = Path.Combine(
                targetDir, "app", "desktop", "bepinex_install.py");
            if (!File.Exists(python) || !File.Exists(script))
                return false;
            try
            {
                ProcessStartInfo info = new ProcessStartInfo
                {
                    FileName = python,
                    Arguments = Quote(script)
                        + " --uninstall-all --user-root "
                        + Quote(userRoot),
                    WorkingDirectory = targetDir,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    WindowStyle = ProcessWindowStyle.Hidden
                };
                using (Process process = Process.Start(info))
                {
                    if (process == null)
                        return false;
                    if (!process.WaitForExit(30000))
                    {
                        try
                        {
                            process.Kill();
                        }
                        catch
                        {
                        }
                        return false;
                    }
                    return process.ExitCode == 0;
                }
            }
            catch
            {
                return false;
            }
        }

        private static void WaitForProcess(int pid, int timeoutMs)
        {
            try
            {
                Process process = Process.GetProcessById(pid);
                process.WaitForExit(timeoutMs);
            }
            catch
            {
            }
        }

        private static string Quote(string value)
        {
            return "\"" + value.Replace("\"", "\\\"") + "\"";
        }

        private sealed class InstallerForm : Form
        {
            private readonly TextBox _path;
            private readonly CheckBox _desktop;
            private readonly CheckBox _launch;
            private readonly string _version;

            public InstallerForm(string path, string version)
            {
                _version = version;
                Text = ProductName + " 安装器";
                ClientSize = new Size(560, 250);
                FormBorderStyle = FormBorderStyle.FixedDialog;
                MaximizeBox = false;
                StartPosition = FormStartPosition.CenterScreen;

                Controls.Add(new Label
                {
                    Text = ProductName + "  " + version,
                    Font = new Font("Microsoft YaHei UI", 16, FontStyle.Bold),
                    AutoSize = true,
                    Location = new Point(24, 20)
                });
                Controls.Add(new Label
                {
                    Text = "安装到当前用户目录，不需要管理员权限。",
                    AutoSize = true,
                    Location = new Point(26, 62)
                });
                _path = new TextBox
                {
                    Text = path,
                    Location = new Point(26, 94),
                    Width = 410
                };
                Controls.Add(_path);
                Button browse = new Button
                {
                    Text = "选择...",
                    Location = new Point(444, 92),
                    Width = 88
                };
                browse.Click += delegate
                {
                    using (FolderBrowserDialog dialog = new FolderBrowserDialog())
                    {
                        dialog.SelectedPath = _path.Text;
                        if (dialog.ShowDialog(this) == DialogResult.OK)
                            _path.Text = dialog.SelectedPath;
                    }
                };
                Controls.Add(browse);
                _desktop = new CheckBox
                {
                    Text = "创建桌面快捷方式",
                    Checked = true,
                    AutoSize = true,
                    Location = new Point(26, 130)
                };
                Controls.Add(_desktop);
                _launch = new CheckBox
                {
                    Text = "安装完成后启动配置界面",
                    Checked = true,
                    AutoSize = true,
                    Location = new Point(26, 154)
                };
                Controls.Add(_launch);
                Button install = new Button
                {
                    Text = "安装",
                    Location = new Point(350, 194),
                    Width = 88
                };
                install.Click += InstallClicked;
                Controls.Add(install);
                Button cancel = new Button
                {
                    Text = "取消",
                    DialogResult = DialogResult.Cancel,
                    Location = new Point(444, 194),
                    Width = 88
                };
                Controls.Add(cancel);
                AcceptButton = install;
                CancelButton = cancel;
            }

            private void InstallClicked(object sender, EventArgs args)
            {
                string target = _path.Text.Trim();
                if (target.Length == 0)
                    return;
                try
                {
                    Cursor = Cursors.WaitCursor;
                    Install(
                        target, _version, _desktop.Checked, _launch.Checked);
                    MessageBox.Show(
                        "安装完成。", ProductName,
                        MessageBoxButtons.OK, MessageBoxIcon.Information);
                    Close();
                }
                catch (Exception error)
                {
                    MessageBox.Show(
                        "安装失败：\r\n" + error.Message,
                        ProductName,
                        MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
                finally
                {
                    Cursor = Cursors.Default;
                }
            }
        }
    }
}
