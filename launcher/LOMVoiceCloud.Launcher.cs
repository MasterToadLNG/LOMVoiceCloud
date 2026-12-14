using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

namespace LOMVoiceCloudLauncher
{
    internal static class Program
    {
        [STAThread]
        private static void Main()
        {
            string root = AppDomain.CurrentDomain.BaseDirectory;
            string app = Path.Combine(root, "app");
            string pythonw = Path.Combine(
                app, "Python310", "pythonw.exe");
            string script = Path.Combine(
                app, "desktop", "app.py");
            if (!File.Exists(pythonw) || !File.Exists(script))
            {
                MessageBox.Show(
                    "产品文件不完整，请重新安装。",
                    "LOMVoiceCloud",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return;
            }
            string userRoot = Path.Combine(
                Environment.GetFolderPath(
                    Environment.SpecialFolder.LocalApplicationData),
                "HuoxiaPeiyin");
            string userData = Path.Combine(userRoot, "data");
            try
            {
                ProcessStartInfo info = new ProcessStartInfo
                {
                    FileName = pythonw,
                    Arguments = Quote(script),
                    WorkingDirectory = app,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    WindowStyle = ProcessWindowStyle.Hidden
                };
                info.EnvironmentVariables["HUOXIA_PRODUCT"] = "1";
                info.EnvironmentVariables["HUOXIA_USER_ROOT"] = userRoot;
                info.EnvironmentVariables["HUOXIA_USER_DATA"] = userData;
                info.EnvironmentVariables["LOMVOICE_PRODUCT"] = "1";
                info.EnvironmentVariables["LOMVOICE_DIR"] = userData;
                info.EnvironmentVariables["PYTHONUTF8"] = "1";
                info.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
                info.EnvironmentVariables["PYTHONPATH"] =
                    Path.Combine(app, "engine")
                    + Path.PathSeparator
                    + Path.Combine(app, "python-packages");
                Process.Start(info);
            }
            catch (Exception error)
            {
                MessageBox.Show(
                    "启动失败：\r\n" + error.Message,
                    "LOMVoiceCloud",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
            }
        }

        private static string Quote(string value)
        {
            return "\"" + value.Replace("\"", "\\\"") + "\"";
        }
    }
}
