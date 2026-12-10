using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Threading;

internal static class Setup
{
    static string Quote(string value) { return "\"" + value + "\""; }
    // The installer runs under .NET Framework. Use extended absolute paths for
    // file I/O even when Win32 long paths are disabled on the user's machine.
    static string FileSystemPath(string absolute)
    {
        if(absolute.StartsWith(@"\\?\",StringComparison.Ordinal)) return absolute;
        if(absolute.StartsWith(@"\\",StringComparison.Ordinal)) return @"\\?\UNC\" + absolute.Substring(2);
        return @"\\?\" + absolute;
    }
    static string Option(string[] args, string name, string fallback)
    {
        int index = Array.IndexOf(args, name);
        if (index < 0) return fallback;
        if (index + 1 >= args.Length) throw new ArgumentException(name + " needs a path");
        return Path.GetFullPath(args[index + 1]);
    }
    static void Extract(string directory)
    {
        string prefix = Path.GetFullPath(directory).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
        using(var archive = ZipFile.OpenRead(FileSystemPath(Assembly.GetExecutingAssembly().Location)))
        {
            foreach(var entry in archive.Entries)
            {
                string destination = Path.GetFullPath(Path.Combine(directory,entry.FullName));
                if (!destination.StartsWith(prefix,StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException("Invalid archive path.");
                Directory.CreateDirectory(FileSystemPath(Path.GetDirectoryName(destination)));
                entry.ExtractToFile(FileSystemPath(destination));
            }
        }
    }
    static void Python(string version, string arguments, string stage)
    {
        var info = new ProcessStartInfo(Path.Combine(version,"python","python.exe"), arguments);
        info.WorkingDirectory = version;
        info.UseShellExecute = false;
        info.EnvironmentVariables["PYTHONUTF8"] = "1";
        info.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
        using(var process = Process.Start(info))
        {
            process.WaitForExit();
            if(process.ExitCode != 0) throw new IOException(stage + "失败（退出码 " + process.ExitCode + "）。具体原因见上方错误。重新运行安装程序时会复用已校验的下载文件。");
        }
    }
    static void Shortcut(string dir, string name, string file, string args, bool background)
    {
        Directory.CreateDirectory(dir);
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        dynamic link = shell.CreateShortcut(Path.Combine(dir, name+".lnk"));
        link.TargetPath = Environment.GetEnvironmentVariable("ComSpec");
        link.Arguments = "/d /c \"" + Quote(file) + " " + args + "\"";
        link.WorkingDirectory = Path.GetDirectoryName(file);
        link.WindowStyle = background ? 7 : 1;
        link.Save();
    }
    static void Activate(string folder, string version)
    {
        string start = Path.Combine(folder,"Start-RedHat.cmd");
        string temp = Path.Combine(folder,Guid.NewGuid().ToString("N")+".cmd");
        // Use only ASCII inside batch files. %~dp0 expands to the actual install directory.
        string relative = @"versions\" + Path.GetFileName(version);
        File.WriteAllText(temp, "@echo off\r\nsetlocal\r\nset PYTHONUTF8=1\r\nset PYTHONDONTWRITEBYTECODE=1\r\n\"" +
            "%~dp0"+relative+"\\python\\python.exe\" \"%~dp0"+relative+"\\packaging\\launch.py\" %*\r\nexit /b %errorlevel%\r\n",Encoding.ASCII);
        if(File.Exists(start)) File.Replace(temp,start,null); else File.Move(temp,start);
    }
    static int Main(string[] args)
    {
        bool quiet = Array.IndexOf(args,"--quiet")>=0;
        try
        {
            AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling", false);
            AppContext.SetSwitch("Switch.System.IO.BlockLongPaths", false);
            if(!Environment.Is64BitOperatingSystem) throw new PlatformNotSupportedException("需要 Windows x64。");
            Console.OutputEncoding = new UTF8Encoding(false);
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string folder = Option(args,"--install-dir",Path.Combine(local,"Programs","RedHatWorkbench"));
            string cache = Option(args,"--cache-dir",Path.Combine(local,"RedHatWorkbench","DownloadCache"));
            string version = Path.Combine(folder,"versions",DateTime.UtcNow.ToString("yyyyMMddHHmmss")+"-"+Guid.NewGuid().ToString("N").Substring(0,8));
            using(var mutex=new Mutex(false,@"Local\RedHatWorkbenchPublicSetup"))
            {
                bool held;
                try { held=mutex.WaitOne(0); } catch(AbandonedMutexException) { held=true; }
                if(!held) throw new IOException("另一项红帽安装任务正在运行。");
                bool activated = false;
                bool created = false;
                try
                {
                    if(Directory.Exists(version)) throw new IOException("安装目录已经存在。");
                    Directory.CreateDirectory(version);
                    created = true;
                    Console.WriteLine("正在安装红帽视频工作台。首次安装将下载经过校验的组件，请保持网络连接。");
                    Extract(version);
                    Python(version, Quote(Path.Combine(version,"packaging","provision.py"))+" "+Quote(cache), "安装运行组件");
                    Python(version, Quote(Path.Combine(version,"packaging","launch.py"))+" --check", "工作台启动自检");
                    Activate(folder,version);
                    activated = true;
                    string start = Path.Combine(folder,"Start-RedHat.cmd");
                    if(!quiet)
                    {
                        string desktop=Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                        string menu=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs),"Red Hat Video Workbench");
                        Shortcut(desktop,"红帽视频工作台",start,"",true);
                        Shortcut(menu,"红帽视频工作台",start,"",true);
                        Shortcut(menu,"配置红帽制作密钥",start,"--keys",false);
                        Process.Start(new ProcessStartInfo(Path.Combine(desktop,"红帽视频工作台.lnk")){UseShellExecute=true});
                    }
                    Console.WriteLine("红帽工作台已安装。");
                } finally {
                    if(created && !activated && Directory.Exists(version) && Directory.GetParent(version).FullName.Equals(Path.GetFullPath(Path.Combine(folder,"versions")),StringComparison.OrdinalIgnoreCase))
                    {
                        try { Directory.Delete(FileSystemPath(version),true); } catch(IOException) { } catch(UnauthorizedAccessException) { }
                    }
                    mutex.ReleaseMutex();
                }
            }
            return 0;
        }
        catch(Exception error)
        {
            Console.Error.WriteLine(error.Message);
            if(!quiet && !Console.IsInputRedirected){Console.WriteLine("按 Enter 关闭。");Console.ReadLine();}
            return 1;
        }
    }
}
