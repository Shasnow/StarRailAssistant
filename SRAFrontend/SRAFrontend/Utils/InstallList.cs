using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using Microsoft.Extensions.Logging;

namespace SRAFrontend.Utils;

public static class InstallList
{
    // 仅合并原清单与本次更新提供的文件，避免把用户文件纳入卸载范围。
    public static void Sync(string root, IEnumerable<string> updated, ILogger logger)
    {
        const string list = ".sra-installed.json";
        const string uninstaller = "SRA-uninstall.exe";
        var path = Path.Combine(root, list);
        if (!File.Exists(path) || !File.Exists(Path.Combine(root, uninstaller))) return;

        try
        {
            var previous = JsonSerializer.Deserialize<string[]>(File.ReadAllText(path));
            if (previous is null || !Array.Exists(previous, p => string.Equals(p, "SRA.exe", StringComparison.OrdinalIgnoreCase)))
                throw new InvalidDataException("无效的卸载清单");

            var files = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            void Include(string name)
            {
                var relative = name.Replace('\\', '/');
                if (relative.Equals(list, StringComparison.OrdinalIgnoreCase) ||
                    relative.Equals(uninstaller, StringComparison.OrdinalIgnoreCase)) return;
                foreach (var part in relative.Split('/'))
                    if (part.Length == 0 || part.EndsWith('.') || part.EndsWith(' ') || part.Contains(':'))
                        throw new InvalidDataException($"无效的卸载路径：{name}");
                if (File.Exists(Path.Combine(root, relative))) files.Add(relative);
            }

            foreach (var name in previous) Include(name);
            foreach (var name in updated) Include(name);
            if (!files.Contains("SRA.exe")) throw new InvalidDataException("缺少主程序，保留原卸载清单");

            var temp = Path.Combine(root, Path.GetRandomFileName());
            try
            {
                File.WriteAllText(temp, JsonSerializer.Serialize(files));
                File.Move(temp, path, true);
            }
            finally
            {
                File.Delete(temp);
            }
        }
        catch (Exception e)
        {
            logger.LogWarning(e, "同步卸载清单失败，已完成的更新仍然有效");
        }
    }
}
