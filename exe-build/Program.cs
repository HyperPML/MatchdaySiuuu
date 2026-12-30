using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("MatchdaySiu")]
[assembly: AssemblyDescription("MatchdaySiu · 五大联赛足球比赛日历 · 可切换主队 · 离线看板")]
[assembly: AssemblyProduct("MatchdaySiu")]
[assembly: AssemblyCompany("MatchdaySiu")]
[assembly: AssemblyCopyright("2026")]
[assembly: AssemblyVersion("4.18.0.0")]
[assembly: AssemblyFileVersion("4.18.0.0")]

namespace MatchdayCalendar
{
    internal static class Program
    {
        private const string ResourceName = "MatchdayCalendar.payload.html";
        private const string HtmlFileName = "足球比赛日历.html";

        [STAThread]
        private static int Main(string[] args)
        {
            try
            {
                bool noOpen = false;
                string explicitOutput = null;

                for (int i = 0; i < args.Length; i++)
                {
                    string arg = args[i];
                    if (arg == "--help" || arg == "/?" || arg == "-h")
                    {
                        ShowHelp();
                        return 0;
                    }
                    if (arg == "--no-open" || arg == "--extract-default")
                    {
                        noOpen = true;
                        continue;
                    }
                    if (arg == "--extract-html")
                    {
                        if (i + 1 >= args.Length)
                            throw new ArgumentException("--extract-html 后面需要输出文件路径。");
                        explicitOutput = args[++i];
                        continue;
                    }
                }

                byte[] payload = LoadPayload();

                // 维护/自动化入口：只把内嵌 HTML 原样写出，不启动浏览器。
                if (explicitOutput != null)
                {
                    string target = Path.GetFullPath(explicitOutput);
                    if (Directory.Exists(target))
                        target = Path.Combine(target, HtmlFileName);
                    WriteIfChanged(target, payload);
                    return 0;
                }

                // 默认流程：按顺序尝试多个可写位置。某些公司电脑、受限沙箱或受控文件夹策略
                // 会拒绝向 LocalAppData/TEMP 写文件，所以 EXE 同目录也是合法的回退位置。
                string htmlPath = ExtractToWritableLocation(payload);
                string appDir = Path.GetDirectoryName(htmlPath);

                if (noOpen)
                    return 0;

                // 调用系统文件关联，用默认浏览器打开这个完全离线的单文件看板。
                ProcessStartInfo startInfo = new ProcessStartInfo();
                startInfo.FileName = htmlPath;
                startInfo.UseShellExecute = true;
                startInfo.WorkingDirectory = appDir;
                Process launched = Process.Start(startInfo);
                if (launched == null)
                    throw new InvalidOperationException("系统未能启动默认浏览器。");
                return 0;
            }
            catch (Exception ex)
            {
                // 诊断日志写入当前用户临时目录，便于在无交互/受限环境下定位问题。
                try
                {
                    string logPath = Path.Combine(Path.GetTempPath(), "MatchdayCalendar-launcher-error.log");
                    File.WriteAllText(logPath,
                        DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "\r\n" + ex.ToString() + "\r\n" +
                        "LocalAppData=" + Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData) + "\r\n" +
                        "Temp=" + Path.GetTempPath() + "\r\n",
                        new UTF8Encoding(true));
                }
                catch { }
                try
                {
                    MessageBox.Show(
                        "MatchdaySiu 启动失败：\n" + ex.Message +
                        "\n\n请确认 Windows 默认浏览器可用后重试。\n如果仍无法启动，可以直接打开压缩包内的 HTML 文件。",
                        "MatchdaySiu", MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
                catch
                {
                    // 极端情况下连消息框也不可用，返回非零退出码。
                }
                return 1;
            }
        }

        private static byte[] LoadPayload()
        {
            Assembly assembly = Assembly.GetExecutingAssembly();
            using (Stream stream = assembly.GetManifestResourceStream(ResourceName))
            {
                if (stream == null)
                    throw new InvalidOperationException("EXE 内找不到内嵌的看板资源。");
                using (MemoryStream memory = new MemoryStream())
                {
                    byte[] buffer = new byte[65536];
                    int read;
                    while ((read = stream.Read(buffer, 0, buffer.Length)) > 0)
                        memory.Write(buffer, 0, read);
                    byte[] data = memory.ToArray();
                    if (data.Length < 1000000)
                        throw new InvalidDataException("内嵌看板资源不完整。");
                    return data;
                }
            }
        }

        private static string ToHex(byte[] hash)
        {
            StringBuilder builder = new StringBuilder(hash.Length * 2);
            for (int i = 0; i < hash.Length; i++)
                builder.Append(hash[i].ToString("x2"));
            return builder.ToString();
        }

        private static string HashBytes(byte[] data)
        {
            using (SHA256 sha = SHA256.Create())
                return ToHex(sha.ComputeHash(data));
        }

        private static string HashFile(string path)
        {
            using (FileStream stream = File.OpenRead(path))
            using (SHA256 sha = SHA256.Create())
                return ToHex(sha.ComputeHash(stream));
        }

        private static void WriteIfChanged(string path, byte[] payload)
        {
            string directory = Path.GetDirectoryName(path);
            if (!string.IsNullOrEmpty(directory))
                Directory.CreateDirectory(directory);

            string payloadHash = HashBytes(payload);
            if (File.Exists(path))
            {
                try
                {
                    FileInfo existing = new FileInfo(path);
                    if (existing.Length == payload.Length &&
                        string.Equals(HashFile(path), payloadHash, StringComparison.OrdinalIgnoreCase))
                        return;
                }
                catch
                {
                    // 文件暂时被占用或不可读时继续尝试原子替换。
                }
            }

            string temp = path + ".tmp-" + Process.GetCurrentProcess().Id;
            File.WriteAllBytes(temp, payload);
            try
            {
                if (File.Exists(path))
                    File.Replace(temp, path, null, true);
                else
                    File.Move(temp, path);
            }
            catch
            {
                try
                {
                    File.Copy(temp, path, true);
                }
                finally
                {
                    try { if (File.Exists(temp)) File.Delete(temp); } catch { }
                }
            }
        }

        private static string ExtractToWritableLocation(byte[] payload)
        {
            System.Collections.Generic.List<string> candidates = new System.Collections.Generic.List<string>();
            string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (!string.IsNullOrEmpty(localAppData))
                candidates.Add(Path.Combine(localAppData, "MatchdayCalendar", "app"));
            string exeDir = AppDomain.CurrentDomain.BaseDirectory;
            if (!string.IsNullOrEmpty(exeDir))
                candidates.Add(Path.Combine(exeDir.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar), "MatchdayCalendar-data"));
            try
            {
                string tempDir = Path.GetTempPath();
                if (!string.IsNullOrEmpty(tempDir))
                    candidates.Add(Path.Combine(tempDir, "MatchdayCalendar", "app"));
            }
            catch { }
            try
            {
                string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                if (!string.IsNullOrEmpty(desktop))
                    candidates.Add(Path.Combine(desktop, "MatchdayCalendar-data"));
            }
            catch { }

            StringBuilder failures = new StringBuilder();
            foreach (string dir in candidates)
            {
                try
                {
                    string htmlPath = Path.Combine(dir, HtmlFileName);
                    WriteIfChanged(htmlPath, payload);
                    return htmlPath;
                }
                catch (Exception ex)
                {
                    failures.AppendLine("• " + dir + "：" + ex.Message);
                }
            }
            throw new IOException("没有找到可写的解包目录。已尝试：\n" + failures.ToString());
        }

        private static void ShowHelp()
        {
            MessageBox.Show(
                "MatchdaySiu\n\n" +
                "双击：在默认浏览器中打开完全离线的五大联赛赛程看板。\n" +
                "无需安装，无需联网，也不修改注册表。\n\n" +
                "可选命令行参数（用于验证或批量部署）：\n" +
                "  --no-open              只解包到可用的本地缓存目录，不打开浏览器\n" +
                "  --extract-html <路径>  把内嵌 HTML 原样导出到指定文件或目录\n" +
                "  --help                 显示本说明",
                "MatchdaySiu", MessageBoxButtons.OK, MessageBoxIcon.Information);
        }
    }
}
